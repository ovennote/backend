from django.conf import settings
from django.db import models


class Menu(models.Model):
    """메뉴 (마카롱, 식빵, 쿠키…). 팀 시드 22개 — ERD 수정안 4. Menu"""

    class Category(models.TextChoices):
        PASTRY = '제과', '제과'
        BREAD = '제빵', '제빵'

    name = models.CharField('이름', max_length=30, unique=True)
    category = models.CharField('분류', max_length=10, choices=Category.choices)
    # YouTube 레시피 메뉴 매칭·검색용 별칭 (예: 마카롱 → 꼬끄)
    aliases = models.JSONField('별칭', default=list, blank=True)
    image_url = models.URLField('이미지 URL', blank=True)

    class Meta:
        ordering = ['id']
        verbose_name = '메뉴'
        verbose_name_plural = '메뉴'

    def __str__(self):
        return self.name


class SymptomTag(models.Model):
    """메뉴별 실패 증상 태그 (피에 없음, 속 빔…). 팀 시드 86개 — ERD 수정안 5. SymptomTag"""

    menu = models.ForeignKey(Menu, on_delete=models.CASCADE, related_name='symptoms', verbose_name='메뉴')
    name = models.CharField('이름', max_length=30)
    description = models.CharField('설명', max_length=200)
    # 문자열 배열. AI 분석 RAG의 증상 시드와 같은 내용
    causes = models.JSONField('원인', default=list, blank=True)
    fixes = models.JSONField('개선법', default=list, blank=True)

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

        남의 페이지는 공개 버전이 1개 이상일 때만 보인다(API 명세 미정 규칙 4).
        버전 모델(OVENOTE-17) 전이라 지금은 본인 페이지만 해당한다.
        """
        if not user.is_authenticated:
            return self.none()
        return self.filter(user=user)


class BakingPage(models.Model):
    """메뉴별 베이킹 시리즈. 안에 ver1, ver2… 버전 게시글이 쌓인다 — ERD 수정안 7. BakingPage

    기본 레시피(base_recipe)·포크(forked_from_version) 필드는 Recipe·Version 모델이 생길 때 추가한다.
    """

    class Status(models.TextChoices):
        IN_PROGRESS = 'ing', '진행 중'
        DONE = 'done', '완료'

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='pages', verbose_name='작성자',
    )
    # 버전의 증상 태그가 메뉴에 묶여 있어 메뉴는 지울 수 없게 막는다
    menu = models.ForeignKey(Menu, on_delete=models.PROTECT, related_name='pages', verbose_name='메뉴')
    title = models.CharField('제목', max_length=100)
    cover_image_url = models.URLField('커버 이미지 URL', blank=True)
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
