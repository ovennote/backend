from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from accounts.serializers import UserSummarySerializer
from ai.runner import content_hash
from ai.serializers import AnalysisResultSerializer
from config.uploads import clean_image
from recipes.models import Recipe

from .compare import MAX_COMPARE, MIN_COMPARE
from .menu_images import menu_image_url, photo_or_menu_image
from .models import BakingPage, Menu, SymptomTag, Version, VersionPhoto
from .outcome import is_first_try, is_success


class MenuSerializer(serializers.ModelSerializer):
    """GET /menus/ 항목"""

    menuId = serializers.IntegerField(source='id')
    imageUrl = serializers.SerializerMethodField()

    class Meta:
        model = Menu
        # group: 중분류 (OVENOTE-172). 목록은 분류표 순서(대분류 → 중분류 → 메뉴)
        fields = ['menuId', 'name', 'category', 'group', 'imageUrl']

    def get_imageUrl(self, obj) -> str:
        # 지정 이미지가 없으면 메뉴 기본 이미지 (bakings/static/menus/<메뉴ID>.jpg)
        return menu_image_url(obj, self.context.get('request'))


class SymptomSerializer(serializers.ModelSerializer):
    """GET /menus/{menuId}/symptoms/ 항목"""

    symptomId = serializers.IntegerField(source='id')

    class Meta:
        model = SymptomTag
        fields = ['symptomId', 'name', 'description']


class SymptomWithMenuSerializer(serializers.ModelSerializer):
    """GET /symptoms/ 항목 — 메뉴를 고르기 전 피드 증상 필터용"""

    symptomId = serializers.IntegerField(source='id')
    menuId = serializers.IntegerField(source='menu_id')

    class Meta:
        model = SymptomTag
        fields = ['symptomId', 'menuId', 'name']


class MenuBriefSerializer(serializers.Serializer):
    menuId = serializers.IntegerField(source='id')
    name = serializers.CharField()


class PageWriteSerializer(serializers.ModelSerializer):
    """POST /pages/ (menuId·title 필수, baseRecipeId 선택), PATCH /pages/{id}/ (menuId·baseRecipeId는 못 바꿈)"""

    menuId = serializers.PrimaryKeyRelatedField(source='menu', queryset=Menu.objects.all())
    # '시작할 레시피' (OVENOTE-143). 고른 메뉴의 레시피이거나 메뉴가 없는 레시피(TheMealDB 일부)만 된다
    baseRecipeId = serializers.PrimaryKeyRelatedField(
        source='base_recipe', queryset=Recipe.objects.all(), required=False, allow_null=True,
    )
    coverImageUrl = serializers.URLField(source='cover_image_url', required=False, allow_blank=True, max_length=200)

    class Meta:
        model = BakingPage
        fields = ['menuId', 'baseRecipeId', 'title', 'coverImageUrl', 'goal', 'status']
        extra_kwargs = {
            'goal': {'required': False},
            'status': {'required': False},
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance is not None:
            # 버전의 증상 태그가 메뉴에 묶여 있어 만든 뒤에는 메뉴를 바꾸지 않는다.
            # 시작한 레시피도 '어디서 시작했나' 기록이라 만들 때만 정한다
            self.fields.pop('menuId')
            self.fields.pop('baseRecipeId')

    def validate(self, attrs):
        recipe, menu = attrs.get('base_recipe'), attrs.get('menu')
        if recipe is not None and menu is not None and recipe.menu_id not in (None, menu.id):
            raise serializers.ValidationError({'baseRecipeId': ['고른 메뉴의 레시피가 아니에요.']})
        return attrs

    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('제목을 입력해 주세요.')
        return value

    def validate_goal(self, value):
        return value.strip()

    def update(self, instance, validated_data):
        # 커버 URL을 새로 정하면(빈 값 = 커버 지우기 포함) 올려 둔 커버 사진은 내린다. 커버는 한 가지만 남긴다
        with transaction.atomic():  # 파일은 저장이 커밋된 뒤에만 지운다
            if 'cover_image_url' in validated_data and instance.cover_image:
                remove_cover_file(instance)
            return super().update(instance, validated_data)


def remove_cover_file(page):
    """올린 커버 사진을 비우고, DB 저장이 끝난 뒤 파일도 지운다 (저장은 부르는 쪽에서)."""
    name = page.cover_image.name
    storage = page.cover_image.storage
    page.cover_image = ''
    if name:
        transaction.on_commit(lambda: storage.delete(name))


def _photo_url(photo, request):
    url = photo.image.url
    return request.build_absolute_uri(url) if request else url


class VersionSummarySerializer(serializers.ModelSerializer):
    """PageDetail.versions 항목"""

    versionId = serializers.IntegerField(source='id')
    versionNo = serializers.IntegerField(source='version_no')
    isPublic = serializers.BooleanField(source='is_public')
    thumbnailUrl = serializers.SerializerMethodField()
    createdAt = serializers.DateTimeField(source='created_at')

    class Meta:
        model = Version
        fields = ['versionId', 'versionNo', 'isPublic', 'thumbnailUrl', 'outcome', 'rating', 'goal', 'createdAt']

    def get_thumbnailUrl(self, obj) -> str | None:
        photos = list(obj.photos.all())  # prefetch 순서(order) 그대로
        request = self.context.get('request')
        return photo_or_menu_image(_photo_url(photos[0], request) if photos else None, obj.page.menu, request)


class PageSummarySerializer(serializers.ModelSerializer):
    """GET /users/me/pages/ 항목"""

    pageId = serializers.IntegerField(source='id')
    menu = MenuBriefSerializer()
    coverImageUrl = serializers.SerializerMethodField()
    hasCover = serializers.SerializerMethodField(
        help_text='직접 정한 커버(올린 사진 또는 커버 URL)가 있으면 true. false면 coverImageUrl은 최근 사진·메뉴 기본 이미지')
    versionCount = serializers.SerializerMethodField()
    overcomeBadge = serializers.SerializerMethodField(
        help_text='성공한 기록(결과 만족 또는 별 5개)이 있는 페이지. 극복과 한 번에 성공 모두 true')
    firstTryBadge = serializers.SerializerMethodField(
        help_text='보이는 첫 기록부터 성공(한 번에 성공). false인데 overcomeBadge가 true면 극복')
    createdAt = serializers.DateTimeField(source='created_at')
    updatedAt = serializers.DateTimeField(source='updated_at')

    class Meta:
        model = BakingPage
        fields = ['pageId', 'title', 'menu', 'coverImageUrl', 'hasCover', 'goal', 'status',
                  'versionCount', 'overcomeBadge', 'firstTryBadge', 'createdAt', 'updatedAt']

    # 목록은 뷰에서 annotate한 값(version_count·overcome·first_try)을 쓰고, 없으면 보이는 버전으로 계산한다
    def get_coverImageUrl(self, obj) -> str:
        # 직접 정한 커버(올린 사진 → 커버 URL) → 가장 최근 버전의 첫 사진 → 메뉴 기본 이미지
        request = self.context.get('request')
        return photo_or_menu_image(obj.cover_url(request) or self._latest_photo_url(obj), obj.menu, request) or ''

    def get_hasCover(self, obj) -> bool:
        return bool(obj.cover_image or obj.cover_image_url)

    def _latest_photo_url(self, obj) -> str | None:
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        photos = VersionPhoto.objects.filter(version__page=obj)
        if user is None or user.id != obj.user_id:
            photos = photos.filter(version__is_public=True)  # 비공개 버전 사진이 남에게 보이지 않게
        photo = photos.order_by('-version__version_no', 'order', 'id').first()
        return _photo_url(photo, request) if photo else None

    def get_versionCount(self, obj) -> int:
        if hasattr(obj, 'version_count'):
            return obj.version_count
        return len(self._visible_versions(obj))

    def get_overcomeBadge(self, obj) -> bool:
        if hasattr(obj, 'overcome'):
            return obj.overcome
        # 남에게는 공개 버전만 따진다(비공개 성공 기록으로 배지가 붙어 보이지 않게)
        return any(is_success(v) for v in self._visible_versions(obj))

    def get_firstTryBadge(self, obj) -> bool:
        if hasattr(obj, 'first_try'):
            return obj.first_try
        return is_first_try(self._visible_versions(obj))

    def _visible_versions(self, obj):
        cache = self.context.setdefault('_visible_versions', {})
        if obj.pk not in cache:
            request = self.context.get('request')
            user = getattr(request, 'user', None)
            qs = obj.versions.all()
            if user is None or user.id != obj.user_id:
                qs = qs.filter(is_public=True)
            cache[obj.pk] = list(qs.prefetch_related('photos').order_by('version_no'))
        return cache[obj.pk]


class BaseRecipeSerializer(serializers.ModelSerializer):
    """PageDetail.baseRecipe — 어떤 레시피로 시작했는지와 출처(NF07)"""

    recipeId = serializers.IntegerField(source='id')
    sourceType = serializers.ChoiceField(source='source_type', choices=Recipe.SourceType.choices)
    sourceName = serializers.CharField(source='source_name')
    sourceUrl = serializers.CharField(source='source_url')

    class Meta:
        model = Recipe
        fields = ['recipeId', 'title', 'sourceType', 'sourceName', 'sourceUrl']


# ---- 레시피 포크 (OVENOTE-126, API 명세 12장) ----

FORK_TITLE_MAX = 100


class ForkedFromSerializer(serializers.Serializer):
    versionId = serializers.IntegerField(allow_null=True, help_text='원본 버전. 지워졌거나 요청한 사람이 볼 수 없으면 null')
    authorNickname = serializers.CharField(help_text='가져올 때의 원본 작성자 닉네임 (원본이 지워져도 남음)')


def forked_from(page, request):
    """PageDetail.forkedFrom. 포크가 아니면 None.

    원본 버전이 비공개로 바뀌거나 지워지면 링크(versionId)만 빼고 닉네임 출처는 남긴다(명세 12장).
    """
    if page.forked_from_version_id is None and not page.forked_from_nickname:
        return None
    version_id = page.forked_from_version_id
    user = getattr(request, 'user', None)
    if version_id is not None and (
        user is None or not Version.objects.visible_to(user).filter(pk=version_id).exists()
    ):
        version_id = None
    return {'versionId': version_id, 'authorNickname': page.forked_from_nickname}


class ForkRequestSerializer(serializers.Serializer):
    """POST /versions/{id}/fork/ — 제목은 선택. 비우면 '○○님 마카롱 따라하기'"""

    title = serializers.CharField(max_length=FORK_TITLE_MAX, required=False, allow_blank=True)

    def validate_title(self, value):
        return value.strip()


def fork_title(author_nickname, menu_name):
    return f'{author_nickname}님 {menu_name} 따라하기'[:FORK_TITLE_MAX]


class IngredientValueSerializer(serializers.Serializer):
    amount = serializers.FloatField(allow_null=True)
    unit = serializers.CharField(allow_blank=True)
    delta = serializers.FloatField(allow_null=True, help_text='바로 앞 버전 대비 증감 (단위가 같을 때만)')


class IngredientRowSerializer(serializers.Serializer):
    name = serializers.CharField()
    values = IngredientValueSerializer(many=True, allow_null=True,
                                       help_text='versionNos와 같은 순서. 그 버전에 없는 재료는 null')


class IngredientChangesSerializer(serializers.Serializer):
    """버전별 재료 배합 변화표 (대시보드 focus·페이지 상세 공용)"""

    versionNos = serializers.ListField(child=serializers.IntegerField())
    rows = IngredientRowSerializer(many=True)


class PageDetailSerializer(PageSummarySerializer):
    """POST·GET·PATCH /pages/{id}/ 응답 (API 명세 5장 PageDetail)"""

    author = UserSummarySerializer(source='user')
    baseRecipe = BaseRecipeSerializer(source='base_recipe', allow_null=True, read_only=True)
    forkedFrom = serializers.SerializerMethodField()
    versions = serializers.SerializerMethodField()
    ingredientChanges = serializers.SerializerMethodField()
    comparison = serializers.SerializerMethodField()
    isBookmarked = serializers.SerializerMethodField()
    bookmarkCount = serializers.SerializerMethodField()

    class Meta(PageSummarySerializer.Meta):
        fields = ['pageId', 'title', 'menu', 'author', 'coverImageUrl', 'hasCover', 'goal', 'status',
                  'baseRecipe', 'forkedFrom', 'overcomeBadge', 'firstTryBadge', 'versions', 'ingredientChanges', 'comparison',
                  'isBookmarked', 'bookmarkCount', 'createdAt', 'updatedAt']

    @extend_schema_field(ForkedFromSerializer(allow_null=True))
    def get_forkedFrom(self, obj):
        return forked_from(obj, self.context.get('request'))

    @extend_schema_field(VersionSummarySerializer(many=True))
    def get_versions(self, obj):
        return VersionSummarySerializer(self._visible_versions(obj), many=True, context=self.context).data

    # 버전별 재료 배합 변화 (OVENOTE-168). 대시보드에 있던 표를 노트 상세로 옮김. 보는 사람에게 보이는 버전만
    @extend_schema_field(IngredientChangesSerializer)
    def get_ingredientChanges(self, obj):
        from dashboard.aggregates import ingredient_changes

        return ingredient_changes([(v.version_no, v.ingredients) for v in self._visible_versions(obj)])

    # 저장된 AI 비교 분석 (OVENOTE-158, API 명세 8-2). 없거나 남에게 비공개면 null
    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_comparison(self, obj):
        from ai.models import AIComparison
        from ai.serializers import ComparisonSerializer

        try:
            comparison = obj.comparison
        except AIComparison.DoesNotExist:
            return None
        user = getattr(self.context.get('request'), 'user', None)
        if not comparison.is_public and getattr(user, 'id', None) != obj.user_id:
            return None
        return ComparisonSerializer(comparison, context=self.context).data

    # 북마크(community.Bookmark, OVENOTE-36). 로그인 안 했거나 내 페이지면 false
    def get_isBookmarked(self, obj) -> bool:
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated or user.id == obj.user_id:
            return False
        return obj.bookmarks.filter(user=user).exists()

    def get_bookmarkCount(self, obj) -> int:
        return obj.bookmarks.count()


# ---- 버전 게시글 (OVENOTE-17) ----

VERSION_MAX_IMAGES = 5
VERSION_MAX_INGREDIENTS = 50
VERSION_MAX_STEPS = 30
VERSION_TEXT_MAX = 2000
VERSION_IMAGE_MAX_BYTES = 10 * 1024 * 1024  # NF08: 10MB
VERSION_IMAGE_FORMATS = {'JPEG': 'jpg', 'PNG': 'png'}  # NF08: JPG·PNG


class IngredientSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=50)
    # "약간"처럼 양을 안 적는 재료도 있어 비워 둘 수 있다
    amount = serializers.FloatField(min_value=0, max_value=100000, required=False, allow_null=True)
    unit = serializers.CharField(max_length=10, required=False, allow_blank=True, default='')

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('재료 이름을 입력해 주세요.')
        return value


class BakeSerializer(serializers.Serializer):
    ovenTemp = serializers.IntegerField(min_value=1, max_value=300)
    bakeMinutes = serializers.IntegerField(min_value=1, max_value=600)
    # 발효는 냉장 하룻밤처럼 길 수 있어 24시간까지
    restMinutes = serializers.IntegerField(min_value=0, max_value=1440, required=False, allow_null=True)
    restType = serializers.ChoiceField(choices=Version.RestType.choices, required=False, allow_blank=True,
                                       allow_null=True)


class EnvironmentSerializer(serializers.Serializer):
    temperature = serializers.FloatField(min_value=-30, max_value=50, required=False, allow_null=True)
    humidity = serializers.FloatField(min_value=0, max_value=100, required=False, allow_null=True)
    source = serializers.ChoiceField(choices=Version.EnvSource.choices, required=False,
                                     default=Version.EnvSource.USER)


class VersionWriteSerializer(serializers.Serializer):
    """POST /pages/{pageId}/versions/, PUT /versions/{versionId}/ 요청 (API 명세 6장 VersionRequest)

    PUT도 전체 교체라 같은 형식을 쓴다. context에 page(증상 메뉴 확인)·user(사진 주인 확인)·
    version(수정일 때, 이미 붙은 사진 허용)이 필요하다.
    """

    ingredients = IngredientSerializer(many=True, required=False, default=list)
    steps = serializers.ListField(
        child=serializers.CharField(max_length=500, allow_blank=True), required=False, default=list,
        max_length=VERSION_MAX_STEPS,
    )
    bake = BakeSerializer()
    environment = EnvironmentSerializer(required=False, allow_null=True, default=None)
    goal = serializers.CharField(max_length=200, required=False, allow_blank=True, default='')
    # 결과에 따라 증상 태그·결과 메모가 필수인지 달라진다 (OVENOTE-179, validate 참고). 없으면 예전처럼 '실패'
    outcome = serializers.ChoiceField(choices=Version.Outcome.choices, required=False, default=Version.Outcome.FAIL)
    symptomIds = serializers.ListField(child=serializers.IntegerField(), required=False, default=list, max_length=20)
    symptomText = serializers.CharField(max_length=VERSION_TEXT_MAX, required=False, allow_blank=True, default='')
    additionalInfo = serializers.CharField(max_length=VERSION_TEXT_MAX, required=False, allow_blank=True,
                                           allow_null=True, default='')
    rating = serializers.IntegerField(min_value=1, max_value=5, required=False, allow_null=True, default=None)
    imageIds = serializers.ListField(child=serializers.IntegerField(), required=False, default=list,
                                     max_length=VERSION_MAX_IMAGES)
    isPublic = serializers.BooleanField(required=False, default=True)

    def validate_ingredients(self, value):
        if len(value) > VERSION_MAX_INGREDIENTS:
            raise serializers.ValidationError(f'재료는 {VERSION_MAX_INGREDIENTS}개까지 적을 수 있어요.')
        return value

    def validate_steps(self, value):
        # 빈 줄은 버린다(입력칸만 추가하고 안 쓴 경우)
        return [step.strip() for step in value if step.strip()]

    def validate_symptomText(self, value):
        return value.strip()

    def validate_goal(self, value):
        return value.strip()

    def validate_additionalInfo(self, value):
        return (value or '').strip()

    def validate_symptomIds(self, value):
        ids = list(dict.fromkeys(value))  # 순서 유지하며 중복 제거
        page = self.context['page']
        found = set(SymptomTag.objects.filter(menu_id=page.menu_id, pk__in=ids).values_list('pk', flat=True))
        if len(found) != len(ids):
            raise serializers.ValidationError('이 메뉴의 증상 태그만 고를 수 있어요.')
        return ids

    def validate_imageIds(self, value):
        ids = list(dict.fromkeys(value))
        version = self.context.get('version')
        photos = VersionPhoto.objects.filter(pk__in=ids, uploader=self.context['user'])
        usable = {
            p.pk for p in photos
            if p.version_id is None or (version is not None and p.version_id == version.pk)
        }
        if len(usable) != len(ids):
            raise serializers.ValidationError('올린 사진을 찾을 수 없어요. 다시 올려 주세요.')
        return ids

    def validate(self, attrs):
        """실패: 증상 태그 1개 이상 + 결과 메모 / 아쉬움: 태그는 골라도 되고 메모 필수 / 만족: 태그 없음, 메모 선택"""
        outcome = attrs['outcome']
        errors = {}
        if outcome == Version.Outcome.SUCCESS:
            if attrs['symptomIds']:
                errors['symptomIds'] = "'만족스러워요'를 골랐다면 증상 태그는 빼 주세요."
        else:
            if outcome == Version.Outcome.FAIL and not attrs['symptomIds']:
                errors['symptomIds'] = '증상 태그를 하나 이상 골라 주세요.'
            if not attrs['symptomText']:
                errors['symptomText'] = (
                    '어떤 점이 아쉬웠는지 적어 주세요.' if outcome == Version.Outcome.PARTIAL
                    else '어떤 결과가 나왔는지 적어 주세요.'
                )
        if errors:
            raise serializers.ValidationError(errors)
        return attrs

    def to_model_fields(self):
        """검증된 값을 Version 필드로 바꾼다(증상·사진 연결은 따로)."""
        data = self.validated_data
        bake = data['bake']
        env = data.get('environment') or {}
        has_env = env.get('temperature') is not None or env.get('humidity') is not None
        return {
            'ingredients': [dict(item) for item in data['ingredients']],
            'steps': data['steps'],
            'oven_temp': bake['ovenTemp'],
            'bake_minutes': bake['bakeMinutes'],
            'rest_minutes': bake.get('restMinutes'),
            'rest_type': bake.get('restType') or '',
            'temperature': env.get('temperature'),
            'humidity': env.get('humidity'),
            'env_source': env.get('source', Version.EnvSource.USER) if has_env else Version.EnvSource.USER,
            'goal': data['goal'],
            'outcome': data['outcome'],
            'symptom_text': data['symptomText'],
            'additional_info': data['additionalInfo'],
            'rating': data['rating'],
            'is_public': data['isPublic'],
        }


class VersionImageSerializer(serializers.Serializer):
    imageId = serializers.IntegerField(source='id')
    url = serializers.SerializerMethodField()

    def get_url(self, photo) -> str:
        return _photo_url(photo, self.context.get('request'))


class VersionSymptomSerializer(serializers.Serializer):
    symptomId = serializers.IntegerField(source='id')
    name = serializers.CharField()


class VersionAuthorSerializer(serializers.Serializer):
    userId = serializers.IntegerField(source='id')
    nickname = serializers.CharField()


class VersionDetailSerializer(serializers.ModelSerializer):
    """GET·PUT /versions/{id}/, POST /pages/{id}/versions/ 응답 (API 명세 6장 VersionDetail)"""

    versionId = serializers.IntegerField(source='id')
    pageId = serializers.IntegerField(source='page_id')
    versionNo = serializers.IntegerField(source='version_no')
    pageTitle = serializers.CharField(source='page.title')
    menu = MenuBriefSerializer(source='page.menu')
    author = VersionAuthorSerializer(source='page.user')
    bake = serializers.SerializerMethodField()
    environment = serializers.SerializerMethodField()
    symptomIds = serializers.SerializerMethodField()
    symptoms = serializers.SerializerMethodField()
    symptomText = serializers.CharField(source='symptom_text')
    additionalInfo = serializers.CharField(source='additional_info')
    imageIds = serializers.SerializerMethodField()
    images = serializers.SerializerMethodField()
    isPublic = serializers.BooleanField(source='is_public')
    isMine = serializers.SerializerMethodField()
    likeCount = serializers.SerializerMethodField()
    commentCount = serializers.SerializerMethodField()
    isLiked = serializers.SerializerMethodField()
    analysis = serializers.SerializerMethodField()
    analysisStale = serializers.SerializerMethodField()
    createdAt = serializers.DateTimeField(source='created_at')
    updatedAt = serializers.DateTimeField(source='updated_at')

    class Meta:
        model = Version
        fields = [
            'versionId', 'pageId', 'versionNo', 'pageTitle', 'menu', 'author',
            'ingredients', 'steps', 'bake', 'environment', 'goal',
            'outcome', 'symptomIds', 'symptoms', 'symptomText', 'additionalInfo', 'rating',
            'imageIds', 'images', 'isPublic', 'isMine',
            'likeCount', 'commentCount', 'isLiked', 'analysis', 'analysisStale',
            'createdAt', 'updatedAt',
        ]

    @extend_schema_field(BakeSerializer)
    def get_bake(self, obj):
        return {
            'ovenTemp': obj.oven_temp, 'bakeMinutes': obj.bake_minutes,
            'restMinutes': obj.rest_minutes, 'restType': obj.rest_type or None,
        }

    @extend_schema_field(EnvironmentSerializer(allow_null=True))
    def get_environment(self, obj):
        if obj.temperature is None and obj.humidity is None:
            return None
        return {'temperature': obj.temperature, 'humidity': obj.humidity, 'source': obj.env_source}

    def _symptoms(self, obj):
        return list(obj.symptoms.all().order_by('versionsymptom__id'))

    def get_symptomIds(self, obj) -> list[int]:
        return [s.id for s in self._symptoms(obj)]

    @extend_schema_field(VersionSymptomSerializer(many=True))
    def get_symptoms(self, obj):
        return VersionSymptomSerializer(self._symptoms(obj), many=True).data

    def get_imageIds(self, obj) -> list[int]:
        return [p.id for p in obj.photos.all()]

    @extend_schema_field(VersionImageSerializer(many=True))
    def get_images(self, obj):
        return VersionImageSerializer(obj.photos.all(), many=True, context=self.context).data

    def get_isMine(self, obj) -> bool:
        request = self.context.get('request')
        return bool(request and request.user.is_authenticated and request.user.id == obj.page.user_id)

    def get_likeCount(self, obj) -> int:
        return obj.likes.count()

    def get_commentCount(self, obj) -> int:
        return obj.comments.count()

    def get_isLiked(self, obj) -> bool:
        request = self.context.get('request')
        if not (request and request.user.is_authenticated):
            return False
        return obj.likes.filter(user=request.user).exists()

    def _analysis(self, obj):
        try:
            return obj.analysis
        except ObjectDoesNotExist:
            return None

    @extend_schema_field(AnalysisResultSerializer(allow_null=True))
    def get_analysis(self, obj):
        analysis = self._analysis(obj)
        return AnalysisResultSerializer(analysis, context=self.context).data if analysis else None

    def get_analysisStale(self, obj) -> bool:
        """분석 뒤 분석 입력값이 바뀌었으면 True → '재분석' 버튼"""
        analysis = self._analysis(obj)
        return bool(analysis and analysis.content_hash != content_hash(obj))


# ---- 버전 나란히 비교 (OVENOTE-101, API 명세 9장) ----


class CompareQuerySerializer(serializers.Serializer):
    """GET /pages/{pageId}/compare/?versionIds=101,102"""

    versionIds = serializers.CharField()

    def validate_versionIds(self, value) -> list[int]:
        parts = [p.strip() for p in value.split(',') if p.strip()]
        if not all(p.isdigit() for p in parts):
            raise serializers.ValidationError('버전 번호(id)를 쉼표로 이어 보내 주세요.')
        ids = list(dict.fromkeys(int(p) for p in parts))  # 중복은 한 번만
        if not MIN_COMPARE <= len(ids) <= MAX_COMPARE:
            raise serializers.ValidationError(f'비교할 버전을 {MIN_COMPARE}~{MAX_COMPARE}개 골라 주세요.')
        return ids


class CompareVersionSerializer(serializers.ModelSerializer):
    """비교 표의 한 열. VersionDetail에서 비교에 필요한 것만"""

    versionId = serializers.IntegerField(source='id')
    versionNo = serializers.IntegerField(source='version_no')
    isPublic = serializers.BooleanField(source='is_public')
    thumbnailUrl = serializers.SerializerMethodField()
    bake = serializers.SerializerMethodField()
    environment = serializers.SerializerMethodField()
    symptoms = serializers.SerializerMethodField()
    symptomText = serializers.CharField(source='symptom_text')
    createdAt = serializers.DateTimeField(source='created_at')

    class Meta:
        model = Version
        fields = [
            'versionId', 'versionNo', 'isPublic', 'thumbnailUrl', 'ingredients', 'steps', 'bake',
            'environment', 'goal', 'outcome', 'symptoms', 'symptomText', 'rating', 'createdAt',
        ]

    def get_thumbnailUrl(self, obj) -> str | None:
        photos = list(obj.photos.all())
        request = self.context.get('request')
        return photo_or_menu_image(_photo_url(photos[0], request) if photos else None, obj.page.menu, request)

    @extend_schema_field(BakeSerializer)
    def get_bake(self, obj):
        return VersionDetailSerializer.get_bake(self, obj)

    @extend_schema_field(EnvironmentSerializer(allow_null=True))
    def get_environment(self, obj):
        return VersionDetailSerializer.get_environment(self, obj)

    @extend_schema_field(VersionSymptomSerializer(many=True))
    def get_symptoms(self, obj):
        return VersionSymptomSerializer(obj.symptoms.all().order_by('versionsymptom__id'), many=True).data


class CompareRatingSerializer(serializers.Serializer):
    versionId = serializers.IntegerField(source='id')
    versionNo = serializers.IntegerField(source='version_no')
    rating = serializers.IntegerField(allow_null=True)


class CompareSerializer(serializers.Serializer):
    """응답: 고른 버전(버전 번호 순) + 바뀐 칸 + 별점 추이(볼 수 있는 모든 버전)"""

    versions = CompareVersionSerializer(many=True)
    diffFields = serializers.ListField(child=serializers.CharField())
    ratings = CompareRatingSerializer(many=True)


class VersionVisibilitySerializer(serializers.Serializer):
    """PATCH /versions/{id}/visibility/"""

    isPublic = serializers.BooleanField()


class ImageUploadSerializer(serializers.Serializer):
    """POST /images/ (multipart `images[]` 최대 5장)"""

    images = serializers.ListField(
        child=serializers.ImageField(), allow_empty=False, max_length=VERSION_MAX_IMAGES,
    )

    def validate_images(self, files):
        for file in files:
            if file.size > VERSION_IMAGE_MAX_BYTES:
                raise serializers.ValidationError('사진은 한 장에 10MB 이하로 올려 주세요.')
            # 확장자·Content-Type은 바꿔서 보낼 수 있으므로 Pillow가 실제로 읽은 형식으로 판단
            fmt = getattr(getattr(file, 'image', None), 'format', None)
            if fmt not in VERSION_IMAGE_FORMATS:
                raise serializers.ValidationError('JPG, PNG 사진만 올릴 수 있어요.')
        # 위치(GPS) 등 EXIF를 지우고 임의 이름으로 다시 저장 (OVENOTE-38, config/uploads.py)
        return [clean_image(file, file.image.format, VERSION_IMAGE_FORMATS[file.image.format]) for file in files]


class PageCoverSerializer(serializers.Serializer):
    """POST /pages/{id}/cover/ (multipart `image` 1장). 버전 사진과 같은 규칙: JPG·PNG, 10MB 이하"""

    image = serializers.ImageField()

    def validate_image(self, file):
        if file.size > VERSION_IMAGE_MAX_BYTES:
            raise serializers.ValidationError('사진은 10MB 이하로 올려 주세요.')
        fmt = getattr(getattr(file, 'image', None), 'format', None)
        if fmt not in VERSION_IMAGE_FORMATS:
            raise serializers.ValidationError('JPG, PNG 사진만 올릴 수 있어요.')
        # 위치(GPS) 등 EXIF를 지우고 임의 이름으로 다시 저장 (OVENOTE-38, config/uploads.py)
        return clean_image(file, fmt, VERSION_IMAGE_FORMATS[fmt])


class PageCoverResponseSerializer(serializers.Serializer):
    coverImageUrl = serializers.CharField()


class WeatherQuerySerializer(serializers.Serializer):
    """GET /weather/current/ 쿼리. 위치 권한을 거부하면 둘 다 빼고 호출 → 기본 지역(서울)"""

    lat = serializers.FloatField(required=False, min_value=-90, max_value=90)
    lon = serializers.FloatField(required=False, min_value=-180, max_value=180)

    def validate(self, attrs):
        if ('lat' in attrs) != ('lon' in attrs):
            raise serializers.ValidationError({'location': ['lat과 lon은 함께 보내야 해요.']})
        return attrs


class WeatherSerializer(serializers.Serializer):
    temperature = serializers.FloatField(help_text='기온(℃), 기상청 T1H')
    humidity = serializers.IntegerField(help_text='습도(%), 기상청 REH')
    baseTime = serializers.DateTimeField(help_text='관측 기준 시각 (KST)')
    source = serializers.ChoiceField(choices=['KMA'])
