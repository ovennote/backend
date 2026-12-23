"""레시피북·북마크 (OVENOTE-36), 피드·하트·댓글 (OVENOTE-123)

- 완성 레시피: 내 페이지 중 별 5개 버전이 있거나(극복 배지) 상태를 '완료'로 바꾼 것
- 북마크: 내가 저장한 남의 페이지. 남에게 안 보이게 된 페이지(공개 버전 0개)는 목록·개수에서 빠진다
- AI 분석 이력: 내 버전에 저장된 AI 분석 결과. 최근에 분석한 순
- 피드: 남의 공개 버전을 한 장씩 (Figma v2 · explore "다른 오븐의 작은 시도들")
- 하트·댓글: 버전 대상. 볼 수 없는 버전(남의 비공개)은 404로 존재를 숨긴다
"""
from collections import defaultdict

from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, IntegerField, Max, OuterRef, Prefetch, Q, Subquery, Value
from django.db.models.functions import Coalesce
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from accounts.models import Follow
from ai.models import AIAnalysis
from ai.runner import content_hash
from ai.similar_failures import search_failures, similar_to_my_version
from accounts.serializers import ErrorSerializer, UserSummarySerializer
from bakings.models import BakingPage, Menu, Version, VersionPhoto, VersionSymptom
from bakings.menu_images import photo_or_menu_image
from bakings.outcome import is_first_try, is_success, succeeded_exists, success_q
from bakings.serializers import _photo_url
from bakings.views import PAGE_NOT_FOUND, VERSION_NOT_FOUND
from config.pagination import BrowsePagination, ListPagination

from .models import Bookmark, Comment, Like
from .recipe_book import pick_highlight, version_changes
from .serializers import (
    AnalysisNoteSerializer,
    BookmarkStateSerializer,
    CommentListSerializer,
    CommentSerializer,
    CommentWriteSerializer,
    FeedQuerySerializer,
    FeedSerializer,
    LikeStateSerializer,
    RecipeBookQuerySerializer,
    RecipeBookSerializer,
    SimilarFailureListSerializer,
    SimilarFailureQuerySerializer,
    SimilarToVersionSerializer,
)

OWN_PAGE_BOOKMARK = {'code': 'OWN_PAGE_BOOKMARK', 'message': '내 페이지는 북마크하지 않아도 레시피북에서 볼 수 있어요.'}
AUTH_REQUIRED = {'code': 'AUTH_REQUIRED', 'message': '로그인하면 팔로우한 사람의 기록을 볼 수 있어요.'}
COMMENT_NOT_FOUND = {'code': 'COMMENT_NOT_FOUND', 'message': '댓글을 찾을 수 없어요.'}
NOT_COMMENT_OWNER = {'code': 'NOT_COMMENT_OWNER', 'message': '본인 댓글만 고치거나 지울 수 있어요.'}


def completed_pages(user):
    """내 완성 레시피. 최근에 구운 순."""
    return (
        BakingPage.objects.filter(user=user)
        .annotate(overcome=succeeded_exists())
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


def _highlight(versions, request, menu):
    current, previous = pick_highlight(versions)
    if current is None:
        return None
    photos = list(current.photos.all())
    return {
        'versionId': current.id,
        'versionNo': current.version_no,
        'outcome': current.outcome,
        'rating': current.rating,
        'thumbnailUrl': photo_or_menu_image(_photo_url(photos[0], request) if photos else None, menu, request),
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
        'coverImageUrl': page.cover_url(request),
        'status': page.status,
        'versionCount': len(versions),
        'latestVersionNo': versions[-1].version_no if versions else None,
        'overcomeBadge': any(is_success(v) for v in versions),
        'firstTryBadge': is_first_try(versions),
        'highlight': _highlight(versions, request, page.menu),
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


def _analysis_note(analysis, request):
    version = analysis.version
    photos = list(version.photos.all())
    return {
        'analysisId': analysis.id,
        'versionId': version.id,
        'versionNo': version.version_no,
        'pageId': version.page_id,
        'pageTitle': version.page.title,
        'menu': {'menuId': version.page.menu_id, 'name': version.page.menu.name},
        'thumbnailUrl': photo_or_menu_image(
            _photo_url(photos[0], request) if photos else None, version.page.menu, request),
        'cause': analysis.cause,
        'improvements': analysis.improvements,
        'isGuess': analysis.is_guess,
        'analysisStale': analysis.content_hash != content_hash(version),
        'createdAt': analysis.created_at,
    }


class RecipeBookAnalysesView(APIView):
    """GET /api/v1/recipe-book/analyses/?page&size — 레시피북 'AI 분석 이력' 탭 (OVENOTE-36)

    분석은 본인만 요청할 수 있어서 내 버전의 분석만 나온다. 비공개 버전도 포함.
    """

    @extend_schema(
        parameters=[
            OpenApiParameter('page', int, required=False),
            OpenApiParameter('size', int, required=False, description='기본 20, 최대 50. 최근 AI 분석 노트는 size=2'),
        ],
        responses={200: AnalysisNoteSerializer(many=True)},
        tags=['recipe-book'],
    )
    def get(self, request):
        analyses = (
            AIAnalysis.objects.filter(version__page__user=request.user)
            .select_related('version__page__menu')
            .prefetch_related('version__photos', 'version__symptoms')
            .order_by('-created_at', '-id')
        )
        paginator = ListPagination()
        page = paginator.paginate_queryset(analyses, request, view=self)
        return paginator.get_paginated_response([_analysis_note(a, request) for a in page])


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


# ---- 피드 · 하트 · 댓글 (OVENOTE-123, API 명세 10장) ----


def _count_of(model):
    """버전별 행 수. JOIN 두 개를 같이 세면 곱해지므로 서브쿼리로 센다."""
    rows = model.objects.filter(version=OuterRef('pk')).order_by().values('version').annotate(n=Count('id'))
    return Coalesce(Subquery(rows.values('n')[:1], output_field=IntegerField()), Value(0))


def feed_queryset(user, *, scope='all', category=None, group=None, menu_id=None, symptom_ids=None, q='', sort='latest'):
    """보는 사람 기준 피드. 남의 공개 버전만, 내 글은 빼고(Figma "다른 오븐의 작은 시도들")."""
    qs = Version.objects.filter(is_public=True)
    if user.is_authenticated:
        qs = qs.exclude(page__user=user)
    if scope == 'following':
        # 내가 팔로우한 사람의 공개 버전만 (OVENOTE-49)
        qs = qs.filter(page__user__in=Follow.objects.filter(follower=user).values('following'))
    if category:
        qs = qs.filter(page__menu__category=category)
    if group:
        qs = qs.filter(page__menu__group=group)
    if menu_id:
        qs = qs.filter(page__menu_id=menu_id)
    if symptom_ids:
        qs = qs.filter(Exists(VersionSymptom.objects.filter(version=OuterRef('pk'), tag_id__in=symptom_ids)))
    if q:
        qs = qs.filter(
            Q(page__title__icontains=q)
            | Q(page__menu__name__icontains=q)
            | Q(symptom_text__icontains=q)
            | Exists(VersionSymptom.objects.filter(version=OuterRef('pk'), tag__name__icontains=q))
        )

    qs = qs.annotate(like_count=_count_of(Like), comment_count=_count_of(Comment))
    if user.is_authenticated:
        qs = qs.annotate(
            is_liked=Exists(Like.objects.filter(version=OuterRef('pk'), user=user)),
            is_bookmarked=Exists(Bookmark.objects.filter(page=OuterRef('page_id'), user=user)),
        )
    else:
        qs = qs.annotate(is_liked=Value(False), is_bookmarked=Value(False))

    order = ['-created_at', '-id'] if sort == 'latest' else ['-like_count', '-created_at', '-id']
    return qs.select_related('page__menu', 'page__user').prefetch_related(
        Prefetch('photos', queryset=VersionPhoto.objects.order_by('order', 'id')),
        Prefetch('versionsymptom_set', queryset=VersionSymptom.objects.select_related('tag').order_by('id'),
                 to_attr='symptom_links'),
    ).order_by(*order)


def _public_siblings(versions):
    """카드에 나온 버전들의 페이지별 공개 버전(version_no 오름차순). 바뀐 점·극복 배지 계산용."""
    grouped = defaultdict(list)
    siblings = (
        Version.objects.filter(page_id__in={v.page_id for v in versions}, is_public=True)
        .only('id', 'page_id', 'version_no', 'outcome', 'rating', 'oven_temp', 'bake_minutes', 'rest_minutes',
              'rest_type', 'ingredients')
        .order_by('page_id', 'version_no')
    )
    for sibling in siblings:
        grouped[sibling.page_id].append(sibling)
    return grouped


def _feed_item(version, siblings, request):
    previous = None
    for sibling in siblings:
        if sibling.version_no >= version.version_no:
            break
        previous = sibling
    photos = list(version.photos.all())
    page = version.page
    return {
        'versionId': version.id,
        'pageId': page.id,
        'versionNo': version.version_no,
        'pageTitle': page.title,
        'menuId': page.menu_id,
        'menuName': page.menu.name,
        'author': UserSummarySerializer(page.user, context={'request': request}).data,
        'thumbnailUrl': photo_or_menu_image(_photo_url(photos[0], request) if photos else None, page.menu, request),
        'symptoms': [link.tag.name for link in version.symptom_links],
        'resultText': version.symptom_text,
        'changes': version_changes(previous, version),
        'outcome': version.outcome,
        'rating': version.rating,
        'likeCount': version.like_count,
        'commentCount': version.comment_count,
        'isLiked': bool(version.is_liked),
        'isBookmarked': bool(version.is_bookmarked),
        'overcomeBadge': any(is_success(s) for s in siblings),
        'firstTryBadge': is_first_try(siblings),
        'createdAt': version.created_at,
    }


class FeedView(APIView):
    """GET /api/v1/feed/?type=all|following&menuId&symptomIds=3,5&q&sort=latest|popular&page&size"""

    permission_classes = [AllowAny]

    @extend_schema(
        parameters=[
            OpenApiParameter('type', str, enum=['all', 'following'], required=False,
                             description='all: 전체(기본) / following: 팔로우한 사람만 (로그인 필요)'),
            OpenApiParameter('sort', str, enum=['latest', 'popular'], required=False,
                             description='latest: 최신순(기본) / popular: 하트 많은 순'),
            OpenApiParameter('category', str, enum=Menu.Category.values, required=False,
                             description='대분류. 메뉴를 고르지 않아도 그 분류의 기록만 (OVENOTE-166)'),
            OpenApiParameter('group', str, required=False,
                             description='중분류 (쿠키·구움과자, 식사빵…). GET /menus/의 group 값 (OVENOTE-172)'),
            OpenApiParameter('menuId', int, required=False),
            OpenApiParameter('symptomIds', str, required=False, description='증상 태그 id 쉼표 구분. 하나라도 있으면 포함'),
            OpenApiParameter('q', str, required=False, description='페이지 제목·메뉴·증상 태그·증상 설명 검색 (50자)'),
            OpenApiParameter('page', int, required=False),
            OpenApiParameter('size', int, required=False, description='기본 20, 최대 90 (탐색 화면은 30·60·90)'),
        ],
        responses={200: FeedSerializer, 400: None, 401: ErrorSerializer},
        tags=['feed'],
    )
    def get(self, request):
        query = FeedQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        if data['type'] == 'following' and not request.user.is_authenticated:
            return Response(AUTH_REQUIRED, status=status.HTTP_401_UNAUTHORIZED)

        source = feed_queryset(
            request.user, scope=data['type'], category=data.get('category'), group=data.get('group') or None,
            menu_id=data.get('menuId'),
            symptom_ids=data.get('symptomIds'), q=data.get('q', ''), sort=data['sort'],
        )
        paginator = BrowsePagination()
        versions = paginator.paginate_queryset(source, request, view=self)
        siblings = _public_siblings(versions)
        items = [_feed_item(v, siblings[v.page_id], request) for v in versions]
        return paginator.get_paginated_response(items)


# ---- '나도 같은 실패' 검색 (OVENOTE-156, API 명세 11장) ----


class SimilarSearchThrottle(UserRateThrottle):
    """검색어 임베딩 1번 = GMS 크레딧이라 사용자(비로그인은 IP)당 횟수를 묶는다."""
    scope = 'similar_search'


def _solved_versions(page_ids):
    """{페이지 id: 극복한 첫 공개 버전 id} = 공개 성공 기록 중 가장 먼저 쓴 것 (극복 글 추천과 같은 기준)."""
    solved = {}
    for page_id, version_id in (
        Version.objects.filter(success_q(), page_id__in=page_ids, is_public=True)
        .order_by('version_no', 'id')
        .values_list('page_id', 'id')
    ):
        solved.setdefault(page_id, version_id)
    return solved


def _similar_response(request, view, ranked, method):
    """[(version_id, score)] → 피드 카드 + similarity · solvedInVersionId. 순위는 그대로, 한 쪽씩 나눠 준다."""
    paginator = ListPagination()
    page_rows = paginator.paginate_queryset(ranked, request, view=view)
    scores = dict(page_rows)
    versions = {v.id: v for v in feed_queryset(request.user).filter(pk__in=scores)}
    siblings = _public_siblings(list(versions.values()))
    solved = _solved_versions({v.page_id for v in versions.values()})
    items = []
    for version_id, score in page_rows:
        version = versions.get(version_id)
        if version is None:  # 순위를 매긴 뒤 비공개·삭제됨
            continue
        item = _feed_item(version, siblings[version.page_id], request)
        item['similarity'] = score
        item['solvedInVersionId'] = solved.get(version.page_id)
        items.append(item)
    response = paginator.get_paginated_response(items)
    response.data['method'] = method
    return response


SIMILAR_PAGE_PARAMS = [
    OpenApiParameter('page', int, required=False),
    OpenApiParameter('size', int, required=False, description='기본 20, 최대 50 (결과는 상위 30개까지)'),
]


class SimilarFailureSearchView(APIView):
    """GET /api/v1/search/similar-failures/?q&menuId&symptomIds&overcomeOnly&page&size"""

    permission_classes = [AllowAny]
    throttle_classes = [SimilarSearchThrottle]

    @extend_schema(
        parameters=[
            OpenApiParameter('q', str, required=True, description='찾고 싶은 실패 설명 (100자)'),
            OpenApiParameter('menuId', int, required=False),
            OpenApiParameter('symptomIds', str, required=False, description='증상 태그 id 쉼표 구분. 하나라도 겹치면 포함'),
            OpenApiParameter('overcomeOnly', bool, required=False, description='true면 극복 완료 페이지의 글만'),
            *SIMILAR_PAGE_PARAMS,
        ],
        responses={200: SimilarFailureListSerializer, 400: None, 429: ErrorSerializer},
        tags=['search'],
    )
    def get(self, request):
        query = SimilarFailureQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        user = request.user if request.user.is_authenticated else None
        ranked, method = search_failures(
            data['q'].strip(), account=user, menu_id=data.get('menuId'), symptom_ids=data.get('symptomIds'),
            overcome_only=data['overcomeOnly'], exclude_user=user.pk if user else None,
        )
        return _similar_response(request, self, ranked, method)


class VersionSimilarFailuresView(APIView):
    """POST /api/v1/versions/{id}/similar/ — 내 기록과 비슷한 남의 실패 (같은 메뉴에서)"""

    throttle_classes = [SimilarSearchThrottle]

    @extend_schema(
        request=SimilarToVersionSerializer,
        parameters=SIMILAR_PAGE_PARAMS,
        responses={200: SimilarFailureListSerializer, 401: ErrorSerializer, 404: ErrorSerializer,
                   429: ErrorSerializer},
        tags=['search'],
    )
    def post(self, request, version_id):
        version = (
            Version.objects.filter(pk=version_id, page__user=request.user)
            .select_related('page__menu', 'page__user').prefetch_related('symptoms').first()
        )
        if version is None:  # 남의 글·없는 글: 내 글에서만 찾을 수 있다
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = SimilarToVersionSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        ranked, method = similar_to_my_version(version, overcome_only=body.validated_data['overcomeOnly'])
        return _similar_response(request, self, ranked, method)


def _visible_version(request, version_id):
    return Version.objects.visible_to(request.user).filter(pk=version_id).first()


class VersionLikeView(APIView):
    """POST·DELETE /api/v1/versions/{versionId}/likes/ — 하트·하트 취소

    두 번 눌러도 409 없이 지금 상태를 돌려준다(ERD 수정안 15).
    """

    def _state(self, version, is_liked):
        return Response({'isLiked': is_liked, 'likeCount': version.likes.count()})

    @extend_schema(request=None, responses={200: LikeStateSerializer, 404: ErrorSerializer}, tags=['feed'])
    def post(self, request, version_id):
        version = _visible_version(request, version_id)
        if version is None:
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            with transaction.atomic():
                Like.objects.get_or_create(user=request.user, version=version)
        except IntegrityError:  # 동시에 두 번 눌린 경우: 이미 하트
            pass
        return self._state(version, True)

    @extend_schema(request=None, responses={200: LikeStateSerializer, 404: ErrorSerializer}, tags=['feed'])
    def delete(self, request, version_id):
        version = _visible_version(request, version_id)
        if version is None:
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        Like.objects.filter(user=request.user, version=version).delete()
        return self._state(version, False)


class CommentThrottle(UserRateThrottle):
    scope = 'comment'


class VersionCommentListView(APIView):
    """GET·POST /api/v1/versions/{versionId}/comments/ — 댓글 목록(오래된 순)·작성"""

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return super().get_permissions()

    def get_throttles(self):
        if self.request.method == 'POST':
            return [CommentThrottle()]
        return super().get_throttles()

    @extend_schema(
        parameters=[
            OpenApiParameter('page', int, required=False),
            OpenApiParameter('size', int, required=False, description='기본 20, 최대 50'),
        ],
        responses={200: CommentListSerializer, 404: ErrorSerializer},
        tags=['feed'],
    )
    def get(self, request, version_id):
        version = _visible_version(request, version_id)
        if version is None:
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        paginator = ListPagination()
        comments = paginator.paginate_queryset(
            Comment.objects.filter(version=version).select_related('user'), request, view=self,
        )
        data = CommentSerializer(comments, many=True, context={'request': request}).data
        return paginator.get_paginated_response(data)

    @extend_schema(
        request=CommentWriteSerializer,
        responses={201: CommentSerializer, 400: None, 404: ErrorSerializer},
        tags=['feed'],
    )
    def post(self, request, version_id):
        version = _visible_version(request, version_id)
        if version is None:
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = CommentWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        comment = Comment.objects.create(user=request.user, version=version, content=body.validated_data['content'])
        return Response(CommentSerializer(comment, context={'request': request}).data, status=status.HTTP_201_CREATED)


class CommentDetailView(APIView):
    """PATCH·DELETE /api/v1/comments/{commentId}/ — 본인 댓글만"""

    def _comment(self, request, comment_id):
        """(댓글, 에러 응답). 볼 수 없는 버전의 댓글은 404로 숨긴다."""
        comment = (
            Comment.objects.select_related('user')
            .filter(pk=comment_id, version__in=Version.objects.visible_to(request.user))
            .first()
        )
        if comment is None:
            return None, Response(COMMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if comment.user_id != request.user.id:
            return None, Response(NOT_COMMENT_OWNER, status=status.HTTP_403_FORBIDDEN)
        return comment, None

    @extend_schema(
        request=CommentWriteSerializer,
        responses={200: CommentSerializer, 400: None, 403: ErrorSerializer, 404: ErrorSerializer},
        tags=['feed'],
    )
    def patch(self, request, comment_id):
        comment, error = self._comment(request, comment_id)
        if error:
            return error
        body = CommentWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        comment.content = body.validated_data['content']
        comment.save(update_fields=['content', 'updated_at'])
        return Response(CommentSerializer(comment, context={'request': request}).data)

    @extend_schema(request=None, responses={204: None, 403: ErrorSerializer, 404: ErrorSerializer}, tags=['feed'])
    def delete(self, request, comment_id):
        comment, error = self._comment(request, comment_id)
        if error:
            return error
        comment.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
