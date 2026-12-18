"""SSAFY GMS(OpenAI 호환 프록시) 클라이언트.

GMS 는 OpenAI SDK 의 base_url 만 바꿔서 쓰는 방식이다.
base_url 이 다르면 .env 의 GMS_BASE_URL 만 고치면 된다.

사용량: 부를 때마다 토큰 수를 USAGE 에 모으고, 스크립트가 끝날 때 "GMS 사용량: … 약 N크레딧"을 출력한다
(OVENOTE-140). 데이터 스크립트는 Django 밖에서 돌아 서버 가계부(LlmUsage)에는 적지 않는다.
"""
from __future__ import annotations

import atexit
import json
import time
from collections import defaultdict
from decimal import Decimal

from openai import OpenAI

from .config import env

_client: OpenAI | None = None

# 가격표: 모델 → (입력 토큰 1개, 출력 토큰 1개) GMS 크레딧. ai/services/usage.py 의 PRICES 와 같은 값 (2026-12-11 확인)
PRICES = {
    "gpt-4o-mini": (Decimal("0.0015"), Decimal("0.006")),
    "text-embedding-3-small": (Decimal("0.0002"), Decimal("0")),
}
# 모델 → {"calls", "input", "output"} 이번 실행에서 쓴 양
USAGE: dict[str, dict[str, int]] = defaultdict(lambda: {"calls": 0, "input": 0, "output": 0})


def record(model: str, input_tokens: int, output_tokens: int) -> None:
    row = USAGE[model]
    row["calls"] += 1
    row["input"] += input_tokens or 0
    row["output"] += output_tokens or 0


def credits(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    price_in, price_out = PRICES.get(model, (Decimal(0), Decimal(0)))
    return (input_tokens * price_in + output_tokens * price_out).quantize(Decimal("0.001"))


def usage_summary() -> str:
    parts, total = [], Decimal(0)
    for model, row in USAGE.items():
        cost = credits(model, row["input"], row["output"])
        total += cost
        parts.append(f"{model} {row['calls']}회 (입력 {row['input']:,} · 출력 {row['output']:,} 토큰) {cost}크레딧")
    return f"GMS 사용량: {' / '.join(parts)} → 합계 약 {total}크레딧" if parts else "GMS 사용량: 없음"


@atexit.register
def _print_usage_at_exit() -> None:
    if USAGE:
        print(usage_summary())


def client() -> OpenAI:
    global _client
    if _client is None:
        # Windows 루트 인증서 저장소가 오래된 PC에서도 TLS가 되도록 certifi 번들을 쓴다.
        import ssl

        import certifi
        from openai import DefaultHttpxClient

        ctx = ssl.create_default_context(cafile=certifi.where())
        _client = OpenAI(
            api_key=env("GMS_KEY", required=True),
            base_url=env("GMS_BASE_URL", "https://gms.ssafy.io/gmsapi/api.openai.com/v1"),
            http_client=DefaultHttpxClient(verify=ctx),
        )
    return _client


def chat_json(system: str, user: str, retries: int = 3) -> dict:
    """JSON 객체로만 답하게 하는 chat 호출. 실패 시 지수 백오프 재시도."""
    model = env("GMS_CHAT_MODEL", "gpt-4o-mini")
    for attempt in range(retries):
        try:
            res = client().chat.completions.create(
                model=model,
                temperature=0.2,
                response_format={"type": "json_object"},
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            )
            if res.usage:
                record(model, res.usage.prompt_tokens, res.usage.completion_tokens)
            return json.loads(res.choices[0].message.content)
        except Exception as e:  # noqa: BLE001 - 네트워크/파싱 오류 모두 재시도
            if attempt == retries - 1:
                raise
            print(f"  [gms] 재시도 {attempt + 1}: {e}")
            time.sleep(2 ** attempt)
    raise RuntimeError("unreachable")


def embed(texts: list[str], batch: int = 64) -> list[list[float]]:
    model = env("GMS_EMBED_MODEL", "text-embedding-3-small")
    out: list[list[float]] = []
    for i in range(0, len(texts), batch):
        res = client().embeddings.create(model=model, input=texts[i : i + batch])
        if res.usage:
            record(model, res.usage.prompt_tokens, 0)
        out.extend(d.embedding for d in res.data)
    return out
