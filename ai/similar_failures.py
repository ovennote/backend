"""'나도 같은 실패' 검색 순위 (OVENOTE-156, API 명세 11장)

임베딩 책장(ai/services/similar.py, OVENOTE-79)으로 뜻이 비슷한 남의 공개 실패 글을 찾는다.
책장이 꺼져 있거나(SIMILAR_INDEX_ENABLED 꺼짐 · LLM_MOCK) 검색이 실패하면 극복 글 추천(ai/recommendations.py)처럼
글자 2-gram 유사도로 대신한다 → 키가 없는 개발 환경에서도, GMS가 잠깐 안 될 때도 검색 결과는 나온다.

돌려주는 값은 [(version_id, 비슷한 정도 0~1)] 비슷한 순, 페이지당 가장 비슷한 버전 1개씩(같은 시리즈가 여러 칸을
차지하지 않게. 극복 글 추천과 같은 규칙). 화면용 카드는 부르는 쪽(community)이 채운다.
"""
import logging

from django.db.models import Exists, OuterRef

from bakings.models import Version, VersionSymptom

from .recommendations import _bigrams, _jaccard, _overcome_page_q

logger = logging.getLogger(__name__)

MAX_RESULTS = 30        # 검색 결과는 상위 30개까지만 (그 아래는 비슷하다고 보기 어렵다)
OVERFETCH = 2           # 페이지당 1개로 줄이기 전에 넉넉히 받는다
CANDIDATE_LIMIT = 300   # 글자 비교로 대신할 때 최근 글부터 이만큼만 본다
# 글자 비교에서 이보다 낮으면 '비슷하지 않음'으로 뺀다
MIN_COVERAGE = 0.3      # 검색어: 검색어 글자 조각 중 글에 들어 있는 비율
MIN_JACCARD = 0.05      # 내 기록: 두 글의 글자 조각이 겹치는 정도

MEANING = 'meaning'     # 임베딩(뜻) 검색
TEXT = 'text'           # 글자 비교로 대신함


def _index_enabled() -> bool:
    from .signals import _enabled

    return _enabled()


def _candidates(*, menu_id=None, symptom_ids=None, overcome_only=False, exclude_user=None, exclude_version=None):
    # '만족' 기록은 실패 글이 아니라서 '나도 같은 실패' 후보에서 뺀다 (OVENOTE-179)
    qs = Version.objects.filter(is_public=True, page__user__is_active=True).exclude(outcome=Version.Outcome.SUCCESS)
    if menu_id:
        qs = qs.filter(page__menu_id=menu_id)
    if symptom_ids:
        qs = qs.filter(Exists(VersionSymptom.objects.filter(version=OuterRef('pk'), tag_id__in=symptom_ids)))
    if overcome_only:
        qs = qs.filter(_overcome_page_q())
    if exclude_user is not None:
        qs = qs.exclude(page__user_id=exclude_user)
    if exclude_version is not None:
        qs = qs.exclude(pk=exclude_version)
    return qs.select_related('page__menu').prefetch_related('symptoms').order_by('-created_at', '-id')


def _candidate_text(version) -> str:
    """글자 비교용 글 = 증상 태그 + 증상 설명 (임베딩 글 version_text와 같은 재료, 메뉴 이름은 필터로 대신)."""
    tags = ' '.join(t.name for t in version.symptoms.all())
    return f'{tags} {version.symptom_text}'.strip()


def _coverage(query: set, text: set) -> float:
    """짧은 검색어를 긴 글과 견줄 때: 검색어 조각이 글에 얼마나 들어 있나(자카드는 글이 길수록 낮아져서 안 맞다)."""
    return len(query & text) / len(query) if query else 0.0


def _rank_by_text(text, *, limit, mode, **filters) -> list[tuple[int, float]]:
    """mode='query'면 검색어 포함 비율, 'version'이면 두 글의 자카드."""
    mine = _bigrams(text)
    score_of, minimum = (_coverage, MIN_COVERAGE) if mode == 'query' else (_jaccard, MIN_JACCARD)
    scores = []
    for candidate in _candidates(**filters)[:CANDIDATE_LIMIT]:
        score = round(score_of(mine, _bigrams(_candidate_text(candidate))), 3)
        if score >= minimum:
            scores.append((candidate.id, score))
    scores.sort(key=lambda item: (-item[1], -item[0]))
    return scores[:limit]


def _one_per_page(ranked, limit) -> list[tuple[int, float]]:
    """비슷한 순 목록에서 페이지마다 처음(가장 비슷한) 버전만 남긴다."""
    page_of = dict(Version.objects.filter(pk__in=[vid for vid, _ in ranked]).values_list('pk', 'page_id'))
    seen, kept = set(), []
    for vid, score in ranked:
        page_id = page_of.get(vid)
        if page_id is None or page_id in seen:
            continue
        seen.add(page_id)
        kept.append((vid, score))
    return kept[:limit]


def search_failures(text, *, account=None, menu_id=None, symptom_ids=None, overcome_only=False,
                    exclude_user=None, limit=MAX_RESULTS) -> tuple[list[tuple[int, float]], str]:
    """글로 찾기. ([(version_id, score)], MEANING|TEXT). 검색어 임베딩 1번 = GMS 크레딧(AI 가계부 feature=embed)."""
    filters = {'menu_id': menu_id, 'symptom_ids': symptom_ids, 'overcome_only': overcome_only,
               'exclude_user': exclude_user}
    if _index_enabled():
        from .services.similar import search_similar

        try:
            found = search_similar(text, account=account, k=limit * OVERFETCH, **filters)
            return _one_per_page(found, limit), MEANING
        except Exception:  # noqa: BLE001 — 키 없음·네트워크·벡터DB 문제면 글자 비교로 대신한다
            logger.warning("'나도 같은 실패' 검색: 임베딩 검색 실패, 글자 비교로 대신함", exc_info=True)
    return _one_per_page(_rank_by_text(text, limit=limit * OVERFETCH, mode='query', **filters), limit), TEXT


def similar_to_my_version(version, *, menu_id=None, symptom_ids=None, overcome_only=False,
                          limit=MAX_RESULTS) -> tuple[list[tuple[int, float]], str]:
    """내 기록과 비슷한 남의 실패. 책장에 이미 있는 글이면 저장된 좌표를 다시 써서 크레딧을 아낀다.
    메뉴를 따로 안 고르면 같은 메뉴에서 찾는다(마카롱 실패에 쿠키 글이 섞이지 않게)."""
    filters = {'menu_id': menu_id or version.page.menu_id, 'symptom_ids': symptom_ids,
               'overcome_only': overcome_only}
    if _index_enabled():
        from .services.similar import similar_to_version

        try:
            found = similar_to_version(version, k=limit * OVERFETCH, **filters)
            return _one_per_page(found, limit), MEANING
        except Exception:  # noqa: BLE001
            logger.warning("'나도 같은 실패' 검색: 임베딩 검색 실패, 글자 비교로 대신함(version=%s)", version.pk,
                           exc_info=True)
    ranked = _rank_by_text(_candidate_text(version), limit=limit * OVERFETCH, mode='version',
                           exclude_user=version.page.user_id, exclude_version=version.pk, **filters)
    return _one_per_page(ranked, limit), TEXT
