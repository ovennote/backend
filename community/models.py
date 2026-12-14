from django.conf import settings
from django.db import models

from bakings.models import BakingPage, Version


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


class Like(models.Model):
    """버전 하트 — ERD 수정안 15. Like (버전 대상)

    두 번 눌러도 409 대신 지금 상태를 돌려준다. 버전이 비공개가 되면 행은 두고 남에게만 안 보인다.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='likes', verbose_name='누른 사람',
    )
    version = models.ForeignKey(Version, on_delete=models.CASCADE, related_name='likes', verbose_name='버전')
    created_at = models.DateTimeField('누른 날', auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = '하트'
        verbose_name_plural = '하트'
        constraints = [
            models.UniqueConstraint(fields=['user', 'version'], name='uniq_like_per_user_version'),
        ]

    def __str__(self):
        return f'{self.user} ♥ {self.version}'


class Comment(models.Model):
    """버전 댓글 — ERD 수정안 15. Comment (버전 대상), 대댓글 없음(1단계)"""

    MAX_LENGTH = 500

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='comments', verbose_name='작성자',
    )
    version = models.ForeignKey(Version, on_delete=models.CASCADE, related_name='comments', verbose_name='버전')
    content = models.TextField('내용', max_length=MAX_LENGTH)
    created_at = models.DateTimeField('작성일', auto_now_add=True)
    updated_at = models.DateTimeField('수정일', auto_now=True)

    class Meta:
        ordering = ['created_at', 'id']
        verbose_name = '댓글'
        verbose_name_plural = '댓글'

    def __str__(self):
        return f'{self.user}: {self.content[:20]}'
