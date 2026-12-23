"""성공한 기록·페이지 판정 (OVENOTE-179). 배지·레시피북·추천·검색이 모두 이 기준을 쓴다.

- 성공한 기록 = 결과가 '만족스러워요'이거나 별 5개 (별 5개는 결과를 고르기 전부터 쓰던 기준이라 그대로 둔다)
- 성공한 페이지(overcomeBadge) = 성공한 기록이 하나라도 있음
- 한 번에 성공(firstTryBadge) = 보이는 첫 기록이 성공. 아니면 실패·아쉬움을 거쳐 성공한 '극복'
"""
from django.db.models import Exists, OuterRef, Q

from .models import Version

SUCCESS_RATING = 5


def success_q(prefix: str = '') -> Q:
    """성공한 기록 조건. prefix는 다른 모델에서 버전을 거쳐 걸 때 (예: 'versions__')."""
    return Q(**{f'{prefix}outcome': Version.Outcome.SUCCESS}) | Q(**{f'{prefix}rating': SUCCESS_RATING})


def is_success(version) -> bool:
    return version.outcome == Version.Outcome.SUCCESS or version.rating == SUCCESS_RATING


def is_first_try(versions) -> bool:
    """versions는 version_no 오름차순, 보는 사람에게 보이는 것만."""
    return bool(versions) and is_success(versions[0])


def succeeded_exists(page_ref: str = 'pk', *, public_only: bool = False) -> Exists:
    """바깥 쿼리의 페이지(page_ref)에 성공한 기록이 있다."""
    qs = Version.objects.filter(page=OuterRef(page_ref)).filter(success_q())
    return Exists(qs.filter(is_public=True) if public_only else qs)


def badge_annotations(*, public_only: bool = False) -> dict:
    """BakingPage 쿼리셋 annotate용: overcome(성공한 기록 있음) · first_try(보이는 첫 기록이 성공)."""
    succeeded = Version.objects.filter(page=OuterRef('pk')).filter(success_q())
    earlier = Version.objects.filter(page=OuterRef('page'), version_no__lt=OuterRef('version_no'))
    if public_only:
        succeeded = succeeded.filter(is_public=True)
        earlier = earlier.filter(is_public=True)
    return {'overcome': Exists(succeeded), 'first_try': Exists(succeeded.filter(~Exists(earlier)))}
