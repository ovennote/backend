from django.conf import settings
from django.db import models

from bakings.models import BakingPage


class Bookmark(models.Model):
    """남의 베이킹 페이지 저장 — ERD 수정안 15. Bookmark (페이지 대상)

    페이지가 남에게 안 보이게 되면(공개 버전 0개) 행은 그대로 두고 목록·개수에서만 빠진다.
    다시 공개되면 저장 목록에 돌아온다.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='bookmarks', verbose_name='저장한 사람',
    )
    page = models.ForeignKey(BakingPage, on_delete=models.CASCADE, related_name='bookmarks', verbose_name='페이지')
    created_at = models.DateTimeField('저장일', auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = '북마크'
        verbose_name_plural = '북마크'
        constraints = [
            models.UniqueConstraint(fields=['user', 'page'], name='uniq_bookmark_per_user_page'),
        ]

    def __str__(self):
        return f'{self.user} → {self.page}'
