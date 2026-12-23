from django.db import IntegrityError, transaction
from django.contrib.auth import get_user_model
from django.db.models import Count, Exists, Max, OuterRef, Prefetch, Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from accounts.serializers import ErrorSerializer
from accounts.throttles import UploadThrottle
from accounts.views import USER_NOT_FOUND, PublicAPIView
from config.pagination import ListPagination

from .models import BakingPage, Menu, SymptomTag, Version, VersionPhoto, VersionSymptom
from .compare import diff_fields
from .outcome import badge_annotations
from .serializers import (
    ForkRequestSerializer,
    fork_title,
    CompareQuerySerializer,
    CompareSerializer,
    ImageUploadSerializer,
    MenuSerializer,
    PageCoverResponseSerializer,
    PageCoverSerializer,
    PageDetailSerializer,
    PageSummarySerializer,
    PageWriteSerializer,
    remove_cover_file,
    SymptomSerializer,
    SymptomWithMenuSerializer,
    VersionDetailSerializer,
    VersionImageSerializer,
    VersionVisibilitySerializer,
    VersionWriteSerializer,
    WeatherQuerySerializer,
    WeatherSerializer,
)
from .weather import DEFAULT_LOCATION, WeatherUnavailable, current_weather, to_grid

PAGE_NOT_FOUND = {'code': 'PAGE_NOT_FOUND', 'message': '페이지를 찾을 수 없어요.'}
NOT_PAGE_OWNER = {'code': 'NOT_PAGE_OWNER', 'message': '본인 페이지만 수정·삭제할 수 있어요.'}
MENU_NOT_FOUND = {'code': 'MENU_NOT_FOUND', 'message': '메뉴를 찾을 수 없어요.'}
VERSION_NOT_FOUND = {'code': 'VERSION_NOT_FOUND', 'message': '버전을 찾을 수 없어요.'}
NOT_VERSION_OWNER = {'code': 'NOT_VERSION_OWNER', 'message': '본인 기록만 쓰고 고칠 수 있어요.'}
LOCATION_OUT_OF_RANGE = {
    'code': 'LOCATION_OUT_OF_RANGE',
    'message': '기상청 자료가 없는 위치예요. 기온·습도를 직접 입력해 주세요.',
}
WEATHER_UNAVAILABLE = {
    'code': 'WEATHER_UNAVAILABLE',
    'message': '지금은 날씨 정보를 가져올 수 없어요. 기온·습도를 직접 입력해 주세요.',
}


def _page_queryset():
    return BakingPage.objects.select_related('menu', 'user', 'base_recipe')


class MenuListView(PublicAPIView):
    """GET /api/v1/menus/ — 메뉴 목록 (페이지 만들 때 고름)"""

    @extend_schema(responses=MenuSerializer(many=True), tags=['menus'])
    def get(self, request):
        return Response(MenuSerializer(Menu.objects.all(), many=True).data)


class MenuSymptomListView(PublicAPIView):
    """GET /api/v1/menus/{menuId}/symptoms/ — 메뉴별 실패 증상 태그 (버전 작성 때 고름)"""

    @extend_schema(responses={200: SymptomSerializer(many=True), 404: ErrorSerializer}, tags=['menus'])
    def get(self, request, menu_id):
        menu = Menu.objects.filter(pk=menu_id).first()
        if menu is None:
            return Response(MENU_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(SymptomSerializer(menu.symptoms.in_display_order(), many=True).data)


class SymptomListView(PublicAPIView):
    """GET /api/v1/symptoms/ — 모든 메뉴의 증상 태그 (피드에서 '전체 메뉴'일 때 증상으로 좁혀보기)

    이름이 같은 태그가 여러 메뉴에 있으니 화면에서 이름으로 묶어 id를 함께 보낸다.
    """

    @extend_schema(responses=SymptomWithMenuSerializer(many=True), tags=['menus'])
    def get(self, request):
        return Response(SymptomWithMenuSerializer(SymptomTag.objects.in_display_order(), many=True).data)


class PageCreateView(APIView):
    """POST /api/v1/pages/ — 베이킹 페이지 생성"""

    @extend_schema(
        request=PageWriteSerializer,
        responses={201: PageDetailSerializer, 400: None},
        tags=['pages'],
    )
    def post(self, request):
        serializer = PageWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        page = serializer.save(user=request.user)
        return Response(
            PageDetailSerializer(page, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


class PageDetailView(APIView):
    """GET·PATCH·DELETE /api/v1/pages/{pageId}/

    조회는 로그인 선택(남의 페이지는 공개 버전이 있을 때만 보임), 수정·삭제는 본인만.
    볼 수 없는 페이지는 존재 자체를 숨기려고 404로 응답한다(API 명세 0장).
    """

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsAuthenticated()]

    def _get_page(self, request, page_id):
        return _page_queryset().visible_to(request.user).filter(pk=page_id).first()

    @extend_schema(responses={200: PageDetailSerializer, 404: ErrorSerializer}, tags=['pages'])
    def get(self, request, page_id):
        page = self._get_page(request, page_id)
        if page is None:
            return Response(PAGE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(PageDetailSerializer(page, context={'request': request}).data)

    @extend_schema(
        request=PageWriteSerializer,
        responses={200: PageDetailSerializer, 403: ErrorSerializer, 404: ErrorSerializer},
        tags=['pages'],
    )
    def patch(self, request, page_id):
        page = self._get_page(request, page_id)
        if page is None:
            return Response(PAGE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if page.user_id != request.user.id:
            return Response(NOT_PAGE_OWNER, status=status.HTTP_403_FORBIDDEN)

        serializer = PageWriteSerializer(page, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        page = serializer.save()
        return Response(PageDetailSerializer(page, context={'request': request}).data)

    @extend_schema(responses={204: None, 403: ErrorSerializer, 404: ErrorSerializer}, tags=['pages'])
    def delete(self, request, page_id):
        page = self._get_page(request, page_id)
        if page is None:
            return Response(PAGE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if page.user_id != request.user.id:
            return Response(NOT_PAGE_OWNER, status=status.HTTP_403_FORBIDDEN)
        page.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PageCoverView(APIView):
    """POST·DELETE /api/v1/pages/{pageId}/cover/ — 페이지 커버 사진 올리기(교체)·지우기 (OVENOTE-16)

    올린 사진이 커버 URL보다 먼저 쓰인다. 지우면 다시 '최근 버전 첫 사진 → 메뉴 기본 이미지'로 돌아간다.
    """

    parser_classes = [MultiPartParser, FormParser]

    def get_throttles(self):
        # 업로드만 횟수 제한. 지우기는 막을 이유가 없다
        return [UploadThrottle()] if self.request.method == 'POST' else []

    def _own_page(self, request, page_id):
        page = BakingPage.objects.visible_to(request.user).filter(pk=page_id).first()
        if page is None:
            return None, Response(PAGE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if page.user_id != request.user.id:
            return None, Response(NOT_PAGE_OWNER, status=status.HTTP_403_FORBIDDEN)
        return page, None

    @extend_schema(
        request={'multipart/form-data': PageCoverSerializer},
        responses={200: PageCoverResponseSerializer, 400: None, 403: ErrorSerializer, 404: ErrorSerializer},
        tags=['pages'],
    )
    def post(self, request, page_id):
        page, error = self._own_page(request, page_id)
        if error:
            return error
        serializer = PageCoverSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            remove_cover_file(page)  # 예전 사진 파일은 커밋 뒤에 지운다(교체할 때마다 쌓이지 않게)
            page.cover_image = serializer.validated_data['image']
            page.cover_image_url = ''  # 커버는 한 가지만: 올린 사진을 쓰면 예전 URL은 비운다
            page.save(update_fields=['cover_image', 'cover_image_url', 'updated_at'])
        return Response({'coverImageUrl': page.cover_url(request)})

    @extend_schema(responses={204: None, 403: ErrorSerializer, 404: ErrorSerializer}, tags=['pages'])
    def delete(self, request, page_id):
        page, error = self._own_page(request, page_id)
        if error:
            return error
        with transaction.atomic():
            remove_cover_file(page)
            page.cover_image_url = ''
            page.save(update_fields=['cover_image', 'cover_image_url', 'updated_at'])
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(
    tags=['pages'],
    parameters=[OpenApiParameter('status', str, enum=BakingPage.Status.values, required=False,
                                 description='진행 상태로 거르기 (없으면 전체)')],
)
class MyPageListView(generics.ListAPIView):
    """GET /api/v1/users/me/pages/?page&size&status — 내 페이지 목록 (비공개 포함, 최신순)"""

    serializer_class = PageSummarySerializer
    pagination_class = ListPagination

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):  # 스키마 생성 시엔 로그인 사용자가 없음
            return BakingPage.objects.none()
        # 본인 목록이라 비공개 버전까지 센다
        qs = _page_queryset().filter(user=self.request.user).annotate(
            version_count=Count('versions'),
            **badge_annotations(),
        ).order_by('-created_at', '-id')  # GROUP BY 쿼리엔 Meta.ordering이 적용되지 않아 직접 지정
        page_status = self.request.query_params.get('status')
        if page_status:
            if page_status not in BakingPage.Status.values:
                raise ValidationError({'status': f'{", ".join(BakingPage.Status.values)} 중 하나여야 해요.'})
            qs = qs.filter(status=page_status)
        return qs


class UserPageListView(generics.ListAPIView):
    """GET /api/v1/users/{userId}/pages/?page&size — 이 사람의 베이킹 페이지 목록 (OVENOTE-62)

    남에게는 공개 버전이 1개 이상인 페이지만, 버전 수·극복 배지도 공개 버전으로만 센다.
    본인이 보면 /users/me/pages/와 같다(비공개 포함). 최신순.
    """

    serializer_class = PageSummarySerializer
    pagination_class = ListPagination
    permission_classes = [AllowAny]

    @extend_schema(
        parameters=[
            OpenApiParameter('page', int, required=False),
            OpenApiParameter('size', int, required=False, description='기본 20, 최대 50'),
        ],
        responses={200: PageSummarySerializer(many=True), 404: ErrorSerializer},
        tags=['pages'],
    )
    def get(self, request, user_id):
        if not get_user_model().objects.filter(pk=user_id, is_active=True).exists():
            return Response(USER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return self.list(request)

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):  # 스키마 생성 시엔 URL 인자가 없음
            return BakingPage.objects.none()
        owner_id = self.kwargs['user_id']
        viewer = self.request.user
        qs = _page_queryset().filter(user_id=owner_id)
        is_owner = viewer.is_authenticated and viewer.pk == owner_id
        counted = None
        if not is_owner:
            # visible_to()는 버전 JOIN + distinct라 Count와 섞으면 수가 부풀 수 있어 Exists로 거른다
            counted = Q(versions__is_public=True)
            qs = qs.filter(Exists(Version.objects.filter(page=OuterRef('pk'), is_public=True)))
        return qs.annotate(
            version_count=Count('versions', filter=counted),
            **badge_annotations(public_only=not is_owner),
        ).order_by('-created_at', '-id')


# ---- 버전 게시글 (OVENOTE-17) ----


def _version_queryset():
    return Version.objects.select_related('page__menu', 'page__user', 'analysis').prefetch_related(
        Prefetch('photos', queryset=VersionPhoto.objects.order_by('order', 'id')),
    )


def _save_relations(version, symptom_ids, image_ids):
    """증상 태그·사진을 요청 순서대로 다시 연결한다(작성·수정 공통)."""
    VersionSymptom.objects.filter(version=version).delete()
    VersionSymptom.objects.bulk_create([VersionSymptom(version=version, tag_id=tag_id) for tag_id in symptom_ids])

    # 글에서 빠진 사진은 지운다(파일은 signals에서 커밋 뒤 삭제)
    for photo in version.photos.exclude(pk__in=image_ids):
        photo.delete()
    photos = {p.pk: p for p in VersionPhoto.objects.filter(pk__in=image_ids)}
    for order, image_id in enumerate(image_ids):
        photo = photos[image_id]
        photo.version = version
        photo.order = order
        photo.save(update_fields=['version', 'order'])


class PageVersionCreateView(APIView):
    """POST /api/v1/pages/{pageId}/versions/ — 버전 작성 (versionNo는 서버가 1부터 매김)"""

    @extend_schema(
        request=VersionWriteSerializer,
        responses={201: VersionDetailSerializer, 400: None, 403: ErrorSerializer, 404: ErrorSerializer},
        tags=['versions'],
    )
    def post(self, request, page_id):
        page = BakingPage.objects.visible_to(request.user).filter(pk=page_id).first()
        if page is None:
            return Response(PAGE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if page.user_id != request.user.id:
            return Response(NOT_VERSION_OWNER, status=status.HTTP_403_FORBIDDEN)

        serializer = VersionWriteSerializer(data=request.data, context={'page': page, 'user': request.user})
        serializer.is_valid(raise_exception=True)
        fields = serializer.to_model_fields()

        # 같은 페이지에 동시에 두 번 저장되면 번호가 겹칠 수 있어, 유니크 제약에 걸리면 번호를 다시 매긴다
        for attempt in range(3):
            try:
                with transaction.atomic():
                    last = page.versions.aggregate(last=Max('version_no'))['last'] or 0
                    version = Version.objects.create(page=page, version_no=last + 1, **fields)
                    _save_relations(version, serializer.validated_data['symptomIds'],
                                    serializer.validated_data['imageIds'])
                break
            except IntegrityError:
                if attempt == 2:
                    raise
        # 페이지 목록의 최근 수정 순서에 반영
        page.save(update_fields=['updated_at'])

        version = _version_queryset().get(pk=version.pk)
        return Response(
            VersionDetailSerializer(version, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


class VersionDetailView(APIView):
    """GET·PUT·DELETE /api/v1/versions/{versionId}/

    조회는 로그인 선택(비공개는 본인만), 수정·삭제는 본인만.
    볼 수 없는 버전은 존재 자체를 숨기려고 404로 응답한다(API 명세 0장).
    """

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsAuthenticated()]

    def _get_version(self, request, version_id):
        return _version_queryset().visible_to(request.user).filter(pk=version_id).first()

    def _get_own_version(self, request, version_id):
        version = self._get_version(request, version_id)
        if version is None:
            return None, Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if version.page.user_id != request.user.id:
            return None, Response(NOT_VERSION_OWNER, status=status.HTTP_403_FORBIDDEN)
        return version, None

    @extend_schema(responses={200: VersionDetailSerializer, 404: ErrorSerializer}, tags=['versions'])
    def get(self, request, version_id):
        version = self._get_version(request, version_id)
        if version is None:
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(VersionDetailSerializer(version, context={'request': request}).data)

    @extend_schema(
        request=VersionWriteSerializer,
        responses={200: VersionDetailSerializer, 400: None, 403: ErrorSerializer, 404: ErrorSerializer},
        tags=['versions'],
    )
    def put(self, request, version_id):
        version, error = self._get_own_version(request, version_id)
        if error:
            return error

        serializer = VersionWriteSerializer(
            data=request.data, context={'page': version.page, 'user': request.user, 'version': version},
        )
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            for field, value in serializer.to_model_fields().items():
                setattr(version, field, value)
            version.save()
            _save_relations(version, serializer.validated_data['symptomIds'], serializer.validated_data['imageIds'])

        version = _version_queryset().get(pk=version.pk)
        return Response(VersionDetailSerializer(version, context={'request': request}).data)

    @extend_schema(responses={204: None, 403: ErrorSerializer, 404: ErrorSerializer}, tags=['versions'])
    def delete(self, request, version_id):
        version, error = self._get_own_version(request, version_id)
        if error:
            return error
        version.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PageCompareView(APIView):
    """GET /api/v1/pages/{pageId}/compare/?versionIds=101,102 (OVENOTE-101, API 명세 9장)

    같은 페이지의 버전 2~4개를 나란히 비교한다. AI 호출 없음, 로그인 선택.
    비공개 버전은 본인만 고를 수 있고, 볼 수 없는 페이지·버전은 404로 숨긴다.
    """

    permission_classes = [AllowAny]

    @extend_schema(
        parameters=[OpenApiParameter('versionIds', str, required=True, description='쉼표로 이은 버전 id 2~4개')],
        responses={200: CompareSerializer, 400: None, 404: ErrorSerializer},
        tags=['pages'],
    )
    def get(self, request, page_id):
        page = BakingPage.objects.visible_to(request.user).filter(pk=page_id).first()
        if page is None:
            return Response(PAGE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        query = CompareQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        ids = query.validated_data['versionIds']

        visible = Version.objects.visible_to(request.user).filter(page=page)
        versions = list(
            visible.filter(pk__in=ids).order_by('version_no', 'id').prefetch_related(
                'symptoms', Prefetch('photos', queryset=VersionPhoto.objects.order_by('order', 'id')),
            )
        )
        if len(versions) != len(ids):  # 다른 페이지 버전이거나 남의 비공개 버전
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)

        data = {
            'versions': versions,
            'diffFields': diff_fields(versions),
            'ratings': list(visible.order_by('version_no', 'id').only('id', 'version_no', 'rating')),
        }
        return Response(CompareSerializer(data, context={'request': request}).data)


# ---- 레시피 포크 (OVENOTE-126, API 명세 12장) ----

CANNOT_FORK_OWN = {'code': 'CANNOT_FORK_OWN', 'message': '내 기록은 가져올 수 없어요. 다음 버전으로 이어서 기록해 주세요.'}


class VersionForkView(APIView):
    """POST /api/v1/versions/{versionId}/fork/ — 남의 공개 버전에서 내 새 페이지를 만든다.

    페이지(메뉴·제목·출처)만 만든다. ver.1은 증상·결과 메모가 필수라 아직 굽기 전에 서버가 만들 수 없어서,
    기본 레시피로 시작하기(OVENOTE-143)처럼 화면이 원본 버전의 재료·과정·굽기를 ver.1 작성 폼에 채운다.
    """

    @extend_schema(
        request=ForkRequestSerializer,
        responses={201: PageDetailSerializer, 400: ErrorSerializer, 404: ErrorSerializer},
        tags=['fork'],
    )
    def post(self, request, version_id):
        # 남의 비공개 버전은 visible_to에서 빠져 404 (존재 자체를 숨김)
        version = (
            Version.objects.visible_to(request.user).select_related('page__user', 'page__menu')
            .filter(pk=version_id).first()
        )
        if version is None:
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if version.page.user_id == request.user.id:
            return Response(CANNOT_FORK_OWN, status=status.HTTP_400_BAD_REQUEST)

        serializer = ForkRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        author, menu = version.page.user, version.page.menu
        page = BakingPage.objects.create(
            user=request.user,
            menu=menu,
            title=serializer.validated_data.get('title') or fork_title(author.nickname, menu.name),
            forked_from_version=version,
            forked_from_nickname=author.nickname,
        )
        return Response(PageDetailSerializer(page, context={'request': request}).data,
                        status=status.HTTP_201_CREATED)


class VersionForkListView(generics.ListAPIView):
    """GET /api/v1/versions/{versionId}/forks/?page&size — 이 버전을 가져간 페이지 (요청한 사람이 볼 수 있는 것만, 최신순)"""

    serializer_class = PageSummarySerializer
    pagination_class = ListPagination
    permission_classes = [AllowAny]

    @extend_schema(
        parameters=[
            OpenApiParameter('page', int, required=False),
            OpenApiParameter('size', int, required=False, description='기본 20, 최대 50'),
        ],
        responses={200: PageSummarySerializer(many=True), 404: ErrorSerializer},
        tags=['fork'],
    )
    def get(self, request, version_id):
        if not Version.objects.visible_to(request.user).filter(pk=version_id).exists():
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return self.list(request)

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return BakingPage.objects.none()
        # 버전 수·배지는 PageSummarySerializer가 요청한 사람 기준으로 센다(visible_to의 JOIN과 Count를 섞지 않음)
        return (
            _page_queryset().visible_to(self.request.user)
            .filter(forked_from_version_id=self.kwargs['version_id'])
            .order_by('-created_at', '-id')
        )


class VersionVisibilityView(APIView):
    """PATCH /api/v1/versions/{versionId}/visibility/ — 공개·비공개 전환 (AI 재분석과 무관)"""

    @extend_schema(
        request=VersionVisibilitySerializer,
        responses={200: VersionVisibilitySerializer, 403: ErrorSerializer, 404: ErrorSerializer},
        tags=['versions'],
    )
    def patch(self, request, version_id):
        version = Version.objects.visible_to(request.user).select_related('page').filter(pk=version_id).first()
        if version is None:
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if version.page.user_id != request.user.id:
            return Response(NOT_VERSION_OWNER, status=status.HTTP_403_FORBIDDEN)

        serializer = VersionVisibilitySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        version.is_public = serializer.validated_data['isPublic']
        # updated_at은 '내용 수정'이 아니므로 건드리지 않는다(update_fields에 없으면 DB에 안 쓴다)
        # update() 대신 save()를 써야 저장 신호가 나가서 '나도 같은 실패' 색인도 따라간다(ai/signals.py)
        version.save(update_fields=['is_public'])
        return Response({'isPublic': version.is_public})


class ImageUploadView(APIView):
    """POST /api/v1/images/ — 버전 사진 먼저 올리기 (multipart `images[]`, 최대 5장)

    여기서 받은 imageId를 버전 작성·수정의 imageIds로 보내면 글에 연결된다.
    """

    parser_classes = [MultiPartParser, FormParser]
    throttle_classes = [UploadThrottle]

    @extend_schema(
        request={'multipart/form-data': ImageUploadSerializer},
        responses={201: VersionImageSerializer(many=True), 400: None},
        tags=['versions'],
    )
    def post(self, request):
        # 명세는 `images[]`, 일반 폼은 `images`로 보내므로 둘 다 받는다
        files = request.FILES.getlist('images[]') + request.FILES.getlist('images')
        serializer = ImageUploadSerializer(data={'images': files})
        serializer.is_valid(raise_exception=True)
        photos = [
            VersionPhoto.objects.create(uploader=request.user, image=file)
            for file in serializer.validated_data['images']
        ]
        return Response(
            VersionImageSerializer(photos, many=True, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


class WeatherThrottle(UserRateThrottle):
    scope = 'weather'


class WeatherCurrentView(APIView):
    """GET /api/v1/weather/current/?lat=&lon= — 현재 기온·습도 (기상청 초단기실황)

    버전 작성 화면이 환경 값을 미리 채울 때 부른다. DB에는 저장하지 않는다.
    lat·lon을 빼면 기본 지역(서울) 날씨를 준다.
    """

    throttle_classes = [WeatherThrottle]

    @extend_schema(
        parameters=[
            OpenApiParameter('lat', float, required=False, description='위도. lon과 함께 보내거나 둘 다 생략(서울)'),
            OpenApiParameter('lon', float, required=False, description='경도'),
        ],
        responses={200: WeatherSerializer, 400: ErrorSerializer, 502: ErrorSerializer},
        tags=['weather'],
    )
    def get(self, request):
        query = WeatherQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        lat = query.validated_data.get('lat', DEFAULT_LOCATION[0])
        lon = query.validated_data.get('lon', DEFAULT_LOCATION[1])
        if to_grid(lat, lon) is None:
            return Response(LOCATION_OUT_OF_RANGE, status=status.HTTP_400_BAD_REQUEST)
        try:
            data = current_weather(lat, lon)
        except WeatherUnavailable:
            return Response(WEATHER_UNAVAILABLE, status=status.HTTP_502_BAD_GATEWAY)
        return Response(data)
