"""저장한 챗봇 대화 요약 (OVENOTE-161).

챗봇 화면을 나가면 대화가 초기화된다. 사용자가 '저장'을 누르면 대화를 AI로 2~3문장 요약해
ChatSession.summary에 남기고, 대시보드에 보여 준다.
- GMS 1회(실패하면 1회 재시도) → 그래도 실패하면 SummaryFailed (저장 안 함, 502)
- LLM_MOCK이면 GMS를 부르지 않고 첫 질문으로 테스트 요약을 만든다(크레딧 0)
"""
import logging

from django.conf import settings

from .chat import make_title

logger = logging.getLogger(__name__)

SUMMARY_MAX_LENGTH = 300       # 저장할 요약 최대 글자 수
SUMMARY_TITLE_MAX = 40         # 저장할 주제 최대 글자 수 (ChatSession.title은 100자)
SUMMARY_MAX_MESSAGES = 30      # 긴 대화는 마지막 30개만 보낸다 (크레딧)
SUMMARY_MESSAGE_CHARS = 400    # 메시지 1개에서 보낼 최대 글자 수


class SummaryFailed(Exception):
    """요약 호출(재시도 포함)이 실패했거나 답 모양이 잘못됐을 때."""


def _clip(text: str, limit: int) -> str:
    text = ' '.join(str(text).split())
    return text if len(text) <= limit else f'{text[:limit - 1]}…'


def build_summary_input(messages) -> str:
    """AI에게 보낼 [대화]. messages는 오래된 순 ChatMessage 목록."""
    lines = ['[대화]']
    for message in messages[-SUMMARY_MAX_MESSAGES:]:
        who = '나' if message.role == 'user' else '몽실이'
        lines.append(f'{who}: {_clip(message.content, SUMMARY_MESSAGE_CHARS)}')
    return '\n'.join(lines)


def parse_summary(data) -> dict:
    """AI 답 검사. summary는 꼭 있어야 하고, title은 없으면 빈 문자열."""
    if not isinstance(data, dict) or not isinstance(data.get('summary'), str) or not data['summary'].strip():
        raise ValueError('summary가 비어 있습니다.')
    title = data.get('title') if isinstance(data.get('title'), str) else ''
    return {'summary': _clip(data['summary'], SUMMARY_MAX_LENGTH), 'title': _clip(title, SUMMARY_TITLE_MAX)}


def _mock_summary(messages) -> dict:
    first = next((m.content for m in messages if m.role == 'user'), '')
    return {
        'summary': f'[테스트 요약] "{make_title(first)}"에 대해 몽실이와 {len(messages)}개의 말을 주고받았어요. '
                   '실제 AI 요약이 아니에요.',
        'title': make_title(first)[:SUMMARY_TITLE_MAX],
    }


def summarize_session(session, messages) -> dict:
    """{summary, title}. messages는 오래된 순, 1개 이상."""
    if settings.LLM_MOCK:
        return _mock_summary(messages)

    from .services.llm import LLMError, chat_json
    from .services.prompts import CHAT_SUMMARY_SYSTEM

    user_input = build_summary_input(messages)
    last_error = None
    for _ in range(2):
        try:
            data, _usage = chat_json(CHAT_SUMMARY_SYSTEM, user_input, feature='summary', account=session.user)
            return parse_summary(data)
        except (LLMError, ValueError) as e:
            last_error = e
            logger.warning('대화 요약 실패(session=%s): %s', session.pk, e)
    raise SummaryFailed(str(last_error)) from last_error
