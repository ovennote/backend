"""참고자료 검색 = RAG (OVENOTE-88).

AI에게 오픈북 시험을 보게 하는 부분. 지식자료 1,769건(팀 시드 86 + NCS 1,465 + 재료 교재 218)이
'뜻 좌표'로 저장된 Chroma 벡터DB에서, 이번 실패와 뜻이 가까운 자료를 꺼낸다.
벡터DB는 data/scripts/ncs/build_index.py로 만들고 깃에는 올리지 않는다(.gitignore).
  CHROMA_DIR=...   (기본 backend/data/processed/chroma)
"""
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import chromadb
from django.conf import settings

from .llm import embed, env

COLLECTION = "baking_knowledge"  # build_index.py와 같은 이름
TOP_K = 5                        # 주문서에 넣을 자료 수. 많을수록 정확할 수 있지만 토큰(크레딧)이 는다
MENU_BONUS = 0.05                # 같은 메뉴 자료에 주는 가산점 (data/scripts/ncs/search.py와 같은 값)
# 관련도 거름망. 점수(1 - 코사인 거리)가 이보다 낮은 자료는 버린다. "(4) 머랭을 이용한 대표적인 쿠키…" 같은
# 일반 교재 문단이 칸만 채우러 들어오지 않게. 값은 .env의 RAG_MIN_SCORE로 바꿀 수 있다
MIN_SCORE = 0.4
# 1등 자료보다 이만큼 넘게 낮은 자료도 버린다. 1등이 0.62면 0.50 아래는 뺀다 (점수 크기가 질문마다 달라서 같이 쓴다)
MAX_GAP = 0.12
# 증상 태그와 같은 시드(pinned)가 있으면, 다른 증상의 팀 시드는 1등과 이만큼 이내일 때만, 최대 1개만 넣는다 (v9)
# 왜: 증상 하나만 골라도 마카롱 증상 문서 5개가 다 붙었다(같은 메뉴라 점수가 비슷하게 높다)
SEED_GAP = 0.05
MAX_OTHER_SEEDS = 1


class KnowledgeUnavailable(Exception):
    """벡터DB 폴더가 없거나 컬렉션이 없을 때."""


def clean_text(text: str) -> str:
    """PDF에서 뽑은 글의 깨진 글자 정리 (v9). 사용자 영역 글자(PDF 글꼴 기호, 예: \uf0b7), 제어 문자,
    대체 문자(U+FFFD), 폭 없는 공백을 지우고 겹친 띄어쓰기를 하나로. 줄바꿈은 남긴다."""
    out = []
    for ch in str(text):
        cat = unicodedata.category(ch)
        if ch in "\n\t":
            out.append(ch)
        elif cat in ("Co", "Cs", "Cc", "Cf") or ch == "\ufffd":
            out.append(" ")
        else:
            out.append(ch)
    text = "".join(out)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return "\n".join(line.strip() for line in text.split("\n")).strip()


def min_score() -> float:
    try:
        return float(env("RAG_MIN_SCORE", str(MIN_SCORE)))
    except ValueError:
        return MIN_SCORE


def keep_relevant(scored: list[tuple[float, object]]) -> list[tuple[float, object]]:
    """(점수, 자료) 목록에서 관련도 낮은 것을 거른다. 점수 높은 순으로 돌려준다."""
    scored = sorted(scored, key=lambda h: h[0], reverse=True)
    if not scored:
        return []
    floor = max(min_score(), scored[0][0] - MAX_GAP)
    return [h for h in scored if h[0] >= floor]


@lru_cache(maxsize=1)
def get_collection():
    """벡터DB는 한 번만 열어 두고 계속 쓴다."""
    path = Path(env("CHROMA_DIR", str(settings.BASE_DIR / "data" / "processed" / "chroma")))
    if not path.exists():
        raise KnowledgeUnavailable(f"벡터DB 폴더가 없습니다: {path}")
    try:
        return chromadb.PersistentClient(path=str(path)).get_collection(COLLECTION)
    except Exception as e:
        raise KnowledgeUnavailable(f"벡터DB에 {COLLECTION} 컬렉션이 없습니다.") from e


def build_query(version) -> str:
    """검색어 = 메뉴 + 증상 태그 + 증상 설명. 재료·온도는 넣지 않는다(실패 '증상'으로 찾는 게 정확해서)."""
    tags = ", ".join(t.name for t in version.symptoms.all())
    return f"{version.page.menu.name} {tags} {version.symptom_text}".strip()


def seed_ids(version) -> list[str]:
    """증상 태그와 정확히 같은 팀 시드 자료의 ID. build_index.py가 seed::메뉴ID::증상ID로 저장한다
    (load_menus가 시드의 ID를 그대로 PK로 쓰므로 맞물린다)."""
    return [f"seed::{tag.menu_id}::{tag.id}" for tag in version.symptoms.all()]


def search_knowledge(
    query: str, menu: str | None = None, k: int = TOP_K, pinned_ids: list[str] | None = None,
    account=None,
) -> list[str]:
    """뜻이 가까운 자료 k개의 본문을 돌려준다.

    0) pinned_ids(증상 태그와 같은 시드 자료)는 검색 없이 ID로 바로 꺼내 맨 앞에 둔다 (GMS 안 씀)
    1) 검색어를 좌표로 바꾸고(GMS 임베딩 1회)
    2) 실패 관련 자료(is_defect) 중 가까운 것을 넉넉히(k×3) 꺼낸 뒤
    3) 같은 메뉴 자료에 가산점을 주고 다시 줄 세워 나머지 칸을 채운다.
    4) 관련도가 낮은 자료(MIN_SCORE 미만, 1등보다 MAX_GAP 넘게 낮음)는 칸이 남아도 넣지 않는다.
       증상 태그 시드가 있으면 다른 증상의 팀 시드는 1등과 SEED_GAP 이내일 때 최대 1개만 넣는다.
    5) PDF 깨진 글자를 정리해서 돌려준다.
    account는 AI 가계부에 적을 회원 (OVENOTE-39).
    """
    col = get_collection()
    pinned = []
    if pinned_ids:
        got = col.get(ids=pinned_ids, include=["documents"])
        by_id = dict(zip(got["ids"], got["documents"]))
        pinned = [by_id[i] for i in pinned_ids if i in by_id]  # 태그 순서 유지, 없는 ID는 건너뜀
    res = col.query(
        query_embeddings=[embed(query, account=account)],
        n_results=k * 3,
        where={"is_defect": True},
        include=["documents", "metadatas", "distances"],
    )
    hits = []
    for doc, meta, dist in zip(res["documents"][0], res["metadatas"][0], res["distances"][0]):
        score = 1 - dist  # cosine 거리 → 가까울수록 1에 가까운 점수
        if menu and menu in (meta.get("menus") or ""):
            score += MENU_BONUS
        if doc not in pinned:
            hits.append((score, (doc, (meta or {}).get("source"))))
    # 4) 관련도 거름망. 증상 태그와 같은 시드(pinned)는 점수와 상관없이 남긴다
    kept = keep_relevant(hits)
    if pinned and kept:
        top, others, seeds = kept[0][0], [], 0
        for score, (doc, source) in kept:
            if source == "팀 시드":
                if seeds >= MAX_OTHER_SEEDS or score < top - SEED_GAP:
                    continue
                seeds += 1
            others.append((score, (doc, source)))
        kept = others
    docs = pinned + [doc for _, (doc, _) in kept]
    return [clean_text(d) for d in docs][:k]  # 5) PDF 깨진 글자 정리


def _title(meta: dict, doc: str) -> str:
    """출처 칩에 보일 짧은 제목. 예: "[마카롱] 피에 없음", "NCS 과자류제품 개발 p.25", "재료 교재 · 제과제빵에서의 감미료"."""
    source = meta.get("source") or "자료"
    if source == "팀 시드":
        return doc.split(" - ", 1)[0].replace(" 증상:", "")[:60]
    if source == "NCS 학습모듈":
        module = (meta.get("file") or "").rsplit(".", 1)[0].rsplit("_", 1)[-1].replace("+", " ")
        return f"NCS {module} p.{meta.get('page_start')}"[:60]
    return f"{source} · {meta.get('heading') or ''}"[:60]


def search_documents(query: str, k: int = 4, source: str | None = None, account=None) -> list[dict]:
    """챗봇용 검색 (OVENOTE-107). 실패 자료만 고르지 않고, 출처 칩에 쓸 id·title도 함께 돌려준다.

    source: 벡터DB의 source 값("팀 시드", "NCS 학습모듈", "재료 교재")으로 좁힐 때. GMS 임베딩 1회를 쓴다.
    """
    res = get_collection().query(
        query_embeddings=[embed(query, account=account)],
        n_results=k,
        where={"source": source} if source else None,
        include=["documents", "metadatas", "distances"],
    )
    scored = [
        (1 - dist, {"id": doc_id, "title": _title(meta or {}, doc), "text": clean_text(doc)})
        for doc_id, doc, meta, dist in zip(res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0])
    ]
    return [doc for _, doc in keep_relevant(scored)]  # 관련도 낮은 자료는 출처 칩에도 안 나온다
