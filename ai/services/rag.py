"""참고자료 검색 = RAG (OVENOTE-88).

AI에게 오픈북 시험을 보게 하는 부분. 지식자료 1,769건(팀 시드 86 + NCS 1,465 + 재료 교재 218)이
'뜻 좌표'로 저장된 Chroma 벡터DB에서, 이번 실패와 뜻이 가까운 자료를 꺼낸다.
벡터DB는 data/scripts/ncs/build_index.py로 만들고 깃에는 올리지 않는다(.gitignore).
  CHROMA_DIR=...   (기본 backend/data/processed/chroma)
"""
from functools import lru_cache
from pathlib import Path

import chromadb
from django.conf import settings

from .llm import embed, env

COLLECTION = "baking_knowledge"  # build_index.py와 같은 이름
TOP_K = 5                        # 주문서에 넣을 자료 수. 많을수록 정확할 수 있지만 토큰(크레딧)이 는다
MENU_BONUS = 0.05                # 같은 메뉴 자료에 주는 가산점 (data/scripts/ncs/search.py와 같은 값)


class KnowledgeUnavailable(Exception):
    """벡터DB 폴더가 없거나 컬렉션이 없을 때."""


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


def search_knowledge(query: str, menu: str | None = None, k: int = TOP_K) -> list[str]:
    """뜻이 가까운 자료 k개의 본문을 돌려준다.

    1) 검색어를 좌표로 바꾸고(GMS 임베딩 1회)
    2) 실패 관련 자료(is_defect) 중 가까운 것을 넉넉히(k×3) 꺼낸 뒤
    3) 같은 메뉴 자료에 가산점을 주고 다시 줄 세워 k개만 남긴다.
    """
    col = get_collection()
    res = col.query(
        query_embeddings=[embed(query)],
        n_results=k * 3,
        where={"is_defect": True},
        include=["documents", "metadatas", "distances"],
    )
    hits = []
    for doc, meta, dist in zip(res["documents"][0], res["metadatas"][0], res["distances"][0]):
        score = 1 - dist  # cosine 거리 → 가까울수록 1에 가까운 점수
        if menu and menu in (meta.get("menus") or ""):
            score += MENU_BONUS
        hits.append((score, doc))
    hits.sort(key=lambda h: h[0], reverse=True)
    return [doc for _, doc in hits[:k]]
