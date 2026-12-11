from datetime import datetime

from scripts.weather.kma import KST, base_datetime, latlon_to_grid, parse_response


def test_grid_known_points():
    # 기상청 격자 대응표 값
    assert latlon_to_grid(37.5665, 126.9780) == (60, 127)   # 서울시청
    assert latlon_to_grid(35.1796, 129.0756) == (98, 76)    # 부산시청


def test_base_time_before_10min_uses_previous_hour():
    assert base_datetime(datetime(2026, 12, 11, 0, 5, tzinfo=KST)) == ("20261210", "2300")
    assert base_datetime(datetime(2026, 12, 11, 10, 40, tzinfo=KST)) == ("20261211", "1000")


def test_parse_response():
    body = {"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL_SERVICE"},
            "body": {"items": {"item": [
                {"category": "T1H", "obsrValue": "-1.2"},
                {"category": "REH", "obsrValue": "55"},
                {"category": "PTY", "obsrValue": "0"}]}}}}
    out = parse_response(body, "20261211", "1000")
    assert out == {"temperature": -1.2, "humidity": 55.0, "baseTime": "2026-12-11T10:00+09:00", "source": "KMA"}
