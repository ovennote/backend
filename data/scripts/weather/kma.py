"""기상청 단기예보 조회서비스 - 초단기실황(getUltraSrtNcst) 클라이언트.

Django 백엔드의 GET /api/v1/weather/current 에서 그대로 import 해서 쓰면 된다.
    from data.scripts.weather.kma import current_weather
    current_weather(37.50, 127.04)  # {'temperature': 3.1, 'humidity': 58.0, 'baseTime': '...', 'source': 'KMA'}

실행 예:  python -m scripts.weather.kma 37.5013 127.0396
"""
from __future__ import annotations

import math
import sys
from datetime import datetime, timedelta, timezone

import requests

KST = timezone(timedelta(hours=9))
URL = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getUltraSrtNcst"

# 기상청 격자 변환(Lambert Conformal Conic) 상수 - 기상청 공식 예제와 동일
_RE, _GRID = 6371.00877, 5.0
_SLAT1, _SLAT2, _OLON, _OLAT = 30.0, 60.0, 126.0, 38.0
_XO, _YO = 43, 136


def latlon_to_grid(lat: float, lon: float) -> tuple[int, int]:
    """위경도 → 기상청 5km 격자(nx, ny)."""
    d = math.pi / 180.0
    re = _RE / _GRID
    slat1, slat2, olon, olat = _SLAT1 * d, _SLAT2 * d, _OLON * d, _OLAT * d
    sn = math.log(math.cos(slat1) / math.cos(slat2)) / math.log(
        math.tan(math.pi * 0.25 + slat2 * 0.5) / math.tan(math.pi * 0.25 + slat1 * 0.5)
    )
    sf = math.tan(math.pi * 0.25 + slat1 * 0.5) ** sn * math.cos(slat1) / sn
    ro = re * sf / math.tan(math.pi * 0.25 + olat * 0.5) ** sn
    ra = re * sf / math.tan(math.pi * 0.25 + lat * d * 0.5) ** sn
    theta = lon * d - olon
    if theta > math.pi:
        theta -= 2.0 * math.pi
    if theta < -math.pi:
        theta += 2.0 * math.pi
    theta *= sn
    nx = math.floor(ra * math.sin(theta) + _XO + 0.5)
    ny = math.floor(ro - ra * math.cos(theta) + _YO + 0.5)
    return nx, ny


def base_datetime(now: datetime | None = None) -> tuple[str, str]:
    """초단기실황은 매시 정각 자료가 약 10분 뒤 제공 → 10분 전이면 한 시간 전 자료 사용."""
    now = (now or datetime.now(KST)).astimezone(KST)
    if now.minute < 10:
        now -= timedelta(hours=1)
    return now.strftime("%Y%m%d"), now.strftime("%H00")


def current_weather(lat: float, lon: float, service_key: str | None = None, now: datetime | None = None) -> dict:
    if service_key is None:
        from ..common.config import env

        service_key = env("DATA_GO_KR_KEY", required=True)
    nx, ny = latlon_to_grid(lat, lon)
    base_date, base_time = base_datetime(now)
    params = {
        "serviceKey": service_key,  # Decoding 키를 넣으면 requests 가 인코딩해 줌
        "pageNo": 1,
        "numOfRows": 10,
        "dataType": "JSON",
        "base_date": base_date,
        "base_time": base_time,
        "nx": nx,
        "ny": ny,
    }
    res = requests.get(URL, params=params, timeout=5)
    res.raise_for_status()
    return parse_response(res.json(), base_date, base_time)


def parse_response(body: dict, base_date: str, base_time: str) -> dict:
    header = body.get("response", {}).get("header", {})
    if header.get("resultCode") != "00":
        raise RuntimeError(f"KMA error {header.get('resultCode')}: {header.get('resultMsg')}")
    items = body["response"]["body"]["items"]["item"]
    values = {it["category"]: float(it["obsrValue"]) for it in items}
    bt = datetime.strptime(base_date + base_time, "%Y%m%d%H%M").replace(tzinfo=KST)
    return {
        "temperature": values.get("T1H"),
        "humidity": values.get("REH"),
        "baseTime": bt.isoformat(timespec="minutes"),
        "source": "KMA",
    }


if __name__ == "__main__":
    lat, lon = (float(sys.argv[1]), float(sys.argv[2])) if len(sys.argv) == 3 else (37.5013, 127.0396)
    print("grid:", latlon_to_grid(lat, lon))
    print(current_weather(lat, lon))
