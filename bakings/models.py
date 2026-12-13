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
