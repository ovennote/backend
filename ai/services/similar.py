"""'나도 같은 실패' 검색 — 버전 글 임베딩 색인과 검색 (API 명세 11장).

지금 추천(ai/recommendations.py)은 글자가 얼마나 겹치는지만 봐서 "꼬끄가 안 부풀었어요"와 "마카롱이 납작해요"를
다른 글로 본다. 여기서는 버전 글을 '뜻 좌표'(임베딩)로 바꿔 Chroma에 저장해 두고, 뜻이 가까운 실패 글을 찾는다.
지식자료 책장(baking_knowledge)과 같은 벡터DB 폴더에 '버전 글' 책장(version_failures)을 하나 더 둔다.

지키는 것
  - 공개 글만 넣는다. 비공개로 바뀌거나 지워지면 뺀다(ai/signals.py가 자동으로).
  - 글 내용은 벡터DB에 넣지 않는다. 좌표와 번호만 둔다 → 벡터DB 파일이 새어도 글은 안 보인다.
  - 찾은 뒤 DB에서 '지금도 공개인지' 한 번 더 확인한다(색인이 늦게 따라와도 비공개 글은 안 나온다).
  - 내용이 그대로면 다시 임베딩하지 않는다(text_hash). 임베딩 1번 = GMS 크레딧이라서.
"""
import hashlib
import logging
from functools import lru_cache
from pathlib import Path

import chromadb
from django.conf import settings
from bakings.models import Version
from bakings.outcome import succeeded_exists

from .llm import embed, env

logger = logging.getLogger(__name__)

COLLECTION = "version_failures"
EXTRA_CHARS = 200     # 추가 정보(되묻기 답)에서 넣는 글자 수
CANDIDATE_FACTOR = 5  # 증상·공개 여부를 나중에 거르므로 k보다 넉넉히 받는다
MAX_CANDIDATES = 100


@lru_cache(maxsize=1)
def get_index():
    """'버전 글' 책장. 없으면 만든다(같은 CHROMA_DIR, 거리는 코사인)."""
    path = Path(env("CHROMA_DIR", str(settings.BASE_DIR / "data" / "processed" / "chroma")))
    client = chromadb.PersistentClient(path=str(path))
    return client.get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})


def version_text(version) -> str:
    """임베딩할 글 = 메뉴 + 증상 태그 + 증상 설명 (+ 추가 정보 앞부분). 재료·온도는 넣지 않는다(증상으로 찾으려고)."""
    tags = ", ".join(t.name for t in version.symptoms.all())
    lines = [f"메뉴: {version.page.menu.name}", f"증상: {tags}", f"설명: {version.symptom_text.strip()}"]
    extra = (version.additional_info or "").strip()
    if extra:
        lines.append(f"추가: {extra[:EXTRA_CHARS]}")
    return "\n".join(lines)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _key(version_id) -> str:
    return f"version::{version_id}"


def _searchable(version) -> bool:
    # '만족' 기록은 실패 글이 아니라 책장에 넣지 않는다(임베딩 크레딧도 아낀다, OVENOTE-179)
    return version.is_public and version.page.user.is_active and version.outcome != Version.Outcome.SUCCESS


def index_version(version) -> str:
    """버전 1개를 책장에 넣거나 고친다. 돌려주는 값: "indexed"(새로 임베딩) / "skipped"(그대로) / "removed"(비공개라 뺌)."""
    if not _searchable(version):
        remove_version(version.pk)
        return "removed"
    text = version_text(version)
    text_hash = _hash(text)
    index = get_index()
    found = index.get(ids=[_key(version.pk)], include=["metadatas"])
    if found["ids"] and (found["metadatas"][0] or {}).get("text_hash") == text_hash:
        return "skipped"
    index.upsert(
        ids=[_key(version.pk)],
        embeddings=[embed(text, account=version.page.user)],  # AI 가계부에 feature=embed로 적힌다
        metadatas=[{
            "version_id": version.pk,
            "page_id": version.page_id,
            "menu_id": version.page.menu_id,
            "user_id": version.page.user_id,
            # ",3,5," 모양: 앞뒤에 쉼표를 붙여 3과 13을 헷갈리지 않게 한다
            "symptom_ids": "," + ",".join(str(t.id) for t in version.symptoms.all()) + ",",
            "text_hash": text_hash,
        }],
    )
    return "indexed"


def remove_version(version_id) -> None:
    get_index().delete(ids=[_key(version_id)])


def _overcome_q():
    """극복 완료 페이지 = 공개 성공 기록(결과 만족 또는 별 5개)이 있음 (ai/recommendations.py와 같은 기준).
    다른 버전의 결과·별점이 바뀌면 달라지므로 벡터DB에 적어 두지 않고 찾을 때마다 DB로 본다."""
    return succeeded_exists("page", public_only=True)


def _search_vector(vector, *, menu_id=None, symptom_ids=None, overcome_only=False, exclude_user=None,
                   exclude_version=None, k=10) -> list[tuple[int, float]]:
    index = get_index()
    total = index.count()
    if total == 0:
        return []
    conditions = []
    if menu_id is not None:
        conditions.append({"menu_id": menu_id})
    if exclude_user is not None:
        conditions.append({"user_id": {"$ne": exclude_user}})
    where = conditions[0] if len(conditions) == 1 else ({"$and": conditions} if conditions else None)
    res = index.query(
        query_embeddings=[vector],
        n_results=min(total, MAX_CANDIDATES, max(k, 1) * CANDIDATE_FACTOR),
        where=where,
        include=["metadatas", "distances"],
    )
    wanted = {f",{i}," for i in symptom_ids or []}
    scores = {}
    for meta, distance in zip(res["metadatas"][0], res["distances"][0]):
        if wanted and not any(tag in meta["symptom_ids"] for tag in wanted):
            continue  # 증상 태그가 하나도 안 겹침
        if meta["version_id"] == exclude_version:
            continue
        scores[meta["version_id"]] = round(1 - distance, 3)  # 코사인 거리 → 비슷한 정도(1에 가까울수록 비슷)

    # 이중 안전: 지금도 공개 · 탈퇴 안 한 사람 글만
    alive = Version.objects.filter(pk__in=scores, is_public=True, page__user__is_active=True).exclude(
        outcome=Version.Outcome.SUCCESS)
    if overcome_only:
        alive = alive.filter(_overcome_q())
    alive = set(alive.values_list("pk", flat=True))
    ranked = sorted(((vid, s) for vid, s in scores.items() if vid in alive), key=lambda item: (-item[1], -item[0]))
    return ranked[:k]


def search_similar(text: str, *, account=None, **filters) -> list[tuple[int, float]]:
    """글로 찾기. [(version_id, 비슷한 정도)] 비슷한 순.

    filters: menu_id, symptom_ids(하나라도 겹치면), overcome_only, exclude_user, exclude_version, k(기본 10)
    """
    return _search_vector(embed(text, account=account), **filters)


def similar_to_version(version, **filters) -> list[tuple[int, float]]:
    """이 버전과 비슷한 남의 실패 글. 자기 자신과 자기 글은 뺀다.
    이미 책장에 있는 글이면 저장된 좌표를 다시 써서 임베딩(크레딧)을 아낀다."""
    filters.setdefault("exclude_user", version.page.user_id)
    filters.setdefault("exclude_version", version.pk)
    found = get_index().get(ids=[_key(version.pk)], include=["embeddings", "metadatas"])
    if found["ids"] and (found["metadatas"][0] or {}).get("text_hash") == _hash(version_text(version)):
        vector = list(found["embeddings"][0])
    else:
        vector = embed(version_text(version), account=version.page.user)
    return _search_vector(vector, **filters)
