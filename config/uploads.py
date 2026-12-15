"""올린 사진을 저장 전에 깨끗하게 다시 만든다 (OVENOTE-38).

왜 다시 저장하나:
- 휴대폰 사진의 EXIF에는 찍은 곳(GPS)·기기 정보가 들어 있다. 사진은 /media/ 주소로 누구나 받을 수 있어서
  그대로 두면 사진을 받은 사람이 사용자의 집 위치를 알 수 있다.
- 사진 뒤에 다른 내용(HTML·스크립트 등)을 숨긴 파일도 픽셀만 다시 그리면 사라진다.
이름은 원래 파일명 대신 임의의 이름을 쓴다(원래 이름에도 개인 정보가 담길 수 있다).
"""
import uuid
from io import BytesIO

from django.core.files.base import ContentFile
from PIL import Image, ImageOps

# 형식별 저장 옵션. JPEG·WEBP는 다시 압축되므로 눈으로 차이가 거의 없는 90으로
SAVE_OPTIONS = {
    'JPEG': {'quality': 90, 'optimize': True},
    'PNG': {'optimize': True},
    'WEBP': {'quality': 90},
}


def clean_image(file, fmt: str, ext: str) -> ContentFile:
    """Pillow가 읽은 형식(fmt) 그대로, 메타데이터 없이 다시 저장한 파일을 돌려준다.

    - EXIF 회전 정보는 지우기 전에 픽셀에 반영한다(안 그러면 세로 사진이 눕는다)
    - 움직이는 사진(GIF·APNG 등)은 첫 장면만 남는다 (우리가 받는 형식은 JPG·PNG·WEBP 정지 사진)
    """
    file.seek(0)
    with Image.open(file) as original:
        img = ImageOps.exif_transpose(original)
        if fmt == 'JPEG' and img.mode not in ('RGB', 'L'):
            img = img.convert('RGB')  # CMYK 등은 브라우저마다 다르게 보여서 RGB로
        elif img.mode == 'P':
            img = img.convert('RGBA')  # 팔레트 사진의 투명색 정보가 사라지지 않게
        # 픽셀만 새 그림에 옮긴다 → info(EXIF·PNG 글 조각 등)가 따라오지 않는다
        clean = Image.new(img.mode, img.size)
        clean.paste(img)
        out = BytesIO()
        clean.save(out, format=fmt, **SAVE_OPTIONS.get(fmt, {}))
    return ContentFile(out.getvalue(), name=f'{uuid.uuid4().hex}.{ext}')
