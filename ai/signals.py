"""버전이 저장·수정·삭제되면 '나도 같은 실패' 책장(ai/services/similar.py)도 따라 고친다.

- settings.SIMILAR_INDEX_ENABLED가 켜져 있을 때만 (기본 꺼짐: 저장할 때마다 GMS 임베딩 크레딧을 쓰니까)
- DB 저장이 끝난 뒤(on_commit)에 한다 → 증상 태그까지 다 붙은 글로, 저장이 취소되면 하지 않는다
- 무슨 일이 있어도 글 저장을 실패시키지 않는다. 안 되면 경고만 남기고, 나중에 index_versions 명령으로 맞춘다
"""
import logging

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from bakings.models import Version

logger = logging.getLogger(__name__)


def _enabled() -> bool:
    return settings.SIMILAR_INDEX_ENABLED and not settings.LLM_MOCK


def sync_version(version_id) -> None:
    """지금 DB 상태에 맞게 넣거나 뺀다."""
    from .services.similar import index_version, remove_version

    try:
        version = (
            Version.objects.select_related("page__menu", "page__user").prefetch_related("symptoms")
            .filter(pk=version_id).first()
        )
        if version is None:
            remove_version(version_id)
        else:
            index_version(version)
    except Exception:  # noqa: BLE001 — 키 없음·네트워크·벡터DB 문제 모두 글 저장을 막지 않는다
        logger.warning("'나도 같은 실패' 색인 실패(version=%s). index_versions로 다시 맞추세요.", version_id,
                       exc_info=True)


@receiver(post_save, sender=Version)
def version_saved(sender, instance, raw=False, **kwargs):
    if raw or not _enabled():
        return
    version_id = instance.pk
    transaction.on_commit(lambda: sync_version(version_id))


@receiver(post_delete, sender=Version)
def version_deleted(sender, instance, **kwargs):
    if not _enabled():
        return
    version_id = instance.pk
    transaction.on_commit(lambda: sync_version(version_id))
