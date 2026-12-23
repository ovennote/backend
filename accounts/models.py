from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models
from django.db.models import F, Q


class UserManager(BaseUserManager):
    """username 대신 email로 회원을 만드는 매니저."""

    use_in_migrations = True

    @classmethod
    def normalize_email(cls, email):
        # Django 기본은 도메인만 소문자로 바꾼다. 회원가입·로그인과 같은 규칙(전체 소문자)으로 통일해
        # createsuperuser로 만든 계정도 같은 방식으로 저장되게 한다 (OVENOTE-46)
        return (email or '').strip().lower()

    def get_by_natural_key(self, email):
        # 로그인(authenticate)·관리자 로그인 조회는 대소문자 무시
        return self.get(email__iexact=email)

    def _create_user(self, email, password, **extra_fields):
        if not email:
            raise ValueError('이메일은 필수입니다.')
        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', False)
        extra_fields.setdefault('is_superuser', False)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        if extra_fields.get('is_staff') is not True:
            raise ValueError('관리자는 is_staff=True 여야 합니다.')
        if extra_fields.get('is_superuser') is not True:
            raise ValueError('관리자는 is_superuser=True 여야 합니다.')
        return self._create_user(email, password, **extra_fields)


class User(AbstractUser):
    """회원. 이메일로 로그인하고 username은 쓰지 않는다 (ERD 수정안 1. User)."""

    username = None
    first_name = None
    last_name = None

    email = models.EmailField('이메일', unique=True)
    nickname = models.CharField('닉네임', max_length=20, unique=True)
    profile_image = models.ImageField('프로필 사진', upload_to='profiles/', blank=True)
    bio = models.CharField('소개', max_length=200, blank=True)
    # 위치 권한 거부 시 기본 지역을 쓰므로 null 허용 (기상청 격자 좌표)
    region_nx = models.PositiveSmallIntegerField(null=True, blank=True)
    region_ny = models.PositiveSmallIntegerField(null=True, blank=True)

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['nickname']

    objects = UserManager()

    class Meta:
        verbose_name = '회원'
        verbose_name_plural = '회원'

    def __str__(self):
        return f'{self.nickname} <{self.email}>'


class OvenProfile(models.Model):
    """오븐 성향 (ERD 수정안 2. OvenProfile). AI 분석 때 실제 온도 환산에 쓴다."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='oven')
    oven_type = models.CharField('오븐 종류', max_length=30, blank=True)  # 컨벡션/전기/가스 등
    # 표기 온도 대비 실제 온도 차(℃). 표기 170℃인데 실제 180℃면 +10
    temp_offset = models.SmallIntegerField('온도 차이(℃)', default=0)
    memo = models.TextField('메모', blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '오븐 성향'
        verbose_name_plural = '오븐 성향'

    def __str__(self):
        return f'{self.user.nickname}의 오븐'


class BakingProfile(models.Model):
    """베이킹 취향 설문 (OVENOTE-190). 온보딩에서 받는 경험·관심 베이킹. 둘 다 건너뛸 수 있다.
    행이 있으면 설문을 한 번 본 것(답했거나 건너뜀), 없으면 아직 안 본 것.
    AI(추천·분석·챗봇)는 getattr(user, 'baking', None)으로 읽는다."""

    class Experience(models.TextChoices):
        FIRST = 'first', '처음이에요'
        SOME = 'some', '몇 번 해 봤어요'
        REGULAR = 'regular', '꾸준히 굽고 있어요'
        CONFIDENT = 'confident', '자신 있어요'

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='baking')
    experience = models.CharField('베이킹 경험', max_length=10, choices=Experience.choices, blank=True)
    # 관심 있는 베이킹: 메뉴 중분류(Menu.group) 이름 목록. 예: ["쿠키·구움과자", "식사빵"]
    interests = models.JSONField('관심 있는 베이킹', default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '베이킹 취향'
        verbose_name_plural = '베이킹 취향'

    def __str__(self):
        return f'{self.user.nickname}의 베이킹 취향'


class Follow(models.Model):
    """팔로우 (ERD 수정안 3. Follow). 같은 사람을 두 번, 자기 자신을 팔로우할 수 없다."""

    follower = models.ForeignKey(User, on_delete=models.CASCADE, related_name='following_links',
                                 verbose_name='팔로우하는 사람')
    following = models.ForeignKey(User, on_delete=models.CASCADE, related_name='follower_links',
                                  verbose_name='팔로우받는 사람')
    created_at = models.DateTimeField('팔로우한 날', auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = '팔로우'
        verbose_name_plural = '팔로우'
        constraints = [
            models.UniqueConstraint(fields=['follower', 'following'], name='uniq_follow'),
            models.CheckConstraint(condition=~Q(follower=F('following')), name='no_self_follow'),
        ]

    def __str__(self):
        return f'{self.follower_id} → {self.following_id}'
