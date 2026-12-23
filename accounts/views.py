from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.models import update_last_login
from django.db import IntegrityError, transaction
from django.db.models import Exists, F, OuterRef, Value
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import ExpiredTokenError, InvalidToken, TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.settings import api_settings as jwt_settings
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.tokens import RefreshToken

from config.pagination import ListPagination

from .serializers import (
    AvailabilitySerializer,
    CheckEmailQuerySerializer,
    CheckNicknameQuerySerializer,
    ErrorSerializer,
    FollowListSerializer,
    BakingProfileSerializer,
    FollowStateSerializer,
    FollowUserSerializer,
    LoginResponseSerializer,
    LoginSerializer,
    LogoutRequestSerializer,
    MeSerializer,
    OvenProfileSerializer,
    MeUpdateSerializer,
    ProfileImageResponseSerializer,
    ProfileImageSerializer,
    SignupResponseSerializer,
    SignupSerializer,
    TokenRefreshRequestSerializer,
    TokenRefreshResponseSerializer,
    UserProfileSerializer,
    UserSummarySerializer,
    WithdrawSerializer,
    normalize_email,
)
from .models import BakingProfile, Follow, OvenProfile
from .throttles import (
    CheckDuplicateThrottle,
    LoginThrottle,
    SignupThrottle,
    TokenRefreshThrottle,
    UploadThrottle,
    WithdrawThrottle,
)
from .withdrawal import withdraw

User = get_user_model()


class PublicAPIView(APIView):
    """로그인 없이 쓰는 API. 만료된 토큰이 헤더에 남아 있어도 401로 막히지 않게 인증을 건너뛴다."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get_authenticate_header(self, request):
        # 인증 클래스가 없으면 DRF가 WWW-Authenticate 헤더를 못 만들어 401을 403으로 바꿔 버린다.
        # simplejwt 기본 뷰와 같이 헤더를 직접 지정해 401을 유지 (OVENOTE-12 트러블슈팅)
        return 'Bearer realm="api"'


class TokenRefreshView(PublicAPIView):
    """POST /api/v1/accounts/token/refresh/ — refresh 토큰으로 access 토큰 재발급.

    simplejwt 기본 뷰는 `refresh`/`access` 키를 쓰지만, API 명세는
    `refreshToken`/`accessToken`(camelCase)이라 키만 바꿔 감싼다.
    """

    throttle_classes = [TokenRefreshThrottle]

    @extend_schema(
        request=TokenRefreshRequestSerializer,
        responses=TokenRefreshResponseSerializer,
        tags=['accounts'],
    )
    def post(self, request):
        req = TokenRefreshRequestSerializer(data=request.data)
        req.is_valid(raise_exception=True)

        jwt = TokenRefreshSerializer(data={'refresh': req.validated_data['refreshToken']})
        try:
            jwt.is_valid(raise_exception=True)
        except TokenError as e:
            # 시리얼라이저는 TokenError를 그대로 던지므로 simplejwt 기본 뷰처럼 401로 바꿔 준다
            # (만료·위조·블랙리스트 토큰)
            raise InvalidToken(e.args[0]) from e
        return Response({'accessToken': jwt.validated_data['access']})


class SignupView(PublicAPIView):
    """POST /api/v1/accounts/signup/ — 회원가입 (토큰은 주지 않음, 로그인은 별도)"""

    throttle_classes = [SignupThrottle]

    @extend_schema(request=SignupSerializer, responses={201: SignupResponseSerializer}, tags=['accounts'])
    def post(self, request):
        serializer = SignupSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                user = serializer.save()
        except IntegrityError:
            # 중복 검사와 저장 사이에 같은 이메일/닉네임으로 동시에 가입한 경우 (DB unique 제약이 최종 방어선)
            raise serializers.ValidationError({'email': ['이미 가입된 이메일이거나 사용 중인 닉네임이에요.']})
        return Response(SignupResponseSerializer(user).data, status=status.HTTP_201_CREATED)


class LoginView(PublicAPIView):
    """POST /api/v1/accounts/login/ — 이메일·비밀번호로 로그인, JWT 발급"""

    throttle_classes = [LoginThrottle]

    @extend_schema(
        request=LoginSerializer,
        responses={200: LoginResponseSerializer, 401: ErrorSerializer},
        tags=['accounts'],
    )
    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # authenticate()는 없는 이메일이어도 비밀번호 해싱을 한 번 돌려 응답 시간 차이를 줄이고,
        # 비활성(is_active=False) 회원도 None을 준다
        user = authenticate(request, **serializer.validated_data)
        if user is None:
            # 이메일이 없는지 비밀번호가 틀렸는지 구분하지 않는다 (가입 여부 노출 방지)
            return Response(
                {'code': 'INVALID_CREDENTIALS', 'message': '이메일 또는 비밀번호가 올바르지 않아요.'},
                status=status.HTTP_401_UNAUTHORIZED,
                headers={'WWW-Authenticate': self.get_authenticate_header(request)},
            )

        refresh = RefreshToken.for_user(user)
        # 직접 토큰을 만들면 simplejwt의 UPDATE_LAST_LOGIN이 적용되지 않으므로 여기서 갱신
        update_last_login(None, user)
        return Response(
            {
                'accessToken': str(refresh.access_token),
                'refreshToken': str(refresh),
                'user': UserSummarySerializer(user, context={'request': request}).data,
            }
        )


def _is_blacklisted(raw_token):
    """이미 로그아웃된 토큰인지. 서명 검증 없이 jti만 읽는다 (상태를 바꾸지 않는 판단에만 사용)"""
    try:
        jti = RefreshToken(raw_token, verify=False)[jwt_settings.JTI_CLAIM]
    except (TokenError, KeyError):
        return False
    return BlacklistedToken.objects.filter(token__jti=jti).exists()


class LogoutView(APIView):
    """POST /api/v1/accounts/logout/ — refresh 토큰 폐기(blacklist). 로그인 필요.

    access 토큰은 서버에 저장하지 않는 JWT라 만료(30분)까지는 유효하다. 프론트는 로그아웃 시 바로 지운다.
    """

    @extend_schema(
        request=LogoutRequestSerializer,
        responses={204: None, 400: ErrorSerializer, 403: ErrorSerializer},
        tags=['accounts'],
    )
    def post(self, request):
        serializer = LogoutRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        raw = serializer.validated_data['refreshToken']

        try:
            token = RefreshToken(raw)
        except ExpiredTokenError:
            # 이미 쓸 수 없는 토큰 → 로그아웃된 것과 같다 (여러 번 눌러도 안전하게)
            return Response(status=status.HTTP_204_NO_CONTENT)
        except TokenError:
            if _is_blacklisted(raw):
                return Response(status=status.HTTP_204_NO_CONTENT)
            # 401로 주면 프론트 인터셉터가 "access 만료"로 오인해 재발급을 시도하므로 400
            return Response(
                {'code': 'INVALID_TOKEN', 'message': '유효하지 않은 토큰이에요.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # 남의 refresh 토큰은 폐기할 수 없다
        owner_id = str(token.get(jwt_settings.USER_ID_CLAIM))
        if owner_id != str(getattr(request.user, jwt_settings.USER_ID_FIELD)):
            return Response(
                {'code': 'TOKEN_OWNER_MISMATCH', 'message': '본인의 토큰만 로그아웃할 수 있어요.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        token.blacklist()
        return Response(status=status.HTTP_204_NO_CONTENT)


class CheckEmailView(PublicAPIView):
    """GET /api/v1/accounts/check-email/?email= — 이메일 사용 가능 여부"""

    throttle_classes = [CheckDuplicateThrottle]

    @extend_schema(
        parameters=[OpenApiParameter('email', str, required=True)],
        responses=AvailabilitySerializer,
        tags=['accounts'],
    )
    def get(self, request):
        query = CheckEmailQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        email = normalize_email(query.validated_data['email'])
        return Response({'available': not User.objects.filter(email__iexact=email).exists()})


class CheckNicknameView(PublicAPIView):
    """GET /api/v1/accounts/check-nickname/?nickname= — 닉네임 사용 가능 여부"""

    throttle_classes = [CheckDuplicateThrottle]

    @extend_schema(
        parameters=[OpenApiParameter('nickname', str, required=True)],
        responses=AvailabilitySerializer,
        tags=['accounts'],
    )
    def get(self, request):
        query = CheckNicknameQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        nickname = query.validated_data['nickname'].strip()
        return Response({'available': not User.objects.filter(nickname__iexact=nickname).exists()})


# ---- 내 정보 / 프로필 (OVENOTE-48) ----


WRONG_PASSWORD = {'code': 'WRONG_PASSWORD', 'message': '비밀번호가 맞지 않아요.'}


class MeView(APIView):
    """GET·PATCH·DELETE /api/v1/users/me/ — 내 정보 조회·수정, 회원 탈퇴"""

    def get_throttles(self):
        if self.request.method == 'DELETE':
            return [WithdrawThrottle()]
        return super().get_throttles()

    @extend_schema(responses=MeSerializer, tags=['users'])
    def get(self, request):
        return Response(MeSerializer(request.user, context={'request': request}).data)

    @extend_schema(request=MeUpdateSerializer, responses=MeSerializer, tags=['users'])
    def patch(self, request):
        serializer = MeUpdateSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                user = serializer.save()
        except IntegrityError:
            # 중복 검사와 저장 사이에 같은 닉네임을 먼저 가져간 경우
            raise serializers.ValidationError({'nickname': ['이미 사용 중인 닉네임이에요.']})
        return Response(MeSerializer(user, context={'request': request}).data)

    @extend_schema(
        request=WithdrawSerializer,
        responses={204: None, 400: ErrorSerializer},
        tags=['users'],
        description='회원 탈퇴(비활성). 요청 본문 `{"password": "..."}` 필수, 틀리면 400 `WRONG_PASSWORD` '
        '(DELETE 본문은 OpenAPI 도구가 표시하지 않아 여기 적는다). 내 기록·좋아요·저장·팔로우·대화·오븐 메모를 지우고 '
        '이메일·닉네임을 비워 같은 값으로 다시 가입할 수 있게 한다. 남의 글에 단 댓글은 "탈퇴한 회원"으로 남는다.',
    )
    def delete(self, request):
        serializer = WithdrawSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # 비밀번호가 틀려도 401이 아니라 400: 401이면 프론트가 토큰 만료로 알고 재발급·로그아웃을 시도한다
        if not request.user.check_password(serializer.validated_data['password']):
            return Response(WRONG_PASSWORD, status=status.HTTP_400_BAD_REQUEST)
        withdraw(request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProfileImageView(APIView):
    """POST /api/v1/users/me/profile-image/ — 프로필 사진 업로드(교체)"""

    parser_classes = [MultiPartParser, FormParser]
    throttle_classes = [UploadThrottle]

    @extend_schema(
        request={'multipart/form-data': ProfileImageSerializer},
        responses=ProfileImageResponseSerializer,
        tags=['users'],
    )
    def post(self, request):
        serializer = ProfileImageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = request.user
        old = user.profile_image.name if user.profile_image else ''
        user.profile_image = serializer.validated_data['image']
        user.save(update_fields=['profile_image'])
        # 예전 사진 파일은 지운다(교체할 때마다 media에 쌓이지 않게). DB 저장이 끝난 뒤에만
        if old and old != user.profile_image.name:
            transaction.on_commit(lambda: user.profile_image.storage.delete(old))

        url = request.build_absolute_uri(user.profile_image.url)
        return Response({'profileImageUrl': url})


# ---- 오븐 성향 메모 (OVENOTE-64) ----


class MyOvenView(APIView):
    """GET·PUT /api/v1/users/me/oven/ — 내 오븐 성향 조회·저장(없으면 생성)"""

    @extend_schema(responses=OvenProfileSerializer, tags=['users'])
    def get(self, request):
        # 아직 저장 전이면 404 대신 기본값(updatedAt=null)을 준다. 화면은 항상 같은 형태로 그리면 된다
        oven = OvenProfile.objects.filter(user=request.user).first() or OvenProfile(user=request.user)
        return Response(OvenProfileSerializer(oven).data)

    @extend_schema(request=OvenProfileSerializer, responses=OvenProfileSerializer, tags=['users'])
    def put(self, request):
        serializer = OvenProfileSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        oven, _ = OvenProfile.objects.update_or_create(user=request.user, defaults=serializer.validated_data)
        return Response(OvenProfileSerializer(oven).data)


# ---- 베이킹 취향 설문 (OVENOTE-190) ----


class MyBakingProfileView(APIView):
    """GET·PUT /api/v1/users/me/baking-profile/ — 온보딩 베이킹 취향(경험·관심 베이킹) 조회·저장"""

    @extend_schema(responses=BakingProfileSerializer, tags=['users'])
    def get(self, request):
        # 오븐과 같이: 아직 설문을 보지 않았으면 404 대신 빈 값 + updatedAt=null
        profile = BakingProfile.objects.filter(user=request.user).first() or BakingProfile(user=request.user)
        return Response(BakingProfileSerializer(profile).data)

    @extend_schema(request=BakingProfileSerializer, responses=BakingProfileSerializer, tags=['users'])
    def put(self, request):
        serializer = BakingProfileSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        profile, _ = BakingProfile.objects.update_or_create(user=request.user, defaults=serializer.validated_data)
        return Response(BakingProfileSerializer(profile).data)


# ---- 팔로우 (OVENOTE-49, API 명세 2장) ----

USER_NOT_FOUND = {'code': 'USER_NOT_FOUND', 'message': '회원을 찾을 수 없어요.'}
CANNOT_FOLLOW_SELF = {'code': 'CANNOT_FOLLOW_SELF', 'message': '나 자신은 팔로우할 수 없어요.'}


def _active_user(user_id):
    return User.objects.filter(pk=user_id, is_active=True).first()


def follow_state(target, viewer):
    return {
        'isFollowing': bool(
            viewer.is_authenticated and Follow.objects.filter(follower=viewer, following=target).exists()
        ),
        'followerCount': Follow.objects.filter(following=target, follower__is_active=True).count(),
        'followingCount': Follow.objects.filter(follower=target, following__is_active=True).count(),
    }


class UserFollowView(APIView):
    """GET·POST·DELETE /api/v1/users/{userId}/follow/ — 팔로우 상태·팔로우·언팔로우

    두 번 눌러도 에러 없이 지금 상태를 돌려준다(하트·북마크와 같은 규칙). 새로 팔로우했을 때만 201.
    """

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return super().get_permissions()

    @extend_schema(responses={200: FollowStateSerializer, 404: ErrorSerializer}, tags=['follow'])
    def get(self, request, user_id):
        target = _active_user(user_id)
        if target is None:
            return Response(USER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(follow_state(target, request.user))

    @extend_schema(
        request=None,
        responses={200: FollowStateSerializer, 201: FollowStateSerializer, 400: ErrorSerializer, 404: ErrorSerializer},
        tags=['follow'],
    )
    def post(self, request, user_id):
        target = _active_user(user_id)
        if target is None:
            return Response(USER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if target.pk == request.user.pk:
            return Response(CANNOT_FOLLOW_SELF, status=status.HTTP_400_BAD_REQUEST)
        created = False
        try:
            with transaction.atomic():
                _, created = Follow.objects.get_or_create(follower=request.user, following=target)
        except IntegrityError:  # 동시에 두 번 눌린 경우: 이미 팔로우
            pass
        code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(follow_state(target, request.user), status=code)

    @extend_schema(request=None, responses={200: FollowStateSerializer, 404: ErrorSerializer}, tags=['follow'])
    def delete(self, request, user_id):
        target = _active_user(user_id)
        if target is None:
            return Response(USER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        Follow.objects.filter(follower=request.user, following=target).delete()
        return Response(follow_state(target, request.user))


# ---- 남의 프로필 (OVENOTE-62, API 명세 1장) ----


class UserProfileView(APIView):
    """GET /api/v1/users/{userId}/ — 프로필 조회. 로그인하지 않아도 볼 수 있고, 로그인하면 isFollowing이 붙는다.

    pageCount는 GET /users/{userId}/pages/ 목록의 total과 같은 기준(남에게는 공개 버전이 있는 페이지만).
    """

    permission_classes = [AllowAny]

    @extend_schema(responses={200: UserProfileSerializer, 404: ErrorSerializer}, tags=['users'])
    def get(self, request, user_id):
        target = _active_user(user_id)
        if target is None:
            return Response(USER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        state = follow_state(target, request.user)
        target.isFollowing = state['isFollowing']
        target.followerCount = state['followerCount']
        target.followingCount = state['followingCount']
        target.pageCount = target.pages.visible_to(request.user).count()
        return Response(UserProfileSerializer(target, context={'request': request}).data)


class _FollowListView(APIView):
    """팔로워·팔로잉 목록 공통. 최근에 팔로우한 순, 탈퇴(비활성) 회원은 뺀다."""

    permission_classes = [AllowAny]
    def people(self, target):
        raise NotImplementedError

    def get(self, request, user_id):
        target = _active_user(user_id)
        if target is None:
            return Response(USER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        viewer = request.user
        if viewer.is_authenticated:
            is_following = Exists(Follow.objects.filter(follower=viewer, following=OuterRef('pk')))
        else:
            is_following = Value(False)
        users = self.people(target).filter(is_active=True).annotate(is_following=is_following)
        paginator = ListPagination()
        page = paginator.paginate_queryset(users, request, view=self)
        data = FollowUserSerializer(page, many=True, context={'request': request}).data
        return paginator.get_paginated_response(data)


_FOLLOW_LIST_PARAMS = [
    OpenApiParameter('page', int, required=False),
    OpenApiParameter('size', int, required=False, description='기본 20, 최대 50'),
]


class UserFollowerListView(_FollowListView):
    """GET /api/v1/users/{userId}/followers/ — 이 사람을 팔로우하는 사람들"""

    def people(self, target):
        return (
            User.objects.filter(following_links__following=target)
            .annotate(followed_at=F('following_links__created_at'))
            .order_by('-followed_at', '-id')
        )

    @extend_schema(parameters=_FOLLOW_LIST_PARAMS, responses={200: FollowListSerializer, 404: ErrorSerializer},
                   tags=['follow'])
    def get(self, request, user_id):
        return super().get(request, user_id)


class UserFollowingListView(_FollowListView):
    """GET /api/v1/users/{userId}/followings/ — 이 사람이 팔로우하는 사람들"""

    def people(self, target):
        return (
            User.objects.filter(follower_links__follower=target)
            .annotate(followed_at=F('follower_links__created_at'))
            .order_by('-followed_at', '-id')
        )

    @extend_schema(parameters=_FOLLOW_LIST_PARAMS, responses={200: FollowListSerializer, 404: ErrorSerializer},
                   tags=['follow'])
    def get(self, request, user_id):
        return super().get(request, user_id)
