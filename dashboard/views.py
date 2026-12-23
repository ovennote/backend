"""대시보드 (OVENOTE-35) — Figma v2 · dashboard / 꾸준히 구운 만큼, 쌓인 변화

내 데이터만 보여 주므로 비공개 버전까지 모두 센다.
목표 달성도는 AI 점수가 아니라 사용자 별점(docs AI 설계안 3-3)으로 그린다.
"""
from collections import defaultdict

from django.db.models import Count, Exists, Max, OuterRef, Prefetch
from django.db.models.functions import Coalesce
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Follow
from accounts.serializers import ErrorSerializer, UserSummarySerializer
from ai.models import AIAnalysis, ChatSession
from bakings.models import BakingPage, SymptomTag, Version, VersionPhoto
from bakings.outcome import badge_annotations
from bakings.menu_images import photo_or_menu_image
from bakings.serializers import _photo_url
from bakings.views import PAGE_NOT_FOUND
from community.models import Bookmark, Comment, Like
from community.recipe_book import version_changes
from config.pagination import ListPagination

from .aggregates import (
    change_counts, ingredient_changes, month_starts, monthly_activity, symptom_summary,
)
from .serializers import DashboardQuerySerializer, DashboardRecentVersionSerializer, DashboardSerializer

SAVED_CHAT_LIMIT = 3  # 대시보드에 보여 줄 저장한 대화 수. 전체는 GET /chat/sessions/?saved=true
RECIPE_BOOK_LIMIT = 3  # 대시보드에 보여 줄 최근 담은 레시피 수. 전체는 레시피북 화면


def my_versions(user):
    """내 버전(비공개 포함) 최신순. 첫 사진·AI 분석 여부를 함께 읽는다 (최근 기록 카드·목록 공통)"""
    return (
        Version.objects.filter(page__user=user)
        .select_related('page__menu')
        .annotate(has_analysis=Exists(AIAnalysis.objects.filter(version=OuterRef('pk'))))
        .prefetch_related(Prefetch('photos', queryset=VersionPhoto.objects.order_by('order', 'id'),
                                   to_attr='ordered_photos'))
        .order_by('-created_at', '-id')
    )


def previous_versions(versions):
    """버전마다 같은 페이지의 바로 앞 버전(비공개 포함). 페이지들의 버전을 쿼리 1번으로 읽는다. {versionId: 앞 버전 또는 None}"""
    by_page = defaultdict(list)
    page_ids = {v.page_id for v in versions}
    if page_ids:
        for v in Version.objects.filter(page_id__in=page_ids).only(
            'id', 'page_id', 'version_no', 'oven_temp', 'bake_minutes', 'rest_minutes', 'rest_type', 'ingredients',
        ).order_by('version_no'):
            by_page[v.page_id].append(v)
    result = {}
    for current in versions:
        earlier = [v for v in by_page[current.page_id] if v.version_no < current.version_no]
        result[current.pk] = earlier[-1] if earlier else None
    return result


def recent_version_item(current, previous, request):
    """최근 기록 한 줄 (DashboardRecentVersionSerializer 모양). current는 my_versions()에서 읽은 버전"""
    photos = getattr(current, 'ordered_photos', None)
    if photos is None:
        photos = list(current.photos.order_by('order', 'id')[:1])
    photo = photos[0] if photos else None
    return {
        'versionId': current.pk,
        'versionNo': current.version_no,
        'pageId': current.page_id,
        'pageTitle': current.page.title,
        'menu': _menu(current.page),
        'thumbnailUrl': photo_or_menu_image(_photo_url(photo, request) if photo else None, current.page.menu, request),
        'resultText': current.symptom_text,
        'changes': version_changes(previous, current),
        'isPublic': current.is_public,
        'hasAnalysis': current.has_analysis,
        'createdAt': current.created_at,
    }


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
                **badge_annotations(),
                last_baked_at=Coalesce(Max('versions__created_at'), 'created_at'),
            )
            .order_by('-last_baked_at', '-id')
        )

        now = timezone.localtime()
        this_month, last_month = month_starts(now)
        # 내 버전 전부를 한 번에 읽어 통계·전체 현황을 계산한다 (개인 데이터라 많지 않다)
        versions = list(
            Version.objects.filter(page__user=user)
            .only('id', 'page_id', 'version_no', 'outcome', 'rating', 'is_public', 'created_at',
                  'oven_temp', 'bake_minutes', 'rest_minutes', 'rest_type', 'ingredients')
            .prefetch_related(Prefetch('symptoms', queryset=SymptomTag.objects.select_related('menu')))
            .order_by('page_id', 'version_no', 'id')
        )
        by_page = defaultdict(list)
        for v in versions:
            by_page[v.page_id].append(v)

        stats = {
            'pageCount': len(pages),
            'versionCount': sum(p.version_count for p in pages),
            'overcomeCount': sum(1 for p in pages if p.overcome),
            'firstTryCount': sum(1 for p in pages if p.first_try),
            'versionsThisMonth': sum(1 for v in versions if v.created_at >= this_month),
            'versionsLastMonth': sum(1 for v in versions if last_month <= v.created_at < this_month),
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
                    'versionCount': p.version_count, 'overcome': p.overcome, 'firstTry': p.first_try,
                    'lastBakedAt': p.last_baked_at,
                    'latestVersionId': by_page[p.pk][-1].pk if by_page[p.pk] else None,
                    'latestRating': by_page[p.pk][-1].rating if by_page[p.pk] else None,
                }
                for p in pages
            ],
            'overview': self._overview(user, request, pages, versions, by_page, now),
            'focus': self._focus(focus_page) if focus_page else None,
            'recentVersion': self._recent_version(user, request),
            **self._saved_chats(user),
        })

    @staticmethod
    def _overview(user, request, pages, versions, by_page, now):
        """사용자 전체 현황 (OVENOTE-168). 노트 하나가 아니라 내 베이킹 전반을 요약한다."""
        tz = timezone.get_current_timezone()
        ratings = [v.rating for v in versions if v.rating is not None]
        book = (
            Bookmark.objects.filter(user=user, page__in=BakingPage.objects.visible_to(user))
            .select_related('page__menu', 'page__user')
            .order_by('-created_at', '-id')
        )
        recent_book = list(book[:RECIPE_BOOK_LIMIT])
        return {
            'inProgressCount': sum(1 for p in pages if p.status == BakingPage.Status.IN_PROGRESS),
            'doneCount': sum(1 for p in pages if p.status == BakingPage.Status.DONE),
            'averageRating': round(sum(ratings) / len(ratings), 1) if ratings else None,
            'ratedCount': len(ratings),
            'analyzedVersionCount': AIAnalysis.objects.filter(version__page__user=user).count(),
            'activity': monthly_activity([(v.created_at.astimezone(tz), v.rating) for v in versions], now),
            'symptoms': symptom_summary({
                # '기타'는 '자주 만난 증상'으로 셀 이름이 아니다 (OVENOTE-177)
                page_id: [[(t.pk, t.name, t.menu.name) for t in v.symptoms.all() if not t.is_other]
                          for v in page_versions]
                for page_id, page_versions in by_page.items()
            }),
            'changes': change_counts([
                version_changes(previous, current)
                for page_versions in by_page.values()
                for previous, current in zip(page_versions, page_versions[1:])
            ]),
            'reactions': {
                'publicVersionCount': sum(1 for v in versions if v.is_public),
                'likesReceived': Like.objects.filter(version__page__user=user).exclude(user=user).count(),
                'commentsReceived': Comment.objects.filter(version__page__user=user).exclude(user=user).count(),
                'bookmarksReceived': Bookmark.objects.filter(page__user=user).exclude(user=user).count(),
                'followerCount': Follow.objects.filter(following=user).count(),
                'followingCount': Follow.objects.filter(follower=user).count(),
            },
            'recipeBook': {
                'count': book.count() if len(recent_book) == RECIPE_BOOK_LIMIT else len(recent_book),
                'recent': [
                    {
                        'pageId': b.page_id, 'title': b.page.title, 'menu': _menu(b.page),
                        'author': UserSummarySerializer(b.page.user, context={'request': request}).data,
                    }
                    for b in recent_book
                ],
            },
        }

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
        current = my_versions(user).first()
        if current is None:
            return None
        return recent_version_item(current, previous_versions([current])[current.pk], request)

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


class MyVersionListView(generics.ListAPIView):
    """GET /api/v1/users/me/versions/?page&size — 내 버전 최신순 (OVENOTE-196, 나의 연구실 '최근 베이킹 기록')

    비공개 포함, 쓴 순서(최신 먼저). 한 줄 모양은 대시보드 recentVersion과 같다:
    첫 사진(없으면 메뉴 기본 이미지)·페이지 제목·버전 번호·같은 페이지 바로 앞 버전 대비 바꾼 점.
    """

    serializer_class = DashboardRecentVersionSerializer
    pagination_class = ListPagination

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):  # 스키마 생성 시엔 로그인 사용자가 없음
            return Version.objects.none()
        return my_versions(self.request.user)

    @extend_schema(tags=['dashboard'])
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def list(self, request, *args, **kwargs):
        versions = self.paginate_queryset(self.get_queryset())
        previous = previous_versions(versions)
        items = [recent_version_item(v, previous[v.pk], request) for v in versions]
        # DashboardView와 같은 dict를 그대로 내보낸다(menu가 이미 {menuId, name} 형태). serializer_class는 스키마용.
        return self.get_paginated_response(items)
