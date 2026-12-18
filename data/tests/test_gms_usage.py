"""데이터 스크립트 GMS 사용량 표시 (OVENOTE-140). GMS 는 부르지 않는다."""
from types import SimpleNamespace
from unittest import mock

from scripts.common import gms
from scripts.recipes import extract_youtube


def test_credits_use_same_prices_as_server():
    # 서버 ai/services/usage.py 와 같은 값: 입력 0.0015, 출력 0.006
    assert str(gms.credits("gpt-4o-mini", 2000, 600)) == "6.600"


def test_chat_json_records_tokens():
    gms.USAGE.clear()
    fake = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))],
        usage=SimpleNamespace(prompt_tokens=1200, completion_tokens=300),
    )
    client = mock.Mock()
    client.chat.completions.create.return_value = fake
    with mock.patch.object(gms, "client", return_value=client), mock.patch.object(gms, "env", return_value="gpt-4o-mini"):
        assert gms.chat_json("sys", "user") == {"ok": True}
    assert dict(gms.USAGE["gpt-4o-mini"]) == {"calls": 1, "input": 1200, "output": 300}
    assert "합계 약 3.600크레딧" in gms.usage_summary()
    gms.USAGE.clear()


def test_estimate_needs_no_gms():
    todo = [{"menu": "마카롱", "title": "꼬끄 만들기", "description": "아몬드가루 100g 슈가파우더 100g 흰자 70g 150도"}] * 2
    with mock.patch.object(gms, "client", side_effect=AssertionError("GMS 를 부르면 안 된다")):
        low, high = extract_youtube.estimate(todo)
    assert 0 < low < high
