"""AI에게 보낼 사진 준비 (OVENOTE-94).

사진은 우리 서버(개발 중에는 내 컴퓨터)에 있어서, 주소만 알려 주면 바깥의 AI가 열어 볼 수 없다.
그래서 사진을 아주 긴 글자(base64)로 바꿔서 주문서에 직접 붙여 보낸다.
친구에게 "우리 집 앨범 봐"라고 하는 대신 사진을 복사해서 편지에 넣어 보내는 것과 같다.
"""
import base64
import logging
from io import BytesIO

from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

MAX_PHOTOS = 2    # AI에게 보내는 사진 수. 1장마다 크레딧이 들어서 앞 2장만 보낸다
PHOTO_SIDE = 512  # 긴 쪽 길이(픽셀). 저화질(detail=low)은 이 크기면 충분하다


def _to_data_url(photo) -> str:
    """사진 1장을 작게 줄여 글자로 바꾼다. 원본 파일은 건드리지 않는다."""
    with photo.image.open("rb") as file, Image.open(file) as original:
        img = ImageOps.exif_transpose(original)  # 휴대폰 사진이 옆으로 누워 보이지 않게 바로 세운다
        img = img.convert("RGB")                 # JPEG는 투명한 부분을 저장하지 못해서 일반 색으로 바꾼다
        img.thumbnail((PHOTO_SIDE, PHOTO_SIDE))  # 비율은 그대로 두고 줄인다. 작은 사진은 키우지 않는다
        out = BytesIO()
        # 새로 저장하면서 촬영 위치 같은 숨은 정보(EXIF)는 빠진다
        img.save(out, format="JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def photos_for_ai(version) -> list:
    """AI에게 보낼 사진 후보: 글의 앞 사진 MAX_PHOTOS장 (사진 순서대로)."""
    return list(version.photos.order_by("order", "id")[:MAX_PHOTOS])


def encode_photo_items(version) -> list[tuple[int, str]]:
    """[(사진 id, 글자로 바꾼 사진)]. 어떤 사진을 실제로 보냈는지 분석 결과에 남기려고 id도 같이 준다 (OVENOTE-92)."""
    items = []
    for photo in photos_for_ai(version):
        try:
            items.append((photo.pk, _to_data_url(photo)))
        except Exception as e:  # 파일이 없거나 깨졌어도 글만으로 분석은 계속한다
            logger.warning("사진을 열지 못해 빼고 분석합니다(photo=%s): %s", photo.pk, e)
    return items


def encode_photos(version) -> list[str]:
    """글의 앞 사진 MAX_PHOTOS장을 AI에게 보낼 글자 목록으로. 사진이 없으면 빈 목록."""
    return [url for _, url in encode_photo_items(version)]
