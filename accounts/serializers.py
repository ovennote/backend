from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

User = get_user_model()


class TokenRefreshRequestSerializer(serializers.Serializer):
    refreshToken = serializers.CharField()


class TokenRefreshResponseSerializer(serializers.Serializer):
    accessToken = serializers.CharField()


class LogoutRequestSerializer(serializers.Serializer):
    refreshToken = serializers.CharField()


# ---- 회원가입 (OVENOTE-45) ----


def normalize_email(value):
    # 대소문자만 다른 이메일로 중복 가입되지 않도록 전체를 소문자로 통일 (로그인·UserManager도 같은 규칙)
    return User.objects.normalize_email(value)


class SignupSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    nickname = serializers.CharField(max_length=20)

    def validate_email(self, value):
        value = normalize_email(value)
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError('이미 가입된 이메일이에요.')
        return value

    def validate_nickname(self, value):
        value = value.strip()
        if User.objects.filter(nickname__iexact=value).exists():
            raise serializers.ValidationError('이미 사용 중인 닉네임이에요.')
        return value

    def validate(self, attrs):
        # Django 기본 검증기(길이·흔한 비밀번호·숫자만·이메일/닉네임과 유사) 적용
        candidate = User(email=attrs.get('email', ''), nickname=attrs.get('nickname', ''))
        try:
            validate_password(attrs['password'], user=candidate)
        except DjangoValidationError as e:
            raise serializers.ValidationError({'password': list(e.messages)})
        return attrs

    def create(self, validated_data):
        return User.objects.create_user(**validated_data)


class SignupResponseSerializer(serializers.Serializer):
    userId = serializers.IntegerField(source='id')
    email = serializers.EmailField()
    nickname = serializers.CharField()


class CheckEmailQuerySerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)


class CheckNicknameQuerySerializer(serializers.Serializer):
    nickname = serializers.CharField(max_length=20)


class AvailabilitySerializer(serializers.Serializer):
    available = serializers.BooleanField()


# ---- 로그인 (OVENOTE-46) ----


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_email(self, value):
        return normalize_email(value)


class UserSummarySerializer(serializers.Serializer):
    """화면 상단·작성자 표시에 쓰는 최소 회원 정보. request가 context에 있으면 사진은 절대 URL."""

    userId = serializers.IntegerField(source='id')
    nickname = serializers.CharField()
    profileImageUrl = serializers.ImageField(source='profile_image', use_url=True, allow_null=True)


class LoginResponseSerializer(serializers.Serializer):
    accessToken = serializers.CharField()
    refreshToken = serializers.CharField()
    user = UserSummarySerializer()


class ErrorSerializer(serializers.Serializer):
    """API 명세 0장 공통 에러 형식"""

    code = serializers.CharField()
    message = serializers.CharField()
