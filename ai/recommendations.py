"""같은 실패를 극복한 글 추천 (OVENOTE-119, OVENOTE-118, API 명세 8-1 recommendations · AI 설계안 ⑦)

분석 결과(result)를 저장할 때 같이 계산해 AIAnalysis.recommendations에 스냅샷으로 남긴다. LLM은 쓰지 않는다.

후보: 같은 메뉴 · 증상 태그가 하나 이상 겹침 · 공개 버전 · 남의 페이지 · 극복 완료 페이지(공개 버전 중 별 5개가 있음)
점수: 증상 태그 겹침(자카드) 70% + 증상 설명이 얼마나 비슷한가 30% → 0~1
      글 비교는 설계안대로 임베딩 유사도("나도 같은 실패" 책장, ai/services/similar.py)를 쓴다(OVENOTE-118).
      글자 대신 뜻을 비교해서 "꼬끄가 안 부풀었어요"와 "마카롱이 납작해요"도 비슷하다고 본다.
      책장이 꺼져 있거나(SIMILAR_INDEX_ENABLED 꺼짐·LLM_MOCK) 검색이 실패하면, 예전처럼 글자 2-gram 유사도로 대신한다.
      → 추천은 어떤 경우에도 계속 나온다.
결과: 페이지당 가장 비슷한 버전 1개씩, 점수 높은 순 상위 3개

저장은 {versionId, similarity}만 하고, 보여 줄 때(hydrate) 지금도 공개인 글만 최신 정보로 채운다.
→ 추천된 글이 나중에 비공개·삭제돼도 남의 비공개 글이 새어 나가지 않는다.
"""
import logging

from django.db.models import Exists, OuterRef

from bakings.models import Version

logger = logging.getLogger(__name__)

MAX_RECOMMENDATIONS = 3
CANDIDATE_LIMIT = 300  # 후보를 너무 많이 읽지 않게 최근 글부터 이만큼만 본다
TAG_WEIGHT = 0.7
TEXT_WEIGHT = 0.3


def _overcome_page_q():
    """페이지에 별 5개 공개 버전이 있다(극복 완료 배지, API 명세 13장)."""
    return Exists(Version.objects.filter(page=OuterRef('page'), is_public=True, rating=5))


def _bigrams(text: str) -> set[str]:
    chars = ''.join(text.split())  # 띄어쓰기 차이는 무시
    return {chars[i:i + 2] for i in range(len(chars) - 1)} if len(chars) > 1 else {chars} - {''}


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _text_similarity(a: str, b: str) -> float:
    return _jaccard(_bigrams(a), _bigrams(b))


def _meaning_similarities(version, tag_ids) -> dict[int, float] | None:
    """{버전 id: 뜻이 비슷한 정도 0~1}. 책장을 못 쓰면 None → 부른 쪽이 글자 비교로 대신한다.

    이 버전이 책장에 이미 있으면 저장된 좌표를 다시 쓰고, 없으면(비공개 글 등) 임베딩 1번(약 0.004크레딧)을 쓴다.
    """
    from .services.similar import MAX_CANDIDATES, similar_to_version
    from .signals import _enabled

    if not _enabled():
        return None
    try:
        found = similar_to_version(
            version, menu_id=version.page.menu_id, symptom_ids=sorted(tag_ids), overcome_only=True, k=MAX_CANDIDATES,
        )
    except Exception:  # noqa: BLE001 — 키 없음·네트워크·벡터DB 문제면 글자 비교로 대신한다
        logger.warning('극복 글 추천: 임베딩 검색 실패, 글자 비교로 대신함(version=%s)', version.pk, exc_info=True)
        return None
    return {vid: max(0.0, min(1.0, score)) for vid, score in found}


def find_recommendations(version) -> list[dict]:
    """[{versionId, similarity}] 최대 3개. 증상 태그가 없으면 빈 목록."""
    # '기타'끼리 겹친다고 같은 실패는 아니다 → 겹침 계산에서 뺀다. '기타'만 골랐으면 추천 없음 (OVENOTE-177)
    tag_ids = {t.id for t in version.symptoms.all() if not t.is_other}
    if not tag_ids:
        return []

    candidates = (
        Version.objects.filter(is_public=True, page__menu_id=version.page.menu_id, symptoms__in=tag_ids)
        .exclude(page__user_id=version.page.user_id)
        .filter(_overcome_page_q())
        .distinct()
        .order_by('-created_at', '-id')
        .prefetch_related('symptoms')[:CANDIDATE_LIMIT]
    )

    meaning = _meaning_similarities(version, tag_ids)  # None이면 글자 비교

    best_per_page = {}
    for candidate in candidates:
        tags = {t.id for t in candidate.symptoms.all() if not t.is_other}
        if meaning is not None:
            text_sim = meaning.get(candidate.id, 0.0)  # 검색 결과(비슷한 상위 글)에 없으면 비슷하지 않은 글
        else:
            text_sim = _text_similarity(version.symptom_text, candidate.symptom_text)
        score = TAG_WEIGHT * _jaccard(tag_ids, tags) + TEXT_WEIGHT * text_sim
        current = best_per_page.get(candidate.page_id)
        if current is None or score > current[0]:
            best_per_page[candidate.page_id] = (score, candidate.id)

    ranked = sorted(best_per_page.values(), key=lambda item: (-item[0], -item[1]))
    return [{'versionId': vid, 'similarity': round(score, 2)} for score, vid in ranked[:MAX_RECOMMENDATIONS]]


def safe_find_recommendations(version) -> list[dict]:
    """추천이 실패해도 분석 저장은 계속한다(추천은 덤)."""
    try:
        return find_recommendations(version)
    except Exception:  # noqa: BLE001 — 어떤 오류든 분석 결과를 막지 않는다
        logger.exception('극복 글 추천 계산 실패(version=%s)', version.pk)
        return []


def hydrate_recommendations(snapshot) -> list[dict]:
    """저장된 [{versionId, similarity}] → 화면용 카드 정보. 지금 공개가 아닌 글은 뺀다."""
    if not isinstance(snapshot, list):
        return []
    scores = {}
    for item in snapshot:
        if isinstance(item, dict) and isinstance(item.get('versionId'), int):
            scores.setdefault(item['versionId'], float(item.get('similarity') or 0))
    if not scores:
        return []

    versions = {
        v.id: v
        for v in Version.objects.filter(pk__in=scores, is_public=True, page__user__is_active=True)
        .select_related('page__menu', 'page__user')
        .prefetch_related('symptoms')
    }
    # 극복한 버전 = 그 페이지의 공개 별 5개 버전 중 가장 먼저 쓴 것
    solved = {}
    for page_id, version_id in (
        Version.objects.filter(page_id__in={v.page_id for v in versions.values()}, is_public=True, rating=5)
        .order_by('version_no', 'id')
        .values_list('page_id', 'id')
    ):
        solved.setdefault(page_id, version_id)

    items = []
    for version_id, similarity in scores.items():
        v = versions.get(version_id)
        if v is None or v.page_id not in solved:  # 비공개·삭제됐거나 더는 극복 완료가 아님
            continue
        items.append({
            'versionId': v.id,
            'versionNo': v.version_no,
            'pageId': v.page_id,
            'pageTitle': v.page.title,
            'authorNickname': v.page.user.nickname,
            'menuName': v.page.menu.name,
            'symptoms': [t.name for t in v.symptoms.all()],
            'similarity': similarity,
            'solvedInVersionId': solved[v.page_id],
        })
    return items
