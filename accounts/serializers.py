from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from config.uploads import clean_image

from .models import BakingProfile
from .withdrawal import WITHDRAWN_NICKNAME

User = get_user_model()


class TokenRefreshRequestSerializer(serializers.Serializer):
    refreshToken = serializers.CharField()


class TokenRefreshResponseSerializer(serializers.Serializer):
    accessToken = serializers.CharField()


class LogoutRequestSerializer(serializers.Serializer):
    refreshToken = serializers.CharField()


class WithdrawSerializer(serializers.Serializer):
    """DELETE /users/me/ 요청 — 본인 확인용 비밀번호 (OVENOTE-175)"""

    password = serializers.CharField(trim_whitespace=False)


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

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # 탈퇴한 회원이 남긴 댓글 등: 닉네임 대신 '탈퇴한 회원' (OVENOTE-175)
        if not getattr(instance, 'is_active', True):
            data['nickname'] = WITHDRAWN_NICKNAME
            data['profileImageUrl'] = None
        return data


class LoginResponseSerializer(serializers.Serializer):
    accessToken = serializers.CharField()
    refreshToken = serializers.CharField()
    user = UserSummarySerializer()


class ErrorSerializer(serializers.Serializer):
    """API 명세 0장 공통 에러 형식"""

    code = serializers.CharField()
    message = serializers.CharField()


# ---- 내 정보 / 프로필 (OVENOTE-48) ----


class MeSerializer(serializers.Serializer):
    """GET·PATCH /users/me/ 응답"""

    userId = serializers.IntegerField(source='id')
    email = serializers.EmailField()
    nickname = serializers.CharField()
    profileImageUrl = serializers.ImageField(source='profile_image', use_url=True, allow_null=True)
    bio = serializers.CharField()
    followerCount = serializers.SerializerMethodField()
    followingCount = serializers.SerializerMethodField()

    # 탈퇴(비활성) 회원은 세지 않는다 (팔로우 목록·상태 API와 같은 기준)
    def get_followerCount(self, user) -> int:
        return user.follower_links.filter(follower__is_active=True).count()

    def get_followingCount(self, user) -> int:
        return user.following_links.filter(following__is_active=True).count()


class MeUpdateSerializer(serializers.Serializer):
    """PATCH /users/me/ — 보낸 항목만 바꾼다. 이메일은 바꿀 수 없다."""

    nickname = serializers.CharField(max_length=20, required=False)
    bio = serializers.CharField(max_length=200, required=False, allow_blank=True)

    def validate_nickname(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('닉네임을 입력해 주세요.')
        taken = User.objects.filter(nickname__iexact=value).exclude(pk=self.instance.pk).exists()
        if taken:
            raise serializers.ValidationError('이미 사용 중인 닉네임이에요.')
        return value

    def validate_bio(self, value):
        return value.strip()

    def update(self, user, validated_data):
        for field, value in validated_data.items():
            setattr(user, field, value)
        user.save(update_fields=list(validated_data) or None)
        return user


PROFILE_IMAGE_MAX_BYTES = 5 * 1024 * 1024
PROFILE_IMAGE_FORMATS = {'JPEG': 'jpg', 'PNG': 'png', 'WEBP': 'webp'}


class ProfileImageSerializer(serializers.Serializer):
    """POST /users/me/profile-image/ (multipart `image`)"""

    image = serializers.ImageField()

    def validate_image(self, file):
        if file.size > PROFILE_IMAGE_MAX_BYTES:
            raise serializers.ValidationError('사진은 5MB 이하로 올려 주세요.')
        # 확장자·Content-Type은 바꿔서 보낼 수 있으므로 Pillow가 실제로 읽은 형식으로 판단
        fmt = getattr(getattr(file, 'image', None), 'format', None)
        if fmt not in PROFILE_IMAGE_FORMATS:
            raise serializers.ValidationError('JPG, PNG, WEBP 사진만 올릴 수 있어요.')
        # 위치(GPS) 등 EXIF를 지우고 임의 이름으로 다시 저장 (OVENOTE-38, config/uploads.py)
        return clean_image(file, fmt, PROFILE_IMAGE_FORMATS[fmt])


class ProfileImageResponseSerializer(serializers.Serializer):
    profileImageUrl = serializers.CharField()


# ---- 오븐 성향 메모 (OVENOTE-64) ----

OVEN_TEMP_OFFSET_LIMIT = 50  # 가정용 오븐 오차로 현실적인 범위(±50℃). 오타(예: 100) 방지


class OvenProfileSerializer(serializers.Serializer):
    """GET·PUT /users/me/oven/. PUT은 전체 교체라 보내지 않은 항목은 기본값('' / 0)이 된다."""

    ovenType = serializers.CharField(source='oven_type', max_length=30, required=False, allow_blank=True, default='')
    tempOffset = serializers.IntegerField(
        source='temp_offset',
        required=False,
        default=0,
        min_value=-OVEN_TEMP_OFFSET_LIMIT,
        max_value=OVEN_TEMP_OFFSET_LIMIT,
    )
    memo = serializers.CharField(max_length=500, required=False, allow_blank=True, default='')
    updatedAt = serializers.DateTimeField(source='updated_at', read_only=True, allow_null=True)

    def validate_ovenType(self, value):
        return value.strip()

    def validate_memo(self, value):
        return value.strip()


# ---- 베이킹 취향 설문 (OVENOTE-190) ----

BAKING_INTERESTS_MAX = 20  # 중분류는 10개 남짓. 이상한 요청만 막는다


class BakingProfileSerializer(serializers.Serializer):
    """GET·PUT /users/me/baking-profile/. PUT은 전체 교체라 보내지 않은 항목은 비워진다('' / []).
    빈 값으로 PUT하면 '건너뜀'으로 저장돼 updatedAt이 생긴다(다시 묻지 않음)."""

    experience = serializers.ChoiceField(
        choices=BakingProfile.Experience.choices, required=False, allow_blank=True, default='',
        help_text='first 처음이에요 / some 몇 번 해 봤어요 / regular 꾸준히 굽고 있어요 / confident 자신 있어요. 빈 값 = 답하지 않음',
    )
    experienceLabel = serializers.SerializerMethodField(help_text='경험의 화면 문구. 답하지 않았으면 빈 값')
    interests = serializers.ListField(
        child=serializers.CharField(max_length=30), required=False, default=list, max_length=BAKING_INTERESTS_MAX,
        help_text='관심 있는 베이킹: GET /menus/의 group(중분류) 이름 목록',
    )
    updatedAt = serializers.DateTimeField(
        source='updated_at', read_only=True, allow_null=True, help_text='null이면 아직 설문을 보지 않음',
    )

    def get_experienceLabel(self, obj) -> str:
        return obj.get_experience_display() if obj.experience else ''

    def validate_interests(self, value):
        from bakings.models import Menu

        names = list(dict.fromkeys(v.strip() for v in value if v.strip()))  # 공백 제거 + 중복 제거(순서 유지)
        known = set(Menu.objects.exclude(group='').values_list('group', flat=True))
        unknown = [n for n in names if n not in known]
        if unknown:
            raise serializers.ValidationError(f"없는 분류예요: {', '.join(unknown)}")
        return names


# ---- 팔로우 (OVENOTE-49, API 명세 2장) ----


class FollowStateSerializer(serializers.Serializer):
    isFollowing = serializers.BooleanField(help_text='로그인한 내가 이 사람을 팔로우하는지 (비로그인이면 false)')
    followerCount = serializers.IntegerField()
    followingCount = serializers.IntegerField()


class UserProfileSerializer(UserSummarySerializer):
    """GET /users/{userId}/ — 남에게 보이는 프로필 (이메일은 빼고, 수는 뷰에서 계산해 넣는다)"""

    bio = serializers.CharField()
    followerCount = serializers.IntegerField()
    followingCount = serializers.IntegerField()
    pageCount = serializers.IntegerField(help_text='요청한 사람이 볼 수 있는 베이킹 페이지 수 (본인은 비공개 포함)')
    isFollowing = serializers.BooleanField(help_text='로그인한 내가 이 사람을 팔로우하는지 (비로그인이면 false)')


class FollowUserSerializer(UserSummarySerializer):
    isFollowing = serializers.BooleanField(source='is_following', help_text='로그인한 내가 이 사람을 팔로우하는지')


class FollowListSerializer(serializers.Serializer):
    items = FollowUserSerializer(many=True)
    page = serializers.IntegerField()
    size = serializers.IntegerField()
    total = serializers.IntegerField()
