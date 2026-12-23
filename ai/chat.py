"""베이킹 챗봇 답변 만들기 (OVENOTE-108, API 명세 14장 · AI 설계안 4장).

흐름: ① 컨텍스트(오븐 메모 · 베이커 정보 · 보고 있는 내 버전 · 최근 대화) → GMS 스트리밍 호출 → 글 조각(delta)을 바로 넘긴다.
- 남의 글은 보지 않는다: 버전 정보는 대화를 만든 사람의 버전일 때만 넣는다.
- 도구 호출(OVENOTE-106): AI가 고르면 지식 검색 · 내 지난 기록 · 날씨 도구를 쓰고(최대 2라운드), 쓴 도구와 찾은 자료를 남긴다.
- LLM_MOCK이 켜져 있으면 GMS를 부르지 않고 고정 답을 조각내서 흘려보낸다(화면 개발·E2E용, 크레딧 0).
"""
import json
import logging
import time
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import ChatMessage
from .services.prompts import BAKING_GLOSSARY, CHAT_TOOLS_RULE

logger = logging.getLogger(__name__)

CHAT_PROMPT_VERSION = 'chat-v2'  # v2: 취향 설문에 답한 회원에게 [베이커 정보] 칸과 말투·관심 분야 규칙
HISTORY_TURNS = 6          # 최근 대화 6턴(질문+답 6쌍)만 넣는다. 오래된 대화는 토큰만 먹는다
MAX_TOKENS = 500           # 답 길이 상한 (AI 설계안 4장)
TITLE_LENGTH = 40          # 대화 목록 제목 = 첫 질문 앞부분
MOCK_DELAY = 0.03          # 목 답 조각 사이 간격(초). 화면에서 글자가 흘러나오는 모습을 확인하려고
MAX_TOOL_ROUNDS = 2        # 도구를 쓰고 다시 묻는 횟수 상한. 넘으면 도구 없이 답하게 한다(크레딧·시간 보호)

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

# 취향 설문(BakingProfile)에 답한 회원에게만 쓰는 규칙. 질문 바로 앞에 넣는다(앞쪽 [베이커 정보] 칸에 두니 잘 안 지켜졌다).
# CHAT_SYSTEM에 넣지 않은 이유: 답하지 않은 회원이 받는 지시서를 글자 하나까지 그대로 두려고
_TONE_EASY = """
- 이 사용자는 베이킹이 아직 익숙하지 않아. 전문 용어를 쓰면 바로 뒤 괄호에 쉬운 말로 풀어 써. 예: "마카로나주(반죽을 눌러 섞어 윤기를 내는 단계)"
- 바꿀 것은 가장 먼저 해 볼 것 딱 1가지만 말해. 원인이 여러 개여도 목록으로 늘어놓지 말고, 나머지는 "그래도 안 되면 다시 물어봐 주세요."로 끝내.
""".strip()
_TONE_SKILLED = """
- 이 사용자는 베이킹이 익숙해. 전문 용어를 풀지 말고 그대로 써. 인사말과 당연한 설명은 빼고 3문장 이내로 답해.
- 온도·시간·양은 수치로 말해. 근거 없는 숫자를 새로 만들지는 마. 바꿀 것은 가능성이 높은 순서로 1~2가지만 말해.
""".strip()
EXPERIENCE_TONE = {'first': _TONE_EASY, 'some': _TONE_EASY, 'regular': _TONE_SKILLED, 'confident': _TONE_SKILLED}
TONE_LIMIT = '- 경험에 따라 바꾸는 것은 설명 방식뿐이야. 방법과 수치는 바꾸지 마. 실패 증상 이름은 그대로 써. 한국어로만 쓰고 외국 글자를 섞지 마.'
INTEREST_RULE = """
- [베이커 정보]의 관심 베이킹은 "뭐 구워 볼까?"처럼 메뉴가 정해지지 않은 열린 질문에서만 참고해.
  사용자가 묻는 메뉴를 관심 베이킹으로 바꾸지 말고, 다른 질문의 답에는 관심 베이킹 이야기를 꺼내지 마.
""".strip()


class ChatTrace:
    """답 하나를 만드는 동안 쓴 도구와 찾은 자료 (SSE meta의 usedTools · sources, ChatMessage에 저장)."""

    def __init__(self):
        self.used_tools = []
        self.sources = []
        self.focus = ''  # 사용자 질문. 출처 칩의 '핵심 한 줄'을 고를 때 쓴다

    def add(self, name, result):
        from .serializers import _source_snippet

        if name not in self.used_tools:
            self.used_tools.append(name)
        for doc in result.get('documents') or []:
            if any(s['id'] == doc['id'] for s in self.sources):
                continue
            self.sources.append({'id': doc['id'], 'title': doc['title'],
                                 'snippet': _source_snippet(doc.get('text', ''), self.focus)})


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


def baker_lines(user) -> str:
    """취향 설문에서 답한 것만 적는다. 둘 다 비었으면 ''(칸을 뺀다). 닉네임·이메일은 넣지 않는다."""
    profile = getattr(user, 'baking', None)
    if profile is None:
        return ''
    lines = []
    if profile.experience:
        lines.append(f'베이킹 경험: {profile.get_experience_display()}')
    if profile.interests:
        lines.append(f'관심 베이킹: {", ".join(profile.interests)}')
    return '\n'.join(lines)


def baker_rules(user) -> str:
    """[베이커 정보]를 어떻게 쓸지 알려 주는 규칙. 답한 항목의 규칙만, 둘 다 비었으면 ''."""
    profile = getattr(user, 'baking', None)
    if profile is None:
        return ''
    rules = []
    if profile.experience in EXPERIENCE_TONE:
        rules += [EXPERIENCE_TONE[profile.experience], TONE_LIMIT]
    if profile.interests:
        rules.append(INTEREST_RULE)
    return '\n'.join(['[이 사용자에게 답하는 방식]', *rules]) if rules else ''


def build_context(session) -> str:
    """① 컨텍스트 로드: 대화 앞에 한 번 넣는 시스템 메시지 본문."""
    from .services.analysis import build_version_info  # 분석과 같은 모양으로 버전을 글로 만든다

    parts = [f'[오븐 메모]\n{oven_lines(session.user)}']
    baker = baker_lines(session.user)
    if baker:
        parts.append(f'[베이커 정보]\n{baker}')
    version = own_version(session)
    if version is not None:
        parts.append(
            f'[지금 보고 있는 기록]\n{version.page.title} ver.{version.version_no}\n{build_version_info(version)}'
        )
        analysis = analysis_lines(version)
        if analysis:
            parts.append(analysis)
        parts.append(BAKING_NOW_RULE)
    return '\n\n'.join(parts)


ANALYSIS_SOURCE_COUNT = 2  # 분석 참고자료 중 챗봇에 같이 넣을 수. 많으면 토큰만 먹는다


def analysis_lines(version) -> str:
    """이 버전의 저장된 AI 분석 + 분석이 본 참고자료 핵심 한 줄 (챗봇도 분석과 같은 RAG 자료를 보게, GMS 안 씀)."""
    from .serializers import _source_items

    analysis = getattr(version, 'analysis', None)  # 분석 전이면 None
    if analysis is None:
        return ''
    lines = ['[이 기록의 AI 분석]', f'원인: {analysis.cause}']
    lines += [f'개선: {i}' for i in analysis.improvements or []]
    focus = ' '.join([analysis.cause, *[str(i) for i in analysis.improvements or []]])
    for item in _source_items(analysis.sources or [], focus)[:ANALYSIS_SOURCE_COUNT]:
        lines.append(f'참고자료: {item["title"]} · {item["snippet"]}')
    return '\n'.join(lines)


def recent_history(session) -> list[dict]:
    """최근 6턴. 시간 순서대로 돌려준다."""
    messages = list(session.messages.order_by('-created_at', '-id')[:HISTORY_TURNS * 2])
    return [{'role': m.role, 'content': m.content} for m in reversed(messages)]


def build_messages(session, content: str) -> list[dict]:
    rules = baker_rules(session.user)
    return [
        {'role': 'system', 'content': f'{CHAT_SYSTEM}\n\n{CHAT_TOOLS_RULE}\n\n{BAKING_GLOSSARY}'},
        {'role': 'system', 'content': build_context(session)},
        *recent_history(session),
        *([{'role': 'system', 'content': rules}] if rules else []),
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


def _gms_stream(session, content, trace):
    """GMS 스트리밍 호출 + 도구 (OVENOTE-106).

    1) 도구 설명서와 함께 묻는다 → 도구가 필요 없으면 그대로 글이 흘러나오고 끝 (호출 1번)
    2) AI가 도구를 고르면 우리 코드가 실행(run_tool)하고, 결과를 붙여 다시 묻는다
    3) 2라운드를 넘으면 tool_choice=none으로 "이제 도구 없이 답해"라고 한다
    호출마다 AI 가계부(LlmUsage)에 1줄씩 적힌다(chat_stream).
    """
    from .services.chat_tools import TOOLS, run_tool
    from .services.llm import LLMError, chat_stream

    messages = build_messages(session, content)
    trace.focus = content
    try:
        for round_no in range(MAX_TOOL_ROUNDS + 1):
            calls = []
            for kind, value in chat_stream(
                messages, tools=TOOLS, tool_choice='none' if round_no == MAX_TOOL_ROUNDS else 'auto',
                max_tokens=MAX_TOKENS, account=session.user,
            ):
                if kind == 'delta':
                    yield value
                else:
                    calls = value
            if not calls:
                return
            messages.append({'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': c['id'], 'type': 'function', 'function': {'name': c['name'], 'arguments': c['arguments']}}
                for c in calls
            ]})
            for call in calls:
                result = run_tool(call['name'], call['arguments'], session.user)  # 내 기록만 본다(chat_tools.py)
                trace.add(call['name'], result)
                messages.append({'role': 'tool', 'tool_call_id': call['id'],
                                 'content': json.dumps(result, ensure_ascii=False)})
    except LLMError as e:
        raise ChatFailed(str(e)) from e


def stream_answer(session, content, trace=None):
    """답 조각을 차례로 돌려준다. 실패하면 ChatFailed. trace에 쓴 도구와 찾은 자료가 쌓인다."""
    if settings.LLM_MOCK:
        yield from _mock_stream(session, content)
    else:
        yield from _gms_stream(session, content, trace if trace is not None else ChatTrace())


def sse(event: str, data: dict) -> str:
    """SSE 한 덩어리. 한 줄 JSON이라 data 줄은 하나다."""
    return f'event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'
