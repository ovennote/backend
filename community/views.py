"""레시피북·북마크 (OVENOTE-36) — Figma v2 · book / 나만의 레시피북

- 완성 레시피: 내 페이지 중 별 5개 버전이 있거나(극복 배지) 상태를 '완료'로 바꾼 것
- 북마크: 내가 저장한 남의 페이지. 남에게 안 보이게 된 페이지(공개 버전 0개)는 목록·개수에서 빠진다
"""
from collections import defaultdict

from django.db import IntegrityError, transaction
from django.db.models import Exists, Max, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.serializers import ErrorSerializer, UserSummarySerializer
from bakings.models import BakingPage, Version
from bakings.serializers import _photo_url
from bakings.views import PAGE_NOT_FOUND
from config.pagination import ListPagination

from .models import Bookmark
from .recipe_book import OVERCOME_RATING, pick_highlight, version_changes
from .serializers import BookmarkStateSerializer, RecipeBookQuerySerializer, RecipeBookSerializer

OWN_PAGE_BOOKMARK = {'code': 'OWN_PAGE_BOOKMARK', 'message': '내 페이지는 북마크하지 않아도 레시피북에서 볼 수 있어요.'}


def completed_pages(user):
    """내 완성 레시피. 최근에 구운 순."""
    return (
        BakingPage.objects.filter(user=user)
        .annotate(overcome=Exists(Version.objects.filter(page=OuterRef('pk'), rating=OVERCOME_RATING)))
        .filter(Q(overcome=True) | Q(status=BakingPage.Status.DONE))
        .annotate(last_baked_at=Coalesce(Max('versions__created_at'), 'created_at'))
        .select_related('menu', 'user')
        .order_by('-last_baked_at', '-id')
    )


def bookmarked_pages(user):
    """내가 저장한 페이지 중 지금도 볼 수 있는 것. 최근에 저장한 순."""
    mine = Bookmark.objects.filter(user=user, page=OuterRef('pk'))
    return (
        BakingPage.objects.filter(Exists(mine))
        .exclude(user=user)
        .filter(Exists(Version.objects.filter(page=OuterRef('pk'), is_public=True)))
        .annotate(bookmarked_at=Subquery(mine.values('created_at')[:1]))
        .select_related('menu', 'user')
        .order_by('-bookmarked_at', '-id')
    )


def _versions_by_page(pages, public_only):
    qs = Version.objects.filter(page__in=pages).prefetch_related('photos').order_by('page_id', 'version_no')
    if public_only:
        qs = qs.filter(is_public=True)
    grouped = defaultdict(list)
    for version in qs:
        grouped[version.page_id].append(version)
    return grouped


def _highlight(versions, request):
    current, previous = pick_highlight(versions)
    if current is None:
        return None
    photos = list(current.photos.all())
    return {
        'versionId': current.id,
        'versionNo': current.version_no,
        'rating': current.rating,
        'thumbnailUrl': _photo_url(photos[0], request) if photos else None,
        'resultText': current.symptom_text,
        'createdAt': current.created_at,
        'changes': version_changes(previous, current),
    }


def _item(page, versions, request):
    return {
        'pageId': page.id,
        'title': page.title,
        'menu': {'menuId': page.menu_id, 'name': page.menu.name},
        'author': UserSummarySerializer(page.user, context={'request': request}).data,
        'coverImageUrl': page.cover_image_url,
        'status': page.status,
        'versionCount': len(versions),
        'latestVersionNo': versions[-1].version_no if versions else None,
        'overcomeBadge': any(v.rating == OVERCOME_RATING for v in versions),
        'highlight': _highlight(versions, request),
        'bookmarkedAt': getattr(page, 'bookmarked_at', None),
    }


class RecipeBookView(APIView):
    """GET /api/v1/recipe-book/?tab=completed|bookmarks&page&size — 나만의 레시피북"""

    @extend_schema(
        parameters=[
            OpenApiParameter('tab', str, enum=['completed', 'bookmarks'], required=False,
                             description='completed: 내 완성 레시피(기본) / bookmarks: 저장한 남의 페이지'),
            OpenApiParameter('page', int, required=False),
            OpenApiParameter('size', int, required=False, description='기본 20, 최대 50'),
        ],
        responses={200: RecipeBookSerializer, 400: None},
        tags=['recipe-book'],
    )
    def get(self, request):
        query = RecipeBookQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        tab = query.validated_data['tab']

        completed = completed_pages(request.user)
        bookmarks = bookmarked_pages(request.user)
        source = completed if tab == 'completed' else bookmarks

        paginator = ListPagination()
        pages = paginator.paginate_queryset(source, request, view=self)
        # 내 페이지는 비공개 버전까지, 남의 페이지는 공개 버전만 보여 준다
        versions = _versions_by_page(pages, public_only=(tab == 'bookmarks'))
        items = [_item(page, versions[page.id], request) for page in pages]

        response = paginator.get_paginated_response(items)
        response.data = {
            'completedCount': completed.count(),
            'bookmarkCount': bookmarks.count(),
            **response.data,
        }
        return response


class PageBookmarkView(APIView):
    """POST·DELETE /api/v1/pages/{pageId}/bookmark/ — 북마크 저장·취소

    두 번 눌러도 에러 없이 지금 상태를 돌려준다(ERD 수정안 15, 하트와 같은 규칙).
    볼 수 없는 페이지는 404로 존재를 숨기고, 내 페이지는 저장하지 않는다.
    """

    def _page(self, request, page_id):
        return BakingPage.objects.visible_to(request.user).filter(pk=page_id).first()

    def _state(self, page, is_bookmarked):
        return Response({'isBookmarked': is_bookmarked, 'bookmarkCount': page.bookmarks.count()})

    @extend_schema(
        request=None,
        responses={200: BookmarkStateSerializer, 400: ErrorSerializer, 404: ErrorSerializer},
        tags=['recipe-book'],
    )
    def post(self, request, page_id):
        page = self._page(request, page_id)
        if page is None:
            return Response(PAGE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if page.user_id == request.user.id:
            return Response(OWN_PAGE_BOOKMARK, status=status.HTTP_400_BAD_REQUEST)
        try:
            with transaction.atomic():
                Bookmark.objects.get_or_create(user=request.user, page=page)
        except IntegrityError:  # 동시에 두 번 눌린 경우: 이미 저장됨
            pass
        return self._state(page, True)

    @extend_schema(
        request=None,
        responses={200: BookmarkStateSerializer, 404: ErrorSerializer},
        tags=['recipe-book'],
    )
    def delete(self, request, page_id):
        page = self._page(request, page_id)
        if page is None:
            return Response(PAGE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        Bookmark.objects.filter(user=request.user, page=page).delete()
        return self._state(page, False)
