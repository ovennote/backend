from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.serializers import ErrorSerializer
from accounts.views import PublicAPIView
from config.pagination import ListPagination

from .models import BakingPage, Menu
from .serializers import MenuSerializer, PageDetailSerializer, PageSummarySerializer, PageWriteSerializer

PAGE_NOT_FOUND = {'code': 'PAGE_NOT_FOUND', 'message': '페이지를 찾을 수 없어요.'}
NOT_PAGE_OWNER = {'code': 'NOT_PAGE_OWNER', 'message': '본인 페이지만 수정·삭제할 수 있어요.'}


def _page_queryset():
    return BakingPage.objects.select_related('menu', 'user')


class MenuListView(PublicAPIView):
    """GET /api/v1/menus/ — 메뉴 목록 (페이지 만들 때 고름)"""

    @extend_schema(responses=MenuSerializer(many=True), tags=['menus'])
    def get(self, request):
        return Response(MenuSerializer(Menu.objects.all(), many=True).data)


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
        qs = _page_queryset().filter(user=self.request.user)
        page_status = self.request.query_params.get('status')
        if page_status:
            if page_status not in BakingPage.Status.values:
                raise ValidationError({'status': f'{", ".join(BakingPage.Status.values)} 중 하나여야 해요.'})
            qs = qs.filter(status=page_status)
        return qs
