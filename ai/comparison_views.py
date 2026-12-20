"""AI 비교 분석 API (OVENOTE-158, API 명세 8-2).

페이지(시리즈)의 모든 버전을 비교한다. 비공개 버전도 들어가므로 요청은 페이지 주인만,
결과를 남에게 보일지는 주인이 고른다. 계산·AI 호출은 ai/services/comparison.py(OVENOTE-100).
"""
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.serializers import ErrorSerializer
from bakings.models import BakingPage
from bakings.views import NOT_PAGE_OWNER, PAGE_NOT_FOUND

from .comparison_runner import ComparisonFailed, run_comparison
from .models import AIComparison
from .serializers import (
    ComparisonConflictSerializer,
    ComparisonRequestSerializer,
    ComparisonSerializer,
    ComparisonVisibilitySerializer,
)
from .services.comparison import MIN_VERSIONS, NotEnoughVersions
from .views import ANALYSIS_IN_PROGRESS, LLM_ERROR, LOCK_SECONDS, AnalysisThrottle

NOT_ENOUGH_VERSIONS = {
    'code': 'NOT_ENOUGH_VERSIONS',
    'message': f'버전이 {MIN_VERSIONS}개 이상 있어야 비교할 수 있어요.',
}
VISIBILITY_REQUIRED = {
    'code': 'VISIBILITY_REQUIRED',
    'message': '비공개 버전이 섞여 있어요. 비교 결과를 공개할지 골라 주세요.',
}
COMPARISON_UP_TO_DATE = {
    'code': 'COMPARISON_UP_TO_DATE',
    'message': '새 버전이 없어서 지난 비교 결과를 그대로 보여 드려요.',
}
COMPARISON_NOT_FOUND = {'code': 'COMPARISON_NOT_FOUND', 'message': '아직 비교 분석 결과가 없어요.'}


def _visible_page(request, page_id):
    return BakingPage.objects.visible_to(request.user).filter(pk=page_id).first()


def _own_page(request, page_id):
    """(페이지, 오류 응답). 볼 수 없는 페이지는 404, 남의 페이지는 403."""
    page = _visible_page(request, page_id)
    if page is None:
        return None, Response(PAGE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
    if page.user_id != request.user.id:
        return None, Response(NOT_PAGE_OWNER, status=status.HTTP_403_FORBIDDEN)
    return page, None


def _existing(page):
    try:
        return page.comparison
    except AIComparison.DoesNotExist:
        return None


def _result(comparison, request):
    return ComparisonSerializer(comparison, context={'request': request}).data


class PageComparisonView(APIView):
    """GET·POST /api/v1/pages/{pageId}/comparison/

    조회는 페이지를 볼 수 있는 사람(남에게는 isPublic=true일 때만), 요청은 페이지 주인만.
    """

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_throttles(self):
        if self.request.method == 'POST':
            return [AnalysisThrottle()]
        return []

    @extend_schema(responses={200: ComparisonSerializer, 404: ErrorSerializer}, tags=['ai'])
    def get(self, request, page_id):
        page = _visible_page(request, page_id)
        if page is None:
            return Response(PAGE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        comparison = _existing(page)
        if comparison is None or (not comparison.is_public and page.user_id != request.user.id):
            return Response(COMPARISON_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(_result(comparison, request))

    @extend_schema(
        request=ComparisonRequestSerializer,
        responses={
            201: ComparisonSerializer, 400: ErrorSerializer, 403: ErrorSerializer, 404: ErrorSerializer,
            409: ComparisonConflictSerializer, 502: ErrorSerializer,
        },
        tags=['ai'],
    )
    def post(self, request, page_id):
        page, error = _own_page(request, page_id)
        if error:
            return error
        body = ComparisonRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)

        versions = list(page.versions.values_list('id', 'is_public'))
        if len(versions) < MIN_VERSIONS:
            return Response(NOT_ENOUGH_VERSIONS, status=status.HTTP_400_BAD_REQUEST)
        existing = _existing(page)
        if existing is not None and not existing.is_outdated([pk for pk, _ in versions]):
            return Response(
                {**COMPARISON_UP_TO_DATE, 'comparison': _result(existing, request)},
                status=status.HTTP_409_CONFLICT,
            )
        is_public = body.validated_data.get('isPublic')
        if is_public is None:
            if not all(public for _, public in versions):
                return Response(VISIBILITY_REQUIRED, status=status.HTTP_400_BAD_REQUEST)
            is_public = True

        lock = f'ai-comparison:{page.pk}'
        if not cache.add(lock, 1, LOCK_SECONDS):
            return Response(ANALYSIS_IN_PROGRESS, status=status.HTTP_409_CONFLICT)
        try:
            outcome = run_comparison(page)
        except NotEnoughVersions:  # 요청 도중 버전이 지워진 경우
            return Response(NOT_ENOUGH_VERSIONS, status=status.HTTP_400_BAD_REQUEST)
        except ComparisonFailed:
            return Response(LLM_ERROR, status=status.HTTP_502_BAD_GATEWAY)
        finally:
            cache.delete(lock)

        with transaction.atomic():
            comparison, _ = AIComparison.objects.update_or_create(
                page=page,
                defaults={
                    'version_ids': outcome['version_ids'],
                    'covered_version_count': outcome['covered_version_count'],
                    'effective_changes': outcome['effective_changes'],
                    'ineffective_changes': outcome['ineffective_changes'],
                    'next_suggestion': outcome['next_suggestion'],
                    'is_public': is_public,
                    'model': outcome['model'],
                    'prompt_version': outcome['prompt_version'],
                    'created_at': timezone.now(),
                },
            )
        return Response(_result(comparison, request), status=status.HTTP_201_CREATED)


class PageComparisonVisibilityView(APIView):
    """PATCH /api/v1/pages/{pageId}/comparison/visibility/ — 비교 결과 공개 여부 (페이지 주인만)"""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        request=ComparisonVisibilitySerializer,
        responses={200: ComparisonVisibilitySerializer, 400: None, 403: ErrorSerializer, 404: ErrorSerializer},
        tags=['ai'],
    )
    def patch(self, request, page_id):
        page, error = _own_page(request, page_id)
        if error:
            return error
        comparison = _existing(page)
        if comparison is None:
            return Response(COMPARISON_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = ComparisonVisibilitySerializer(data=request.data)
        body.is_valid(raise_exception=True)
        comparison.is_public = body.validated_data['isPublic']
        comparison.save(update_fields=['is_public', 'updated_at'])
        return Response({'isPublic': comparison.is_public})
