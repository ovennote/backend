"""SSAFY GMS(OpenAI 호환 프록시) 클라이언트.

GMS 는 OpenAI SDK 의 base_url 만 바꿔서 쓰는 방식이다.
base_url 이 다르면 .env 의 GMS_BASE_URL 만 고치면 된다.
"""
from __future__ import annotations

import json
import time

from openai import OpenAI

from .config import env

_client: OpenAI | None = None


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
        out.extend(d.embedding for d in res.data)
    return out
