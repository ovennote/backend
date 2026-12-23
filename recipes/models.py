from django.db import models

from bakings.models import Menu, Version


class Recipe(models.Model):
    """기본 레시피 — ERD 수정안 6. Recipe

    팀 시드 · YouTube 설명란 · TheMealDB · NCS 학습모듈 레시피를 한 테이블에 넣고 source_type으로 구분한다.
    베이킹 페이지를 시작할 때 고르는 '시작할 레시피'로 쓴다. 적재는 `manage.py load_recipes`.
    """

    class Difficulty(models.TextChoices):
        EASY = 'easy', '쉬움'
        NORMAL = 'normal', '보통'
        HARD = 'hard', '어려움'

    class SourceType(models.TextChoices):
        SEED = 'seed', 'OVENOTE 제공'
        YOUTUBE = 'youtube', 'YouTube'
        THEMEALDB = 'themealdb', 'TheMealDB'
        # 교육부 NCS 학습모듈 배합표 (OVENOTE-141). data/scripts/ncs/extract_recipes.py 로 정리
        NCS = 'ncs', 'NCS 학습모듈'

    # TheMealDB는 우리 메뉴와 맞지 않는 레시피가 많아 비워 둘 수 있다
    menu = models.ForeignKey(Menu, on_delete=models.SET_NULL, null=True, blank=True, related_name='recipes',
                             verbose_name='메뉴')
    title = models.CharField('제목', max_length=100)
    # "꼬끄 약 20쌍"처럼 문자열
    servings = models.CharField('분량', max_length=50, blank=True)
    # [{name, amount, unit}] / 문자열 배열 — Version과 같은 형식이라 그대로 ver.1 초안에 옮길 수 있다
    ingredients = models.JSONField('재료', default=list, blank=True)
    steps = models.JSONField('과정', default=list, blank=True)
    oven_temp = models.PositiveSmallIntegerField('굽기 온도(℃)', null=True, blank=True)
    bake_minutes = models.PositiveSmallIntegerField('굽기 시간(분)', null=True, blank=True)
    rest_minutes = models.PositiveSmallIntegerField('휴지 시간(분)', null=True, blank=True)
    rest_type = models.CharField('휴지 종류', max_length=5, choices=Version.RestType.choices, blank=True)
    source_type = models.CharField('출처 종류', max_length=10, choices=SourceType.choices)
    # YouTube 채널명 / "TheMealDB" / "OVENOTE 제공" / "NCS 학습모듈 과자류제품 재료 혼합(LM…)"
    source_name = models.CharField('출처', max_length=100)
    # 영상·원문 링크 (출처 표시, NF07)
    source_url = models.URLField('출처 링크', blank=True)
    image_url = models.URLField('이미지 URL', blank=True)
    # 맞춤 추천용 속성 (OVENOTE-113). recipes/tagging.py 규칙으로 채운다 — load_recipes·tag_recipes
    difficulty = models.CharField('난이도', max_length=6, choices=Difficulty.choices, blank=True)
    # 핵심 기술 키 목록 (예: ["meringue", "macaronage"]). 키 이름표는 recipes/tagging.py TECHNIQUES
    techniques = models.JSONField('핵심 기술', default=list, blank=True)
    # 팀이 검수했는지. 시드 초안은 false
    verified = models.BooleanField('검수 완료', default=False)
    created_at = models.DateTimeField('등록일', auto_now_add=True)

    class Meta:
        ordering = ['id']
        verbose_name = '기본 레시피'
        verbose_name_plural = '기본 레시피'
        indexes = [models.Index(fields=['menu', 'source_type'], name='recipe_menu_source_idx')]

    def __str__(self):
        return self.title
