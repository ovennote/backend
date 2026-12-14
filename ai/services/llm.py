"""GMS(SSAFY의 OpenAI 호환 창구) 부르기.

GMS는 OpenAI SDK에서 주소(base_url)만 바꿔서 쓴다. 키와 모델은 .env에서 읽는다.
backend/.env에 없으면 data/.env 값을 쓴다 (DATA_GO_KR_KEY와 같은 방식, config/settings.py).
  GMS_KEY=...            (팀 키, 깃에 올리지 않는다)
  GMS_BASE_URL=...       (기본값 아래)
  ANALYSIS_MODEL=...     (기본 gpt-4o-mini, API 명세 8장)
  GMS_EMBED_MODEL=...    (기본 text-embedding-3-small, 벡터DB 만들 때와 같아야 한다)
"""
import json
import os
import ssl

import certifi
from django.conf import settings
from dotenv import dotenv_values
from openai import DefaultHttpxClient, OpenAI

DEFAULT_BASE_URL = "https://gms.ssafy.io/gmsapi/api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_EMBED_MODEL = "text-embedding-3-small"

_client = None


class LLMError(Exception):
    """GMS 호출이 실패했거나 답이 JSON이 아닐 때."""


def env(name: str, default: str = "") -> str:
    """환경변수 → 없으면 data/.env → 없으면 기본값."""
    return (
        os.environ.get(name)
        or dotenv_values(settings.BASE_DIR / "data" / ".env").get(name)
        or default
    )


def get_client() -> OpenAI:
    """GMS 연결은 한 번만 만들어 두고 계속 쓴다."""
    global _client
    if _client is None:
        key = env("GMS_KEY")
        if not key:
            raise LLMError(".env에 GMS_KEY가 없습니다.")
        # Windows 인증서 목록이 오래된 PC에서도 연결되게 certifi 인증서를 쓴다 (data/scripts/common/gms.py와 같은 방법)
        ctx = ssl.create_default_context(cafile=certifi.where())
        _client = OpenAI(
            api_key=key,
            base_url=env("GMS_BASE_URL", DEFAULT_BASE_URL),
            http_client=DefaultHttpxClient(verify=ctx),
        )
    return _client


def chat_json(system: str, user: str, model: str | None = None) -> tuple[dict, dict]:
    """지시서(system) + 주문서(user)를 보내고 JSON 답을 받는다. tool calling 없이 1회 호출.

    돌려주는 것: (AI 답 dict, 사용량 dict) — 사용량은 OVENOTE-39 비용 기록에 쓴다.
    """
    model = model or env("ANALYSIS_MODEL", DEFAULT_MODEL)
    try:
        res = get_client().chat.completions.create(
            model=model,
            temperature=0.2,  # 낮을수록 같은 기록에 비슷한 답이 나온다
            response_format={"type": "json_object"},  # JSON으로만 답하게 강제
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        )
    except Exception as e:  # 네트워크·키·크레딧 문제 모두 여기로
        raise LLMError(f"GMS 호출 실패: {e}") from e

    try:
        data = json.loads(res.choices[0].message.content)
    except (TypeError, ValueError) as e:
        raise LLMError("AI 답이 JSON이 아닙니다.") from e

    usage = {
        "model": model,
        "input_tokens": res.usage.prompt_tokens if res.usage else 0,
        "output_tokens": res.usage.completion_tokens if res.usage else 0,
    }
    return data, usage


def embed(text: str) -> list[float]:
    """글을 '뜻 좌표'(숫자 1,536개)로 바꾼다. RAG 검색어용. 아주 싸지만 GMS 크레딧을 쓴다."""
    try:
        res = get_client().embeddings.create(model=env("GMS_EMBED_MODEL", DEFAULT_EMBED_MODEL), input=[text])
    except Exception as e:
        raise LLMError(f"GMS 임베딩 실패: {e}") from e
    return res.data[0].embedding
