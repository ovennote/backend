"""비교 분석 API(OVENOTE-158)와 비교 분석 서비스(OVENOTE-100, ai/services/comparison.py) 사이의 연결부.

- LLM 호출: 실패하면 1회 재시도, 그래도 실패하면 ComparisonFailed (분석 API의 runner.py와 같은 방식)
- LLM_MOCK: GMS를 부르지 않는다. 바뀐 점과 판정은 서비스와 같은 코드(diff_rows·judge)로 계산해 문장만 지어낸다
"""
import logging

from django.conf import settings

from ai.services.comparison import (
    MAX_ITEMS, MIN_VERSIONS, NotEnoughVersions, diff_rows, judge, version_row,
)

logger = logging.getLogger(__name__)


class ComparisonFailed(Exception):
    """LLM 호출(재시도 포함)이 실패했거나 답 모양이 잘못됐을 때. 저장하지 않고 502로 응답한다."""


def _mock_comparison(page) -> dict:
    """LLM_MOCK 응답. 이웃한 버전끼리 실제로 바뀐 점을 적고, 좋아졌으면 '효과 있던 변화'로 나눈다."""
    versions = list(page.versions.prefetch_related('symptoms').order_by('version_no'))
    if len(versions) < MIN_VERSIONS:
        raise NotEnoughVersions(f'버전이 {MIN_VERSIONS}개 이상 있어야 비교할 수 있습니다.')
    rows = [version_row(version, 0) for version in versions]
    effective, ineffective = [], []
    for prev, cur in zip(rows, rows[1:]):
        changes, _ = diff_rows(prev, cur)
        verdict = judge(prev, cur)
        line = f"[테스트 응답] ver{prev['no']}→ver{cur['no']} {', '.join(changes[:2]) or '바꾼 것 없음'}: {verdict}"
        (effective if verdict == '좋아짐' else ineffective).append(line)
    return {
        'effective_changes': effective[-MAX_ITEMS:],
        'ineffective_changes': ineffective[-MAX_ITEMS:],
        'next_suggestion': ['[테스트 응답] 한 번에 한 가지만 바꿔 보세요. 실제 분석이 아니에요.'],
        'version_ids': [version.id for version in versions],
        'covered_version_count': len(versions),
        'model': 'mock',
        'prompt_version': 'mock',
    }


def call_comparison_service(page) -> dict:
    """OVENOTE-100 compare_page를 부른다. 1회 재시도 후에도 실패하면 ComparisonFailed.
    NotEnoughVersions는 그대로 올려 보낸다(400)."""
    from ai.services.comparison import ComparisonFormatError, compare_page
    from ai.services.llm import LLMError

    last_error = None
    for _ in range(2):
        try:
            return compare_page(page)
        except NotEnoughVersions:
            raise
        except (LLMError, ComparisonFormatError) as e:
            last_error = e
            logger.warning('AI 비교 분석 실패(page=%s): %s', page.pk, e)
        except Exception as e:  # 예상 못 한 오류는 재시도하지 않는다
            logger.exception('AI 비교 분석 중 예상 못 한 오류(page=%s)', page.pk)
            raise ComparisonFailed(str(e)) from e
    raise ComparisonFailed(str(last_error)) from last_error


def run_comparison(page) -> dict:
    return _mock_comparison(page) if settings.LLM_MOCK else call_comparison_service(page)
