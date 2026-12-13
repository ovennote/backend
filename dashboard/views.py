"""대시보드 (OVENOTE-35) — Figma v2 · dashboard / 꾸준히 구운 만큼, 쌓인 변화

내 데이터만 보여 주므로 비공개 버전까지 모두 센다.
목표 달성도는 AI 점수가 아니라 사용자 별점(docs AI 설계안 3-3)으로 그린다.
"""
from django.db.models import Count, Exists, Max, OuterRef
from django.db.models.functions import Coalesce
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.serializers import ErrorSerializer
from bakings.models import BakingPage, Version
from bakings.views import PAGE_NOT_FOUND

from .aggregates import ingredient_changes, month_starts
from .serializers import DashboardQuerySerializer, DashboardSerializer


def _menu(page):
    return {'menuId': page.menu_id, 'name': page.menu.name}


class DashboardView(APIView):
    """GET /api/v1/dashboard/?pageId= — 내 베이킹 데이터 한눈에 보기

    pageId를 빼면 가장 최근에 구운 페이지의 그래프·배합표를 준다.
    """

    @extend_schema(
        parameters=[OpenApiParameter('pageId', int, required=False,
                                     description='그래프·배합표를 볼 내 페이지 (기본: 가장 최근에 구운 페이지)')],
        responses={200: DashboardSerializer, 400: None, 404: ErrorSerializer},
        tags=['dashboard'],
    )
    def get(self, request):
        query = DashboardQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        user = request.user

        pages = list(
            BakingPage.objects.filter(user=user)
            .select_related('menu')
            .annotate(
                version_count=Count('versions'),
                overcome=Exists(Version.objects.filter(page=OuterRef('pk'), rating=5)),
                last_baked_at=Coalesce(Max('versions__created_at'), 'created_at'),
            )
            .order_by('-last_baked_at', '-id')
        )

        this_month, last_month = month_starts(timezone.localtime())
        my_versions = Version.objects.filter(page__user=user)
        stats = {
            'pageCount': len(pages),
            'versionCount': sum(p.version_count for p in pages),
            'overcomeCount': sum(1 for p in pages if p.overcome),
            'versionsThisMonth': my_versions.filter(created_at__gte=this_month).count(),
            'versionsLastMonth': my_versions.filter(created_at__gte=last_month, created_at__lt=this_month).count(),
        }

        page_id = query.validated_data.get('pageId')
        if page_id is not None:
            focus_page = next((p for p in pages if p.pk == page_id), None)
            if focus_page is None:  # 남의 페이지도 존재를 숨긴다
                return Response(PAGE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        else:
            focus_page = pages[0] if pages else None

        return Response({
            'stats': stats,
            'pages': [
                {
                    'pageId': p.pk, 'title': p.title, 'menu': _menu(p), 'status': p.status,
                    'versionCount': p.version_count, 'overcome': p.overcome,
                    'lastBakedAt': p.last_baked_at,
                }
                for p in pages
            ],
            'focus': self._focus(focus_page) if focus_page else None,
        })

    @staticmethod
    def _focus(page):
        versions = list(
            Version.objects.filter(page=page).order_by('version_no')
            .values('id', 'version_no', 'rating', 'ingredients')
        )
        return {
            'pageId': page.pk,
            'title': page.title,
            'menu': _menu(page),
            'goal': page.goal,
            'ratings': [
                {'versionId': v['id'], 'versionNo': v['version_no'], 'rating': v['rating']} for v in versions
            ],
            'ingredientChanges': ingredient_changes([(v['version_no'], v['ingredients']) for v in versions]),
        }
