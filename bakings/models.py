from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Case, IntegerField, Q, Value, When


class Menu(models.Model):
    """메뉴 (마카롱, 식빵, 쿠키…). 팀 시드 22개 — ERD 수정안 4. Menu
    OVENOTE-172: 분류표(data/seed/menu_taxonomy.json)로 대분류(category) › 중분류(group) › 메뉴, 41개."""

    class Category(models.TextChoices):
        PASTRY = '제과', '제과'
        BREAD = '제빵', '제빵'
        OTHER = '기타', '기타'

    name = models.CharField('이름', max_length=30, unique=True)
    category = models.CharField('분류', max_length=10, choices=Category.choices)
    # 중분류 (쿠키·구움과자, 식사빵…). 분류표에 없는 메뉴(관리자가 직접 만든 것)는 빈 값
    group = models.CharField('중분류', max_length=30, blank=True, default='')
    # 분류표 순서 (대분류 → 중분류 → 메뉴). 화면의 필터·토글 목록이 이 순서를 따른다
    sort_order = models.PositiveIntegerField('순서', default=0)
    # YouTube 레시피 메뉴 매칭·검색용 별칭 (예: 마카롱 → 꼬끄)
    aliases = models.JSONField('별칭', default=list, blank=True)
    image_url = models.URLField('이미지 URL', blank=True)

    class Meta:
        ordering = ['sort_order', 'id']
        verbose_name = '메뉴'
        verbose_name_plural = '메뉴'

    def __str__(self):
        return self.name


OTHER_SYMPTOM = '기타'


class SymptomTagQuerySet(models.QuerySet):
    def in_display_order(self):
        """메뉴 순 → 시드 순, '기타'는 메뉴마다 맨 끝 (나중에 증상을 더해도 '기타'가 끝에 오게)."""
        last = Case(When(name=OTHER_SYMPTOM, then=Value(1)), default=Value(0), output_field=IntegerField())
        return self.order_by('menu_id', last, 'id')


class SymptomTag(models.Model):
    """메뉴별 실패 증상 태그 (피에 없음, 속 빔…). 팀 시드 86개 — ERD 수정안 5. SymptomTag
    OVENOTE-177: 메뉴마다 6개 이상 + 맨 끝에 '기타'(목록에 없는 증상, 결과 메모로 설명)."""

    objects = SymptomTagQuerySet.as_manager()

    menu = models.ForeignKey(Menu, on_delete=models.CASCADE, related_name='symptoms', verbose_name='메뉴')
    name = models.CharField('이름', max_length=30)
    description = models.CharField('설명', max_length=200)
    # 문자열 배열. AI 분석 RAG의 증상 시드와 같은 내용
    causes = models.JSONField('원인', default=list, blank=True)
    fixes = models.JSONField('개선법', default=list, blank=True)

    @property
    def is_other(self):
        return self.name == OTHER_SYMPTOM

    class Meta:
        ordering = ['menu_id', 'id']
        verbose_name = '실패 증상 태그'
        verbose_name_plural = '실패 증상 태그'
        constraints = [
            models.UniqueConstraint(fields=['menu', 'name'], name='uniq_symptom_per_menu'),
        ]

    def __str__(self):
        return f'{self.menu.name} · {self.name}'


class BakingPageQuerySet(models.QuerySet):
    def visible_to(self, user):
        """요청한 사람이 볼 수 있는 페이지.

        본인 페이지는 전부, 남의 페이지는 공개 버전이 1개 이상일 때만 보인다(API 명세 미정 규칙 4).
        """
        has_public = Q(versions__is_public=True)
        if user.is_authenticated:
            return self.filter(Q(user=user) | has_public).distinct()
        return self.filter(has_public).distinct()


class BakingPage(models.Model):
    """메뉴별 베이킹 시리즈. 안에 ver1, ver2… 버전 게시글이 쌓인다 — ERD 수정안 7. BakingPage"""

    class Status(models.TextChoices):
        IN_PROGRESS = 'ing', '진행 중'
        DONE = 'done', '완료'

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='pages', verbose_name='작성자',
    )
    # 버전의 증상 태그가 메뉴에 묶여 있어 메뉴는 지울 수 없게 막는다
    menu = models.ForeignKey(Menu, on_delete=models.PROTECT, related_name='pages', verbose_name='메뉴')
    # '시작할 레시피'로 고른 기본 레시피 (OVENOTE-143). 레시피가 지워져도 페이지는 남긴다
    base_recipe = models.ForeignKey(
        'recipes.Recipe', on_delete=models.SET_NULL, null=True, blank=True, related_name='pages',
        verbose_name='시작한 기본 레시피',
    )
    # 남의 공개 버전에서 가져온 페이지 (OVENOTE-126). 원본 버전이 지워져도 닉네임으로 출처를 남긴다
    forked_from_version = models.ForeignKey(
        'Version', on_delete=models.SET_NULL, null=True, blank=True, related_name='forks',
        verbose_name='가져온 원본 버전',
    )
    forked_from_nickname = models.CharField('원본 작성자 닉네임', max_length=20, blank=True)
    title = models.CharField('제목', max_length=100)
    cover_image_url = models.URLField('커버 이미지 URL', blank=True)
    # 직접 올린 커버 사진 (OVENOTE-16, POST /pages/{id}/cover/). 있으면 cover_image_url보다 먼저 쓴다
    cover_image = models.ImageField('커버 사진', upload_to='covers/%Y/%m/', blank=True)
    goal = models.CharField('목표', max_length=200, blank=True)
    status = models.CharField('상태', max_length=10, choices=Status.choices, default=Status.IN_PROGRESS)
    created_at = models.DateTimeField('생성일', auto_now_add=True)
    updated_at = models.DateTimeField('수정일', auto_now=True)

    objects = BakingPageQuerySet.as_manager()

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = '베이킹 페이지'
        verbose_name_plural = '베이킹 페이지'

    def __str__(self):
        return self.title

    def cover_url(self, request=None) -> str:
        """직접 정한 커버 주소. 올린 사진 → 커버 URL 순, 둘 다 없으면 ''."""
        if self.cover_image:
            url = self.cover_image.url
            return request.build_absolute_uri(url) if request else url
        return self.cover_image_url


class VersionQuerySet(models.QuerySet):
    def visible_to(self, user):
        """비공개 버전은 작성자 본인만 본다. 남에게는 존재 자체를 숨긴다(API 명세 0장)."""
        if user.is_authenticated:
            return self.filter(Q(is_public=True) | Q(page__user=user))
        return self.filter(is_public=True)


class Version(models.Model):
    """페이지 안의 ver1, ver2… 베이킹 기록 — ERD 수정안 8. Version"""

    class RestType(models.TextChoices):
        REST = '휴지', '휴지'
        PROOF = '발효', '발효'
        DRY = '건조', '건조'

    class EnvSource(models.TextChoices):
        KMA = 'KMA', '기상청'
        USER = 'USER', '직접 입력'

    class Outcome(models.TextChoices):
        """이번 결과 (OVENOTE-179). 실패만 증상 태그가 필수, 만족이면 증상·AI 분석이 없다."""
        FAIL = 'fail', '실패했어요'
        PARTIAL = 'partial', '잘 됐지만 아쉬워요'
        SUCCESS = 'success', '만족스러워요'

    page = models.ForeignKey(BakingPage, on_delete=models.CASCADE, related_name='versions', verbose_name='페이지')
    version_no = models.PositiveSmallIntegerField('버전 번호')
    # [{name, amount, unit}] / 문자열 배열 — Recipe와 같은 형식
    ingredients = models.JSONField('재료', default=list, blank=True)
    steps = models.JSONField('과정', default=list, blank=True)
    # 오븐 표기 온도. 실제 온도는 OvenProfile.temp_offset으로 계산
    oven_temp = models.PositiveSmallIntegerField('굽기 온도(℃)')
    bake_minutes = models.PositiveSmallIntegerField('굽기 시간(분)')
    rest_minutes = models.PositiveSmallIntegerField('휴지 시간(분)', null=True, blank=True)
    rest_type = models.CharField('휴지 종류', max_length=5, choices=RestType.choices, blank=True)
    temperature = models.FloatField('기온(℃)', null=True, blank=True)
    humidity = models.FloatField('습도(%)', null=True, blank=True)
    # 날씨 자동값을 사용자가 고쳤는지 (OVENOTE-18 환경 자동 입력)
    env_source = models.CharField('환경 출처', max_length=4, choices=EnvSource.choices, default=EnvSource.KMA)
    goal = models.CharField('목표', max_length=200, blank=True)
    symptoms = models.ManyToManyField(SymptomTag, through='VersionSymptom', related_name='versions',
                                      verbose_name='실패 증상')
    outcome = models.CharField('결과', max_length=7, choices=Outcome.choices, default=Outcome.FAIL)
    # 실패·아쉬움이면 무엇이 문제였는지, 만족이면 잘 된 비결(안 써도 됨)
    symptom_text = models.TextField('결과 메모', blank=True)
    # AI 되묻기 답변이 붙는 곳. 직접 고칠 수도 있다
    additional_info = models.TextField('추가 정보', blank=True)
    # 사용자 자기평가 별점. 결과 '만족' 또는 5점 버전이 있으면 성공한 페이지 (bakings/outcome.py)
    rating = models.PositiveSmallIntegerField(
        '별점', null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(5)],
    )
    is_public = models.BooleanField('공개', default=True)
    created_at = models.DateTimeField('작성일', auto_now_add=True)
    updated_at = models.DateTimeField('수정일', auto_now=True)

    objects = VersionQuerySet.as_manager()

    class Meta:
        ordering = ['page_id', 'version_no']
        verbose_name = '버전'
        verbose_name_plural = '버전'
        constraints = [
            models.UniqueConstraint(fields=['page', 'version_no'], name='uniq_version_no_per_page'),
            models.CheckConstraint(
                condition=Q(rating__isnull=True) | Q(rating__gte=1, rating__lte=5), name='version_rating_1_to_5',
            ),
        ]

    def __str__(self):
        return f'{self.page.title} · ver{self.version_no}'


class VersionSymptom(models.Model):
    """버전 ↔ 증상 태그 N:M — ERD 수정안 9"""

    version = models.ForeignKey(Version, on_delete=models.CASCADE)
    # 기록에 쓰인 증상은 시드를 고쳐도 지워지지 않게 막는다
    tag = models.ForeignKey(SymptomTag, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['version', 'tag'], name='uniq_symptom_per_version'),
        ]


class VersionPhoto(models.Model):
    """버전 결과 사진 — ERD 수정안 10

    먼저 POST /images/로 올리고(version 없음) 글을 쓸 때 imageIds로 연결한다.
    """

    version = models.ForeignKey(
        Version, on_delete=models.CASCADE, null=True, blank=True, related_name='photos', verbose_name='버전',
    )
    # 남이 올린 사진 id를 내 글에 붙이지 못하게 올린 사람을 남긴다
    uploader = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='version_photos', verbose_name='올린 사람',
    )
    image = models.ImageField('사진', upload_to='versions/%Y/%m/')
    # 글에서의 순서. AI 분석에는 앞 3장만 쓴다
    order = models.PositiveSmallIntegerField('순서', default=0)
    created_at = models.DateTimeField('올린 날', auto_now_add=True)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = '버전 사진'
        verbose_name_plural = '버전 사진'

    def __str__(self):
        return self.image.name
