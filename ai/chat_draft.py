"""챗봇 대화 → 다음 기록 초안 값 제안 (OVENOTE-164).

몽실이와 이야기하다 '이 대화로 기록하기'를 누르면, 대화에서 정한 바꿀 값(굽기 온도·시간·휴지·재료 양)을
기준 버전(기록할 페이지의 최근 버전)과 나란히 놓고 제안한다. 화면은 제안을 보여 주기만 하고,
사용자가 눌러야 입력칸에 들어간다(AI가 숫자를 잘못 뽑아도 기록이 바로 틀어지지 않게).
- 대화에 없는 값은 만들지 않는다(지시서 + 서버 검사). 범위 밖·모양이 틀린 제안은 버린다
- GMS 1회(실패하면 1회 재시도) → 그래도 실패하면 DraftFailed (502)
- LLM_MOCK이면 GMS를 부르지 않고 기준 버전으로 테스트 제안을 만든다(크레딧 0)
"""
import logging

from django.conf import settings

from bakings.models import Version

from .chat_summary import SUMMARY_MAX_MESSAGES, SUMMARY_MESSAGE_CHARS, _clip

logger = logging.getLogger(__name__)

DRAFT_MAX_SUGGESTIONS = 10   # 화면에 늘어놓을 최대 제안 수
DRAFT_REASON_MAX = 80        # 제안 이유 최대 글자 수

# 굽기 칸: (이름, 단위, 최솟값, 최댓값) — bakings.serializers.BakeSerializer와 같은 범위
BAKE_FIELDS = {
    'ovenTemp': ('굽기 온도', '℃', 1, 300),
    'bakeMinutes': ('굽기 시간', '분', 1, 600),
    'restMinutes': ('휴지 시간', '분', 0, 1440),
}
REST_TYPES = [choice for choice, _ in Version.RestType.choices]
INGREDIENT_NAME_MAX = 50
INGREDIENT_UNIT_MAX = 10
INGREDIENT_AMOUNT_MAX = 100000


class DraftFailed(Exception):
    """제안 호출(재시도 포함)이 실패했거나 답 모양이 잘못됐을 때."""


def _number(value):
    """'165', 165.0 → 165 / 소수는 둘째 자리까지. 숫자가 아니면 None"""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float('inf'), float('-inf')):
        return None
    return int(number) if number == int(number) else round(number, 2)


def _base_values(version):
    """기준 버전의 굽기·재료. 기준이 없으면 빈 값"""
    if version is None:
        return {'bake': {}, 'ingredients': {}}
    bake = {'ovenTemp': version.oven_temp, 'bakeMinutes': version.bake_minutes,
            'restMinutes': version.rest_minutes, 'restType': version.rest_type or None}
    ingredients = {}
    for item in version.ingredients or []:
        name = str(item.get('name', '')).strip()
        if name and name not in ingredients:
            ingredients[name] = {'amount': _number(item.get('amount')), 'unit': item.get('unit') or ''}
    return {'bake': bake, 'ingredients': ingredients}


def build_draft_input(messages, version) -> str:
    """AI에게 보낼 [지금 기록] + [대화]. messages는 오래된 순."""
    lines = ['[지금 기록]']
    if version is None:
        lines.append('없음 (첫 기록)')
    else:
        lines.append(f'ver.{version.version_no}')
        rest = f'{version.rest_type or "휴지"} {version.rest_minutes}분' if version.rest_minutes is not None else '없음'
        lines.append(f'굽기: 설정 {version.oven_temp}℃ · {version.bake_minutes}분 · 휴지 {rest}')
        ingredients = [
            f'{i.get("name")} {_number(i.get("amount")) if i.get("amount") is not None else ""}{i.get("unit") or ""}'.strip()
            for i in version.ingredients or [] if i.get('name')
        ]
        lines.append('재료: ' + (', '.join(ingredients) if ingredients else '없음'))
    lines += ['', '[대화]']
    for message in messages[-SUMMARY_MAX_MESSAGES:]:
        who = '나' if message.role == 'user' else '몽실이'
        lines.append(f'{who}: {_clip(message.content, SUMMARY_MESSAGE_CHARS)}')
    return '\n'.join(lines)


def _reason(item) -> str:
    reason = item.get('reason') if isinstance(item, dict) else ''
    return _clip(reason, DRAFT_REASON_MAX) if isinstance(reason, str) and reason.strip() else ''


def parse_draft(data, version=None) -> list[dict]:
    """AI 답 → 화면에 보여 줄 제안 목록. 전체 모양이 틀리면 ValueError, 항목 하나가 틀리면 그 항목만 버린다.

    AI 답: {"bake": {"ovenTemp": {"value": 165, "reason": "…"}, "restType": {"value": "휴지", …}},
            "ingredients": [{"name": "버터", "amount": 90, "unit": "g", "reason": "…"}]}
    """
    if not isinstance(data, dict):
        raise ValueError('JSON 객체가 아닙니다.')
    bake = {} if data.get('bake') is None else data['bake']  # 빈 칸은 빼도 된다. 모양이 틀리면 ValueError
    ingredients = [] if data.get('ingredients') is None else data['ingredients']
    if not isinstance(bake, dict) or not isinstance(ingredients, list):
        raise ValueError('bake·ingredients 모양이 틀렸습니다.')

    base = _base_values(version)
    suggestions = []

    for field, (label, unit, low, high) in BAKE_FIELDS.items():
        item = bake.get(field)
        value = _number(item.get('value')) if isinstance(item, dict) else None
        if not isinstance(value, int) or not low <= value <= high:
            continue
        before = base['bake'].get(field)
        if before == value:
            continue
        suggestions.append({'kind': 'bake', 'field': field, 'label': label, 'unit': unit,
                            'before': before, 'after': value, 'reason': _reason(item)})

    item = bake.get('restType')
    rest_type = item.get('value') if isinstance(item, dict) else None
    if rest_type in REST_TYPES and rest_type != base['bake'].get('restType'):
        suggestions.append({'kind': 'bake', 'field': 'restType', 'label': '휴지 종류', 'unit': '',
                            'before': base['bake'].get('restType'), 'after': rest_type, 'reason': _reason(item)})

    seen = set()
    for item in ingredients:
        if not isinstance(item, dict) or not isinstance(item.get('name'), str):
            continue
        name = item['name'].strip()
        amount = _number(item.get('amount'))
        unit = item.get('unit') if isinstance(item.get('unit'), str) else ''
        unit = unit.strip()
        if (not name or len(name) > INGREDIENT_NAME_MAX or name in seen or amount is None
                or not 0 <= amount <= INGREDIENT_AMOUNT_MAX or len(unit) > INGREDIENT_UNIT_MAX):
            continue
        before = base['ingredients'].get(name)
        if before and not unit:
            unit = before['unit']  # "버터 90으로"처럼 단위를 빼먹으면 지금 단위를 그대로
        if before and before['amount'] == amount and before['unit'] == unit:
            continue
        seen.add(name)
        suggestions.append({'kind': 'ingredient', 'field': name, 'label': name, 'unit': unit,
                            'before': before['amount'] if before else None, 'beforeUnit': before['unit'] if before else '',
                            'after': amount, 'reason': _reason(item)})

    for s in suggestions:
        s.setdefault('beforeUnit', s['unit'])
    return suggestions[:DRAFT_MAX_SUGGESTIONS]


def _mock_draft(version) -> dict:
    """LLM_MOCK: 기준 버전에서 온도 −10℃, 휴지 +30분, 첫 재료 −10%. 기준이 없으면 170℃ · 12분"""
    if version is None:
        return {'bake': {'ovenTemp': {'value': 170, 'reason': '[테스트 제안] 실제 AI 제안이 아니에요.'},
                         'bakeMinutes': {'value': 12, 'reason': '[테스트 제안] 실제 AI 제안이 아니에요.'}}}
    data = {
        'bake': {
            'ovenTemp': {'value': max(1, version.oven_temp - 10), 'reason': '[테스트 제안] 온도를 조금 낮춰 봐요.'},
            'restMinutes': {'value': min(1440, (version.rest_minutes or 0) + 30),
                            'reason': '[테스트 제안] 휴지를 30분 더 해 봐요.'},
        },
        'ingredients': [],
    }
    if not version.rest_type:
        data['bake']['restType'] = {'value': '휴지', 'reason': '[테스트 제안] 냉장 휴지예요.'}
    first = next((i for i in version.ingredients or [] if i.get('name') and _number(i.get('amount'))), None)
    if first:
        data['ingredients'].append({'name': first['name'], 'amount': round(_number(first['amount']) * 0.9, 1),
                                    'unit': first.get('unit') or '', 'reason': '[테스트 제안] 10% 줄여 봐요.'})
    return data


def suggest_draft(session, messages, version) -> list[dict]:
    """제안 목록. messages는 오래된 순, 1개 이상. version은 기준 버전(없으면 None)"""
    if settings.LLM_MOCK:
        return parse_draft(_mock_draft(version), version)

    from .services.llm import LLMError, chat_json
    from .services.prompts import CHAT_DRAFT_SYSTEM

    user_input = build_draft_input(messages, version)
    last_error = None
    for _ in range(2):
        try:
            data, _usage = chat_json(CHAT_DRAFT_SYSTEM, user_input, feature='draft', account=session.user)
            return parse_draft(data, version)
        except (LLMError, ValueError) as e:
            last_error = e
            logger.warning('기록 초안 제안 실패(session=%s): %s', session.pk, e)
    raise DraftFailed(str(last_error)) from last_error
