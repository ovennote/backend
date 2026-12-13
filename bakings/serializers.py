from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from accounts.serializers import UserSummarySerializer

from .models import BakingPage, Menu


class MenuSerializer(serializers.ModelSerializer):
    """GET /menus/ 항목"""

    menuId = serializers.IntegerField(source='id')
    imageUrl = serializers.CharField(source='image_url')

    class Meta:
        model = Menu
        fields = ['menuId', 'name', 'category', 'imageUrl']


class MenuBriefSerializer(serializers.Serializer):
    menuId = serializers.IntegerField(source='id')
    name = serializers.CharField()


class PageWriteSerializer(serializers.ModelSerializer):
    """POST /pages/ (menuId·title 필수), PATCH /pages/{id}/ (menuId는 못 바꿈)"""

    menuId = serializers.PrimaryKeyRelatedField(source='menu', queryset=Menu.objects.all())
    coverImageUrl = serializers.URLField(source='cover_image_url', required=False, allow_blank=True, max_length=200)

    class Meta:
        model = BakingPage
        fields = ['menuId', 'title', 'coverImageUrl', 'goal', 'status']
        extra_kwargs = {
            'goal': {'required': False},
            'status': {'required': False},
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance is not None:
            # 버전의 증상 태그가 메뉴에 묶여 있어 만든 뒤에는 메뉴를 바꾸지 않는다
            self.fields.pop('menuId')

    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('제목을 입력해 주세요.')
        return value

    def validate_goal(self, value):
        return value.strip()


class PageSummarySerializer(serializers.ModelSerializer):
    """GET /users/me/pages/ 항목"""

    pageId = serializers.IntegerField(source='id')
    menu = MenuBriefSerializer()
    coverImageUrl = serializers.CharField(source='cover_image_url')
    versionCount = serializers.SerializerMethodField()
    overcomeBadge = serializers.SerializerMethodField()
    createdAt = serializers.DateTimeField(source='created_at')
    updatedAt = serializers.DateTimeField(source='updated_at')

    class Meta:
        model = BakingPage
        fields = ['pageId', 'title', 'menu', 'coverImageUrl', 'goal', 'status',
                  'versionCount', 'overcomeBadge', 'createdAt', 'updatedAt']

    # 버전 모델(OVENOTE-17) 전까지 고정값
    def get_versionCount(self, obj) -> int:
        return 0

    def get_overcomeBadge(self, obj) -> bool:
        return False


class PageDetailSerializer(PageSummarySerializer):
    """POST·GET·PATCH /pages/{id}/ 응답 (API 명세 5장 PageDetail)"""

    author = UserSummarySerializer(source='user')
    forkedFrom = serializers.SerializerMethodField()
    versions = serializers.SerializerMethodField()
    comparison = serializers.SerializerMethodField()

    class Meta(PageSummarySerializer.Meta):
        fields = ['pageId', 'title', 'menu', 'author', 'coverImageUrl', 'goal', 'status',
                  'forkedFrom', 'overcomeBadge', 'versions', 'comparison', 'createdAt', 'updatedAt']

    # 버전·포크·비교 분석 모델 전까지 고정값 (OVENOTE-17 / 포크 / 비교 분석)
    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_forkedFrom(self, obj):
        return None

    @extend_schema_field(serializers.ListField(child=serializers.DictField()))
    def get_versions(self, obj):
        return []

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_comparison(self, obj):
        return None
