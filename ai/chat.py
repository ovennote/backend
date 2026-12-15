"""베이킹 챗봇 답변 만들기 (OVENOTE-108, API 명세 14장 · AI 설계안 4장).

흐름: ① 컨텍스트(오븐 메모 · 보고 있는 내 버전 · 최근 대화) → GMS 스트리밍 호출 → 글 조각(delta)을 바로 넘긴다.
- 남의 글은 보지 않는다: 버전 정보는 대화를 만든 사람의 버전일 때만 넣는다.
- 도구 호출(지식 검색 · 내 지난 기록 조회)은 아직 없다 → sources · usedTools는 빈 목록.
- LLM_MOCK이 켜져 있으면 GMS를 부르지 않고 고정 답을 조각내서 흘려보낸다(화면 개발·E2E용, 크레딧 0).
"""
import json
import logging
import time
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import ChatMessage

logger = logging.getLogger(__name__)

CHAT_PROMPT_VERSION = 'chat-v1'
HISTORY_TURNS = 6          # 최근 대화 6턴(질문+답 6쌍)만 넣는다. 오래된 대화는 토큰만 먹는다
MAX_TOKENS = 500           # 답 길이 상한 (AI 설계안 4장)
TITLE_LENGTH = 40          # 대화 목록 제목 = 첫 질문 앞부분
MOCK_DELAY = 0.03          # 목 답 조각 사이 간격(초). 화면에서 글자가 흘러나오는 모습을 확인하려고

CHAT_SYSTEM = """
[역할]
너는 홈베이킹을 함께하는 베이킹 도우미 '몽실이'야. 사용자가 만드는 중에 묻는 것과 다음 실험의 방향을 함께 고민해.
초보자도 바로 따라 할 수 있게 쉬운 존댓말(~요, ~세요)로 답해.

[참고할 수 있는 것]
- [오븐 메모]: 이 사용자 오븐의 종류와 실제 온도 차이. +10이면 표기보다 10℃ 더 뜨겁다는 뜻
- [지금 보고 있는 기록]: 사용자가 기록 화면에서 대화를 열었을 때만 있는, 사용자 본인의 버전 기록
- 이 대화에서 앞서 나눈 말

[규칙]
1. 위에 없는 사용자 기록(재료, 온도, 지난 버전 결과)은 지어내지 마. 모르면 물어봐.
2. 온도를 말할 때는 [오븐 메모]의 온도 차이를 생각해서, 사용자가 오븐에 직접 맞출 설정 온도로 말해.
3. 다른 사람의 레시피나 기록은 볼 수 없어. 그런 질문에는 볼 수 없다고 말해.
4. 바꿀 것을 제안할 때는 한 번에 1~2가지만, 가능하면 숫자로 말해. 예: "굽기 온도 170℃ → 160℃"
5. 위험한 일(오븐 안에 손 넣기, 뜨거운 팬 맨손으로 잡기 등)은 권하지 마.
6. 답은 짧게, 5문장 이내로 써. 목록이 필요하면 '- '로 시작하는 줄을 써.
""".strip()

BAKING_NOW_RULE = """
[지금 굽는 중]
사용자가 지금 이 기록대로 만들고 있어. 3문장 이내로, 지금 당장 할 행동을 먼저, 수치로 답해.
""".strip()


class ChatFailed(Exception):
    """GMS 호출이 실패했거나 빈 답이 왔을 때. 질문과 답을 저장하지 않는다."""


def day_start(now=None):
    """오늘 0시(서버 시간대 = KST)."""
    local = timezone.localtime(now or timezone.now())
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


def used_today(user) -> int:
    """오늘 받은 답 수 = 1일 메시지 제한에 세는 수. 실패한 요청은 답이 저장되지 않아 세지 않는다."""
    return ChatMessage.objects.filter(
        session__user=user, role=ChatMessage.Role.ASSISTANT, created_at__gte=day_start(),
    ).count()


def reset_at():
    """제한이 풀리는 시각(내일 0시)."""
    return day_start() + timedelta(days=1)


def make_title(content: str) -> str:
    text = ' '.join(content.split())
    return text if len(text) <= TITLE_LENGTH else f'{text[:TITLE_LENGTH]}…'


def own_version(session):
    """대화에 넣을 버전. 대화를 만든 사람의 버전일 때만 (버전 주인이 바뀔 일은 없지만 한 번 더 막는다)."""
    version = session.version
    if version is None or version.page.user_id != session.user_id:
        return None
    return version


def oven_lines(user) -> str:
    oven = getattr(user, 'oven', None)
    if oven is None:
        return '오븐 메모 없음'
    lines = [f'오븐 종류: {oven.oven_type or "모름"}', f'온도 차이: {oven.temp_offset:+d}℃ (표기 대비 실제)']
    if oven.memo.strip():
        lines.append(f'메모: {oven.memo.strip()}')
    return '\n'.join(lines)


def build_context(session) -> str:
    """① 컨텍스트 로드: 대화 앞에 한 번 넣는 시스템 메시지 본문."""
    from .services.analysis import build_version_info  # 분석과 같은 모양으로 버전을 글로 만든다

    parts = [f'[오븐 메모]\n{oven_lines(session.user)}']
    version = own_version(session)
    if version is not None:
        parts.append(
            f'[지금 보고 있는 기록]\n{version.page.title} ver.{version.version_no}\n{build_version_info(version)}'
        )
        parts.append(BAKING_NOW_RULE)
    return '\n\n'.join(parts)


def recent_history(session) -> list[dict]:
    """최근 6턴. 시간 순서대로 돌려준다."""
    messages = list(session.messages.order_by('-created_at', '-id')[:HISTORY_TURNS * 2])
    return [{'role': m.role, 'content': m.content} for m in reversed(messages)]


def build_messages(session, content: str) -> list[dict]:
    return [
        {'role': 'system', 'content': CHAT_SYSTEM},
        {'role': 'system', 'content': build_context(session)},
        *recent_history(session),
        {'role': 'user', 'content': content},
    ]


def _mock_stream(session, content):
    """LLM_MOCK 답. 실제 답처럼 몇 조각으로 나눠 보낸다."""
    version = own_version(session)
    about = f' {version.page.title} ver.{version.version_no} 기록을 보고 있어요.' if version else ''
    text = f'[테스트 응답] "{make_title(content)}"에 대한 예시 답이에요.{about} 실제 AI 답이 아니에요.'
    step = 12
    for i in range(0, len(text), step):
        if i:
            time.sleep(MOCK_DELAY)
        yield text[i:i + step]


def _gms_stream(session, content):
    """GMS 스트리밍 호출. 다 받은 뒤 AI 가계부(LlmUsage)에 1줄 적는다."""
    from .services.llm import DEFAULT_MODEL, LLMError, env, get_client
    from .services.usage import record_usage

    model = env('CHAT_MODEL', DEFAULT_MODEL)
    try:
        stream = get_client().chat.completions.create(
            model=model,
            temperature=0.4,
            max_tokens=MAX_TOKENS,
            stream=True,
            stream_options={'include_usage': True},  # 마지막 조각에 토큰 수가 온다
            messages=build_messages(session, content),
        )
        usage = None
        for chunk in stream:
            if chunk.usage:
                usage = chunk.usage
            for choice in chunk.choices or []:
                text = getattr(choice.delta, 'content', None)
                if text:
                    yield text
    except LLMError as e:
        raise ChatFailed(str(e)) from e
    except Exception as e:  # 네트워크·키·크레딧 문제 모두 여기로
        raise ChatFailed(f'GMS 호출 실패: {e}') from e
    # 실패한 호출은 적지 않는다(ERD 14장). 사용자가 중간에 창을 닫으면 여기까지 오지 않는다
    record_usage(
        'chat', model,
        usage.prompt_tokens if usage else 0,
        usage.completion_tokens if usage else 0,
        account=session.user,
    )


def stream_answer(session, content):
    """답 조각을 차례로 돌려준다. 실패하면 ChatFailed."""
    if settings.LLM_MOCK:
        yield from _mock_stream(session, content)
    else:
        yield from _gms_stream(session, content)


def sse(event: str, data: dict) -> str:
    """SSE 한 덩어리. 한 줄 JSON이라 data 줄은 하나다."""
    return f'event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'
