from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer

from .serializers import (
    AvailabilitySerializer,
    CheckEmailQuerySerializer,
    CheckNicknameQuerySerializer,
    SignupResponseSerializer,
    SignupSerializer,
    TokenRefreshRequestSerializer,
    TokenRefreshResponseSerializer,
    normalize_email,
)
from .throttles import CheckDuplicateThrottle, SignupThrottle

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
