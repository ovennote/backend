from drf_spectacular.utils import extend_schema
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer

from .serializers import TokenRefreshRequestSerializer, TokenRefreshResponseSerializer


class TokenRefreshView(APIView):
    """POST /api/v1/accounts/token/refresh/ — refresh 토큰으로 access 토큰 재발급.

    simplejwt 기본 뷰는 `refresh`/`access` 키를 쓰지만, API 명세는
    `refreshToken`/`accessToken`(camelCase)이라 키만 바꿔 감싼다.
    """

    permission_classes = [AllowAny]
    # 만료된 access 토큰이 헤더에 남아 있어도 재발급은 되어야 하므로 인증을 거치지 않음
    authentication_classes = []

    def get_authenticate_header(self, request):
        # 인증 클래스가 없으면 DRF가 WWW-Authenticate 헤더를 못 만들어 401을 403으로 바꿔 버린다.
        # simplejwt 기본 뷰와 같이 헤더를 직접 지정해 401을 유지
        return 'Bearer realm="api"'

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
