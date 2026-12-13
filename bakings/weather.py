"""날씨 자동 입력 — 기상청 초단기실황 (OVENOTE-18, API 명세 7장)

위경도 → 격자 변환과 기상청 응답 파싱은 데이터 파트의 `data/scripts/weather/kma.py`를 그대로 쓴다.
여기서는 서버에서 쓰기 위해 필요한 것만 더한다.
  - 서비스 키는 settings에서 읽는다 (프론트에 노출하지 않음)
  - 정각 자료가 늦게 올라오는 경우를 대비해 한 시간 전 자료까지 시도한다
  - 같은 격자·같은 기준 시각은 10분 동안 캐시해서 기상청 호출 횟수를 줄인다
  - 실패하면 WeatherUnavailable 하나로 묶는다 (뷰가 502로 응답하고 프론트는 직접 입력으로 넘어감)
"""
import logging
from datetime import datetime, timedelta
from urllib.parse import unquote

import requests
from django.conf import settings
from django.core.cache import cache

from data.scripts.weather import kma

logger = logging.getLogger(__name__)

# 위치 권한을 거부했을 때 쓰는 기본 지역 (서울시청)
DEFAULT_LOCATION = (37.5665, 126.9780)

CACHE_SECONDS = 10 * 60

# 기상청 5km 격자 범위. 이 밖은 기상청 자료가 없음
GRID_NX = range(1, 150)
GRID_NY = range(1, 254)


class WeatherUnavailable(Exception):
    """기상청 자료를 가져오지 못함 (키 없음, 네트워크 오류, 기상청 오류 코드, 값 없음)"""


def to_grid(lat, lon):
    """위경도 → (nx, ny). 기상청 격자 밖이면 None."""
    nx, ny = kma.latlon_to_grid(lat, lon)
    if nx not in GRID_NX or ny not in GRID_NY:
        return None
    return nx, ny


def _service_key():
    key = settings.DATA_GO_KR_KEY
    # 공공데이터포털의 Encoding 키를 넣어도 requests가 한 번 더 인코딩하지 않도록 풀어 둔다
    return unquote(key) if '%' in key else key


def _describe(exc):
    """로그용 오류 설명. requests 예외 메시지에는 서비스 키가 든 URL이 들어 있어서 그대로 남기지 않는다."""
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return f'HTTP {exc.response.status_code}'
    if isinstance(exc, requests.RequestException):
        return type(exc).__name__
    return f'{type(exc).__name__}: {exc}'


def current_weather(lat, lon, now=None):
    """현재 기온·습도. 반환: {temperature, humidity, baseTime, source: 'KMA'}"""
    key = _service_key()
    if not key:
        logger.error('DATA_GO_KR_KEY가 설정되지 않아 날씨를 가져올 수 없음')
        raise WeatherUnavailable('서비스 키 없음')

    nx, ny = kma.latlon_to_grid(lat, lon)
    now = (now or datetime.now(kma.KST)).astimezone(kma.KST)
    errors = []
    for hours_back in (0, 1):
        at = now - timedelta(hours=hours_back)
        base_date, base_time = kma.base_datetime(at)
        cache_key = f'kma:ncst:{nx}:{ny}:{base_date}{base_time}'
        cached = cache.get(cache_key)
        if cached is not None:
            return cached
        try:
            data = kma.current_weather(lat, lon, service_key=key, now=at)
        except (requests.RequestException, RuntimeError, KeyError, TypeError, ValueError) as exc:
            errors.append(f'{base_date}{base_time} {_describe(exc)}')
            continue
        if data.get('temperature') is None or data.get('humidity') is None:
            errors.append(f'{base_date}{base_time} 기온·습도 값 없음')
            continue
        data['humidity'] = round(data['humidity'])
        cache.set(cache_key, data, CACHE_SECONDS)
        return data

    logger.warning('기상청 초단기실황 호출 실패 (nx=%s, ny=%s): %s', nx, ny, ' / '.join(errors))
    raise WeatherUnavailable('기상청 자료 없음')
