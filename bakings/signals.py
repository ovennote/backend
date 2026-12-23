from django.db import transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import BakingPage, VersionPhoto


@receiver(post_delete, sender=VersionPhoto)
def delete_photo_file(sender, instance, **kwargs):
    """사진 행이 지워지면(버전·페이지 삭제로 함께 지워질 때 포함) media의 파일도 지운다.

    DB 삭제가 롤백되면 파일만 사라지는 일이 없게 커밋된 뒤에 지운다.
    """
    name = instance.image.name
    if name:
        storage = instance.image.storage
        transaction.on_commit(lambda: storage.delete(name))


@receiver(post_delete, sender=BakingPage)
def delete_cover_file(sender, instance, **kwargs):
    """페이지가 지워지면(회원 탈퇴로 함께 지워질 때 포함) 올린 커버 사진 파일도 지운다 (OVENOTE-16)."""
    name = instance.cover_image.name
    if name:
        storage = instance.cover_image.storage
        transaction.on_commit(lambda: storage.delete(name))
