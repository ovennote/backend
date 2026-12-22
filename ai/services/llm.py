"""GMS(SSAFY의 OpenAI 호환 창구) 부르기.

GMS는 OpenAI SDK에서 주소(base_url)만 바꿔서 쓴다. 키와 모델은 .env에서 읽는다.
backend/.env에 없으면 data/.env 값을 쓴다 (DATA_GO_KR_KEY와 같은 방식, config/settings.py).
  GMS_KEY=...            (팀 키, 깃에 올리지 않는다)
  GMS_BASE_URL=...       (기본값 아래)
  GMS_CHAT_MODEL=...     (분석·챗봇·데이터 스크립트가 함께 쓰는 기본 모델, 기본 gpt-4o-mini)
  ANALYSIS_MODEL=...     (실패 분석 모델. 비우면 gpt-6-luna. GMS_CHAT_MODEL은 따르지 않는다, v9.6)
  CHAT_MODEL=...         (챗봇만 다른 모델로 바꿀 때. 비우면 GMS_CHAT_MODEL)
  GMS_EMBED_MODEL=...    (기본 text-embedding-3-small, 벡터DB 만들 때와 같아야 한다)
"""
import json
import os
import ssl

import certifi
from django.conf import settings
from dotenv import dotenv_values
from openai import DefaultHttpxClient, OpenAI

from .usage import record_usage

DEFAULT_BASE_URL = "https://gms.ssafy.io/gmsapi/api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_EMBED_MODEL = "text-embedding-3-small"
# 실패 분석 기본 모델 (v9.6). 12/22 시험에서 gpt-4o-mini가 틀린 6개(시폰·바스크·타르트·깜빠뉴·되묻기 2)를
# 같은 주문서로 모두 맞혔고 비용은 비슷했다. 서버 .env의 GMS_CHAT_MODEL=gpt-4o-mini에 덮이지 않게 따로 둔다.
ANALYSIS_DEFAULT_MODEL = "gpt-6-luna"
NO_TEMPERATURE_MODELS = {"gpt-6-luna"}  # temperature를 보내면 400 오류가 난다 (기본값만 받는 모델)

_client = None


class LLMError(Exception):
    """GMS 호출이 실패했거나 답이 JSON이 아닐 때."""


def chat_model(name: str) -> str:
    """분석(ANALYSIS_MODEL)·챗봇(CHAT_MODEL) 모델. 비어 있으면 .env.example의 GMS_CHAT_MODEL → 기본값.
    예전에는 GMS_CHAT_MODEL을 데이터 스크립트만 읽어서, .env에서 바꿔도 서버에는 안 먹었다."""
    return env(name) or env("GMS_CHAT_MODEL", DEFAULT_MODEL)


def analysis_model() -> str:
    """실패 분석 모델: ANALYSIS_MODEL → 없으면 gpt-6-luna (v9.6)."""
    return env("ANALYSIS_MODEL") or ANALYSIS_DEFAULT_MODEL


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


def chat_json(
    system: str, user: str, model: str | None = None, *, feature: str = "analysis", account=None,
    images: list[str] | None = None,
) -> tuple[dict, dict]:
    """지시서(system) + 주문서(user)를 보내고 JSON 답을 받는다. tool calling 없이 1회 호출.

    돌려주는 것: (AI 답 dict, 사용량 dict)
    답을 받을 때마다 AI 가계부(LlmUsage)에 1줄 적는다 (OVENOTE-39).
      feature = 무슨 일로 불렀나, account = 누가 썼나 (user는 '주문서 글'이라 이름을 다르게 지었다)
      images = 글자로 바꾼 사진 목록(photos.py). 없으면 글만 보낸다 (OVENOTE-94)
    """
    model = model or chat_model("ANALYSIS_MODEL")
    content = user
    if images:  # 사진이 있으면 [글, 사진, 사진] 순서로 묶어서 보낸다. low = 저화질이라 크레딧이 덜 든다
        content = [{"type": "text", "text": user}]
        content += [{"type": "image_url", "image_url": {"url": url, "detail": "low"}} for url in images]
    try:
        res = get_client().chat.completions.create(
            model=model,
            **({} if model in NO_TEMPERATURE_MODELS else {"temperature": 0.2}),  # 낮을수록 같은 기록에 비슷한 답이 나온다
            response_format={"type": "json_object"},  # JSON으로만 답하게 강제
            messages=[{"role": "system", "content": system}, {"role": "user", "content": content}],
        )
    except Exception as e:  # 네트워크·키·크레딧 문제 모두 여기로
        raise LLMError(f"GMS 호출 실패: {e}") from e

    usage = {
        "model": model,
        "input_tokens": res.usage.prompt_tokens if res.usage else 0,
        "output_tokens": res.usage.completion_tokens if res.usage else 0,
    }
    try:
        data = json.loads(res.choices[0].message.content)
    except (TypeError, ValueError, IndexError) as e:
        record_usage(feature, **usage, account=account)  # 답이 엉망이어도 크레딧은 나갔으니 적는다
        raise LLMError("AI 답이 JSON이 아닙니다.") from e

    if feature == "analysis" and isinstance(data, dict) and data.get("type") == "question":
        feature = "question"  # 분석하려다 되물은 것은 따로 센다
    record_usage(feature, **usage, account=account)
    return data, usage


def embed(text: str, *, account=None) -> list[float]:
    """글을 '뜻 좌표'(숫자 1,536개)로 바꾼다. RAG 검색어용. 아주 싸지만 GMS 크레딧을 쓴다."""
    model = env("GMS_EMBED_MODEL", DEFAULT_EMBED_MODEL)
    try:
        res = get_client().embeddings.create(model=model, input=[text])
    except Exception as e:
        raise LLMError(f"GMS 임베딩 실패: {e}") from e
    record_usage("embed", model, res.usage.prompt_tokens if res.usage else 0, 0, account=account)
    return res.data[0].embedding


def chat_stream(messages: list[dict], *, model: str | None = None, tools: list | None = None,
                tool_choice: str = "auto", max_tokens: int = 500, temperature: float = 0.4, account=None):
    """챗봇용 스트리밍 호출 1회 (OVENOTE-106). 답을 글자 조각으로 바로바로 넘긴다.

    tools를 주면 AI가 글 대신 "이 도구를 써 줘"(tool_calls)라고 답할 수 있다.
    → 도구가 필요 없는 질문은 이 호출 1번으로 끝난다(먼저 묻고 다시 부르는 것보다 크레딧이 덜 든다).

    내보내는 것(차례로):
      ("delta", "글 조각")                                    여러 번
      ("tool_calls", [{"id", "name", "arguments"}, ...])        AI가 도구를 골랐을 때 마지막에 1번
    다 받으면 AI 가계부(LlmUsage)에 feature=chat으로 1줄 적는다.
    """
    model = model or chat_model("CHAT_MODEL")
    options = {"tools": tools, "tool_choice": tool_choice} if tools else {}
    try:
        stream = get_client().chat.completions.create(
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            stream_options={"include_usage": True},  # 마지막 조각에 토큰 수가 온다
            messages=messages,
            **options,
        )
        usage, calls = None, {}
        for chunk in stream:
            if chunk.usage:
                usage = chunk.usage
            for choice in chunk.choices or []:
                delta = choice.delta
                if getattr(delta, "content", None):
                    yield "delta", delta.content
                # 도구 부탁도 조각으로 온다: 같은 index끼리 이름·인자 글자를 이어 붙인다
                for part in getattr(delta, "tool_calls", None) or []:
                    call = calls.setdefault(part.index, {"id": "", "name": "", "arguments": ""})
                    call["id"] = part.id or call["id"]
                    if part.function is not None:
                        call["name"] += part.function.name or ""
                        call["arguments"] += part.function.arguments or ""
    except Exception as e:  # 네트워크·키·크레딧 문제 모두 여기로
        raise LLMError(f"GMS 호출 실패: {e}") from e
    # 사용자가 중간에 창을 닫으면 여기까지 오지 않는다 (토큰 수는 맨 마지막 조각에 와서 알 수 없다)
    record_usage("chat", model, usage.prompt_tokens if usage else 0, usage.completion_tokens if usage else 0,
                 account=account)
    if calls:
        yield "tool_calls", [calls[i] for i in sorted(calls)]
