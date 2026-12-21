"""사진이 없을 때 보여 줄 메뉴 기본 이미지 (메뉴마다 한 장, bakings/static/menus/<메뉴ID>.jpg).

출처·라이선스는 bakings/static/menus/CREDITS.md. 파일이 없으면 예전처럼 빈 값(사진 없음)을 돌려준다.
메뉴에 image_url이 따로 있으면 그걸 먼저 쓴다.
"""
from functools import lru_cache

from django.contrib.staticfiles import finders
from django.templatetags.static import static

EXTS = ('jpg', 'png', 'webp')


@lru_cache(maxsize=None)
def _static_path(menu_id: int) -> str | None:
    for ext in EXTS:
        path = f'menus/{menu_id}.{ext}'
        if finders.find(path):
            return static(path)
    return None


def menu_image_url(menu, request=None) -> str:
    """메뉴 대표 이미지 주소. 메뉴에 지정된 이미지 → 메뉴 기본 이미지 → ''."""
    if menu.image_url:
        return menu.image_url
    url = _static_path(menu.pk)
    if not url:
        return ''
    return request.build_absolute_uri(url) if request else url


def photo_or_menu_image(photo_url, menu, request=None):
    """올린 사진이 있으면 그 주소, 없으면 메뉴 기본 이미지. 기본 이미지도 없으면 photo_url 그대로(None/'')."""
    return photo_url or menu_image_url(menu, request) or photo_url
