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
from ai.models import AIAnalysis, ChatSession
from bakings.models import BakingPage, Version
from bakings.serializers import _photo_url
from bakings.views import PAGE_NOT_FOUND
from community.recipe_book import version_changes

from .aggregates import ingredient_changes, month_starts
from .serializers import DashboardQuerySerializer, DashboardSerializer

SAVED_CHAT_LIMIT = 3  # 대시보드에 보여 줄 저장한 대화 수. 전체는 GET /chat/sessions/?saved=true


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
            'recentVersion': self._recent_version(user, request),
            **self._saved_chats(user),
        })

    @staticmethod
    def _saved_chats(user):
        """저장한 몽실이 대화 (OVENOTE-161). 최근 저장한 3개 + 전체 수."""
        saved = ChatSession.objects.filter(user=user, saved_at__isnull=False)
        recent = saved.annotate(message_count=Count('messages')).order_by('-saved_at', '-id')[:SAVED_CHAT_LIMIT]
        return {
            'savedChats': [
                {
                    'sessionId': s.pk, 'title': s.title, 'summary': s.summary, 'versionId': s.version_id,
                    'messageCount': s.message_count, 'savedAt': s.saved_at,
                }
                for s in recent
            ],
            'savedChatCount': saved.count(),
        }

    @staticmethod
    def _recent_version(user, request):
        """메인 홈 '최근 남긴 기록' (OVENOTE-154). 내가 가장 최근에 쓴 버전(비공개 포함), 없으면 None.

        바꾼 점은 같은 페이지의 바로 앞 버전(비공개 포함) 대비. 내 기록만 보는 화면이라 공개 여부를 따지지 않는다.
        """
        current = (
            Version.objects.filter(page__user=user)
            .select_related('page__menu')
            .annotate(has_analysis=Exists(AIAnalysis.objects.filter(version=OuterRef('pk'))))
            .order_by('-created_at', '-id')
            .first()
        )
        if current is None:
            return None
        previous = (
            Version.objects.filter(page_id=current.page_id, version_no__lt=current.version_no)
            .order_by('-version_no').first()
        )
        photo = current.photos.order_by('order', 'id').first()
        return {
            'versionId': current.pk,
            'versionNo': current.version_no,
            'pageId': current.page_id,
            'pageTitle': current.page.title,
            'menu': _menu(current.page),
            'thumbnailUrl': _photo_url(photo, request) if photo else None,
            'resultText': current.symptom_text,
            'changes': version_changes(previous, current),
            'isPublic': current.is_public,
            'hasAnalysis': current.has_analysis,
            'createdAt': current.created_at,
        }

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
