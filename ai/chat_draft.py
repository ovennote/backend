"""챗봇 대화 → 다음 기록 초안 값 제안 (OVENOTE-164).

몽실이와 이야기하다 '이 대화로 기록하기'를 누르면, 대화에서 정한 바꿀 값(굽기 온도·시간·휴지·재료 양)을
기준 버전(기록할 페이지의 최근 버전)과 나란히 놓고 제안한다. 화면은 제안을 보여 주기만 하고,
사용자가 눌러야 입력칸에 들어간다(AI가 숫자를 잘못 뽑아도 기록이 바로 틀어지지 않게).
- 대화에 없는 값은 만들지 않는다(지시서 + 서버 검사 _in_dialogue). 범위 밖·모양이 틀린 제안은 버린다
- "설탕류 110g → 94g"처럼 합계로 말한 제안은 지금 기록의 설탕 종류별로 나눠서 제안한다(split_by_ratio)
- GMS 1회(실패하면 1회 재시도) → 그래도 실패하면 DraftFailed (502)
- LLM_MOCK이면 GMS를 부르지 않고 기준 버전으로 테스트 제안을 만든다(크레딧 0)
- OVENOTE-202: 대화에 만드는 순서가 나오면 과정(steps)도 고른다. 대화·지금 기록에 없는 단계는 버린다(parse_steps)
"""
import logging
import re

from django.conf import settings

from bakings.models import Version

from .chat_summary import SUMMARY_MAX_MESSAGES, SUMMARY_MESSAGE_CHARS, _clip

logger = logging.getLogger(__name__)

DRAFT_MAX_SUGGESTIONS = 10   # 화면에 늘어놓을 최대 제안 수
DRAFT_REASON_MAX = 80        # 제안 이유 최대 글자 수
DRAFT_MAX_STEPS = 30         # 과정 최대 줄 수 (bakings.serializers.VERSION_MAX_STEPS)
DRAFT_STEP_MAX = 200         # 과정 한 줄 최대 글자 수 (기록 칸은 500자까지지만 대화에서 고른 단계는 짧게)
DRAFT_STEP_GROUNDED = 0.5    # 단계 글자 쌍 중 대화·지금 기록에 있어야 하는 비율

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

# 설탕 종류와, 여러 설탕을 합쳐 부르는 말. 합계를 '설탕' 한 칸에 넣지 않으려고 구분한다
SUGAR_WORDS = ('설탕', '슈가파우더', '슈거파우더', '분당')
SUGAR_GROUP = re.compile(r'설탕\s*류|당류|(?:총|전체|모든)\s*설탕|설탕\s*(?:총량|총합|합계|전체)')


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
        steps = _base_steps(version)
        lines.append('과정: ' + (' / '.join(f'{i}) {step}' for i, step in enumerate(steps, 1)) if steps else '없음'))
    lines += ['', '[대화]']
    for message in messages[-SUMMARY_MAX_MESSAGES:]:
        who = '나' if message.role == 'user' else '몽실이'
        lines.append(f'{who}: {_clip(message.content, SUMMARY_MESSAGE_CHARS)}')
    return '\n'.join(lines)


def _reason(item) -> str:
    reason = item.get('reason') if isinstance(item, dict) else ''
    return _clip(reason, DRAFT_REASON_MAX) if isinstance(reason, str) and reason.strip() else ''


_NUM = r'\d+(?:\.\d+)?'
_NUMS = rf'(?:{_NUM}\s*(?:~|-|→|->|에서|부터)\s*)*{_NUM}'  # "5~10분", "170 → 160℃"처럼 단위를 끝에 한 번만 쓴 것까지
NUMBER_KINDS = [  # (종류, 찾는 모양). 앞에서 찾은 글자는 지우고 다음 종류를 찾는다
    ('temp', re.compile(rf'({_NUMS})\s*(?:℃|°C|도(?!우))')),
    ('hour', re.compile(rf'({_NUMS})\s*시간(?:\s*({_NUM})\s*분|\s*(반))?')),
    ('time', re.compile(rf'({_NUMS})\s*분(?!의)')),
    ('percent', re.compile(rf'({_NUMS})\s*(?:%|퍼센트|프로)')),
    ('amount', re.compile(rf'({_NUMS})\s*(?:kg|g|그램|ml|mL|L|리터|개|큰술|작은술|스푼|컵|꼬집|방울)')),
    ('bare', re.compile(rf'({_NUMS})')),
]
KOREAN_HOURS = {'한': '1', '두': '2', '세': '3', '네': '4'}
REST_WORDS = {'휴지': ('휴지', '냉장', '숙성'), '발효': ('발효',), '건조': ('건조', '말리', '말려')}


def _dialogue_numbers(dialogue: str) -> dict:
    """대화에 나온 숫자를 종류별로 모은다. 예: "165℃로 1시간 반" → temp {165}, time {90}"""
    text = re.sub(r'(한|두|세|네)\s*시간', lambda m: f'{KOREAN_HOURS[m[1]]}시간', dialogue)
    found = {kind: set() for kind, _ in NUMBER_KINDS}
    for kind, pattern in NUMBER_KINDS:
        for match in pattern.finditer(text):
            values = [_number(n) for n in re.findall(_NUM, match[1])]
            if kind == 'hour':  # 기록 칸은 분이라 분으로 바꾼다
                extra = _number(match[2]) if match[2] else 30 if match[3] else 0
                found['time'] |= {_number(v * 60) for v in values} | {_number(values[-1] * 60 + extra)}
            else:
                found[kind] |= set(values)
        text = pattern.sub(' ', text)
    return found


def _in_dialogue(value, before, kind: str, numbers: dict | None) -> bool:
    """제안한 값이 대화에서 나온 값인가. 바꿀 값이 그대로 있거나("165℃로"), 바꾼 폭이 있으면("10℃ 낮춰요") 맞다고 본다.

    왜: 진짜 AI 시험에서 설탕 이야기만 했는데 지시서 예시를 베낀 "굽기 온도 165℃"가 제안에 섞였다.
    numbers가 None이면(대화를 안 준 경우) 검사하지 않는다.
    """
    if numbers is None:
        return True
    said = numbers[kind] | numbers['bare']
    if value in said:
        return True
    if not before:
        return False
    gap = abs(value - before)
    return _number(gap) in said or any(abs(gap * 100 / before - p) <= 1 for p in numbers['percent'])


# 양 바로 뒤에 오면 "바꾼 뒤 값"이 아니라 "바꾸는 폭"이라는 뜻인 말. 예: 20g 줄여요, 10℃ 정도 낮춰요
MOVE = r'\s*(?:정도|쯤|가량|만큼|만|씩)?\s*(?:을|를)?\s*(줄|낮|빼|덜|늘|올|높|더|추가)'


def _after_change(value, before, unit: str, dialogue: str):
    """AI가 바꿀 폭을 바꾼 뒤 값으로 잘못 읽었으면 바꾼 뒤 값으로 고친다. 예: 110g인데 "20g 줄여요" → 20이 아니라 90

    왜: 진짜 AI 시험에서 "설탕류를 총 20g 줄이면"을 "설탕류 20g"으로 뽑아 황설탕 15g, 설탕 5g이 됐다.
    "20g으로"나 "→ 20g"처럼 바꾼 뒤 값이라고 분명히 말한 곳이 있으면 그대로 둔다.
    """
    if not dialogue or not before:
        return value
    start = r'(?:^|[^\d.])'  # 120g의 "20g"를 잘못 찾지 않게
    number = rf'{re.escape(str(value))}\s*{unit}'
    if re.search(rf'(?:→|->|에서)\s*{number}|{start}{number}\s*(?:으로|로|까지)', dialogue):
        return value
    moves = re.findall(start + number + MOVE, dialogue)
    if not moves:
        return value
    return _number(before - value if moves[-1] in ('줄', '낮', '빼', '덜') else before + value)


def _said_amounts(amounts: dict, unit: str, dialogue: str) -> dict:
    """대화에서 재료별로 정한 양. 예: "황설탕 80g → 65g", "설탕: 27g". 여러 번 말했으면 마지막 값"""
    said = {}
    for name, before in amounts.items():
        pattern = rf'(?:^|[^가-힣]){re.escape(name)}\s*(?:은|는|을|를|:)?\s*({_NUM})\s*{unit}(?:\s*(?:→|->|에서)\s*({_NUM})\s*{unit})?'
        for match in re.finditer(pattern, dialogue):
            after = _number(match[2] or match[1])
            if after != before and (match[2] or not re.match(MOVE, dialogue[match.end():])):
                said[name] = after
    return said


def _is_sugar(name: str) -> bool:
    return any(word in name.replace(' ', '') for word in SUGAR_WORDS)


def _base_sugars(base: dict, unit: str) -> dict:
    """지금 기록의 설탕 종류 {이름: 양}. 단위가 다르거나 양을 모르는 것은 더할 수 없어서 뺀다."""
    return {name: item['amount'] for name, item in base.items()
            if _is_sugar(name) and item['amount'] and item['unit'] == unit}


def _is_sugar_total(name: str, amount, unit: str, sugars: dict, dialogue: str) -> bool:
    """이 제안이 설탕 한 가지가 아니라 설탕을 모두 합친 양인가.

    왜: 몽실이가 "설탕류를 110g에서 94g으로"라고 했는데 AI가 이름을 '설탕'으로 적어서,
    황설탕 80g은 그대로이고 설탕만 30g → 94g이 됐다(합계 174g). AI 답만으로는 모르니 대화 문장으로 확인한다.
    양이 나온 문장이 여러 개면 마지막 문장을 믿는다.
    """
    if SUGAR_GROUP.search(name):
        return True
    if not _is_sugar(name) or len(sugars) < 2:
        return False
    total = _number(sum(sugars.values()))
    change = re.compile(rf'(?:^|[^\d.]){re.escape(str(total))}\s*{re.escape(unit)}\s*(?:에서|→|->)\s*'
                        rf'{re.escape(str(amount))}(?:[^\d.]|\.\D|\.?$)')
    for sentence in reversed(re.split(r'(?<=[.!?])\s+|\n', dialogue)):
        numbers = [_number(n) for n in re.findall(r'\d+(?:\.\d+)?', sentence)]
        if amount not in numbers or not _is_sugar(SUGAR_GROUP.sub('설탕', sentence)):
            continue
        # "설탕을 110g에서 94g으로"(바꾸기 전 양이 합계와 같다), "황설탕과 설탕을 합쳐 94g"
        if change.search(sentence) or re.search(r'합(?:쳐|해|친|한|계)', sentence):
            return True
        sentence = re.sub(r'\([^)]*\)', '', sentence)  # "설탕류 110g(황설탕 80g + 설탕 30g)"의 괄호는 설명일 뿐이다
        # "설탕류를 94g으로". 같은 문장에 설탕 종류를 따로 적었으면 그 재료의 양일 수 있어 합계로 보지 않는다
        return bool(SUGAR_GROUP.search(sentence)) and not _is_sugar(SUGAR_GROUP.sub('', sentence))
    return False


def split_by_ratio(total, amounts: dict) -> dict:
    """합계를 지금 비율대로 나눈다. 예: 94, {'황설탕': 80, '설탕': 30} → {'황설탕': 68, '설탕': 26}

    반올림해도 더하면 꼭 합계가 되게, 버린 소수가 큰 재료부터 남은 양을 1씩(소수 기록이면 0.1씩) 더 준다.
    """
    scale = 1 if all(isinstance(v, int) for v in [total, *amounts.values()]) else 10
    target, base_total = round(total * scale), sum(amounts.values())
    exact = {name: target * amount / base_total for name, amount in amounts.items()}
    parts = {name: int(value) for name, value in exact.items()}
    by_rest = sorted(exact, key=lambda name: exact[name] - parts[name], reverse=True)
    for name in by_rest[:target - sum(parts.values())]:
        parts[name] += 1
    return {name: _number(value / scale) for name, value in parts.items()}


def _split_sugar_items(items: list, base: dict, dialogue: str, numbers: dict | None = None) -> list:
    """AI가 고른 재료 중 설탕 합계를 설탕 종류별 제안으로 바꾼다. 나머지는 그대로 둔다."""
    totals, others = [], []
    for item in items:
        name = item.get('name') if isinstance(item, dict) else None
        amount = _number(item.get('amount')) if isinstance(name, str) else None
        if amount is None or not 0 <= amount <= INGREDIENT_AMOUNT_MAX or name.strip() in base and not _is_sugar(name):
            others.append(item)
            continue
        unit = item.get('unit').strip() if isinstance(item.get('unit'), str) else ''
        unit = unit or 'g'
        sugars = _base_sugars(base, unit)
        if _is_sugar_total(name.strip(), amount, unit, sugars, dialogue):
            totals.append((item, amount, unit, sugars))
        else:
            others.append(item)

    # 설탕 종류를 따로 정한 제안이 있으면 그쪽이 더 정확하다. 나눌 설탕이 기록에 없으면 합계는 버린다
    named = any(isinstance(i, dict) and isinstance(i.get('name'), str) and _is_sugar(i['name']) for i in others)
    if not totals or named or not totals[0][3]:
        return others
    item, amount, unit, sugars = totals[0]
    amount = _after_change(amount, sum(sugars.values()), re.escape(unit), dialogue)
    if not _in_dialogue(amount, sum(sugars.values()), 'amount', numbers):
        return others
    note = f'설탕 합계 {_number(sum(sugars.values()))}{unit} → {amount}{unit}'
    reason = f'{note}. {_reason(item)}'.strip() if len(sugars) > 1 else _reason(item)
    # 몽실이가 종류별 양까지 말했고 합계도 맞으면 그 값을 쓴다. 아니면 지금 비율대로 나눈다
    parts = {**sugars, **_said_amounts(sugars, re.escape(unit), dialogue)}
    if _number(sum(parts.values())) != amount:
        parts = split_by_ratio(amount, sugars)
    return others + [{'name': name, 'amount': part, 'unit': unit, 'reason': reason, 'calculated': True}
                     for name, part in parts.items()]


def _base_steps(version) -> list[str]:
    if version is None:
        return []
    return [str(step).strip() for step in version.steps or [] if str(step).strip()]


STEP_NUMBER = re.compile(r'^\s*(?:\d+\s*[.)]|\(\d+\)|[①-⑳]|[-•·*])\s*')


def _pairs(text: str) -> set:
    """글자 쌍 모음 (띄어쓰기·문장부호 무시). 단계가 대화에 있던 말인지 볼 때 쓴다"""
    text = re.sub(r'[^0-9A-Za-z가-힣]', '', text)
    return {text[i:i + 2] for i in range(len(text) - 1)}


def parse_steps(data, version=None, dialogue='') -> list[str]:
    """AI 답의 steps → 과정 칸에 넣을 줄 목록. 모양이 틀리면 과정만 빈 목록으로 둔다(값 제안은 살린다).

    왜 검사하나: 대화에 순서가 없는데 AI가 흔한 만드는 법을 지어낼 수 있다.
    단계마다 글자 쌍의 절반 이상이 대화나 지금 기록의 과정에 있어야 남긴다. 남은 단계가 2개보다 적으면 순서로 보지 않는다.
    dialogue가 비면(LLM_MOCK) 검사하지 않는다.
    """
    steps = data.get('steps') if isinstance(data, dict) else None
    if not isinstance(steps, list):
        return []
    source = _pairs(dialogue + ''.join(_base_steps(version))) if dialogue else None
    kept = []
    for step in steps[:DRAFT_MAX_STEPS]:
        if not isinstance(step, str):
            continue
        text = _clip(STEP_NUMBER.sub('', step).strip(), DRAFT_STEP_MAX)
        pairs = _pairs(text)
        if not pairs or text in kept:
            continue
        if source is not None and len(pairs & source) < len(pairs) * DRAFT_STEP_GROUNDED:
            continue
        kept.append(text)
    return kept if len(kept) >= 2 else []


def parse_draft(data, version=None, dialogue='') -> list[dict]:
    """AI 답 → 화면에 보여 줄 제안 목록. 전체 모양이 틀리면 ValueError, 항목 하나가 틀리면 그 항목만 버린다.

    dialogue는 대화 원문. 대화에 없는 값을 버리고, 설탕 제안이 합계인지 확인할 때 쓴다.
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
    numbers = _dialogue_numbers(dialogue) if dialogue else None
    suggestions = []

    for field, (label, unit, low, high) in BAKE_FIELDS.items():
        item = bake.get(field)
        value = _number(item.get('value')) if isinstance(item, dict) else None
        if value is not None:
            value = _after_change(value, base['bake'].get(field), '(?:℃|°C|도)' if field == 'ovenTemp' else '분', dialogue)
        if not isinstance(value, int) or not low <= value <= high:
            continue
        before = base['bake'].get(field)
        if before == value or (field == 'restMinutes' and not before and not value):  # 휴지 없음 → 0분은 그대로다
            continue
        if not _in_dialogue(value, before, 'temp' if field == 'ovenTemp' else 'time', numbers):
            continue
        suggestions.append({'kind': 'bake', 'field': field, 'label': label, 'unit': unit,
                            'before': before, 'after': value, 'reason': _reason(item)})

    item = bake.get('restType')
    rest_type = item.get('value') if isinstance(item, dict) else None
    said_rest = not dialogue or any(word in dialogue for word in REST_WORDS.get(rest_type, ()))
    if rest_type in REST_TYPES and rest_type != base['bake'].get('restType') and said_rest:
        suggestions.append({'kind': 'bake', 'field': 'restType', 'label': '휴지 종류', 'unit': '',
                            'before': base['bake'].get('restType'), 'after': rest_type, 'reason': _reason(item)})

    seen = set()
    for item in _split_sugar_items(ingredients, base['ingredients'], dialogue, numbers):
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
        if before and not item.get('calculated'):
            amount = _after_change(amount, before['amount'], re.escape(unit), dialogue)
            if not 0 <= amount <= INGREDIENT_AMOUNT_MAX:
                continue
        if before and before['amount'] == amount and before['unit'] == unit:
            continue
        # 합계를 나눈 값은 우리 코드가 계산한 것이라 대화에 그 숫자가 없다
        if not item.get('calculated') and not _in_dialogue(amount, before and before['amount'], 'amount', numbers):
            continue
        seen.add(name)
        suggestions.append({'kind': 'ingredient', 'field': name, 'label': name, 'unit': unit,
                            'before': before['amount'] if before else None, 'beforeUnit': before['unit'] if before else '',
                            'after': amount, 'reason': _reason(item)})

    for s in suggestions:
        s.setdefault('beforeUnit', s['unit'])
    return suggestions[:DRAFT_MAX_SUGGESTIONS]


MOCK_STEPS = ['[테스트 과정] 재료를 모두 계량해요', '[테스트 과정] 반죽을 섞어요', '[테스트 과정] 예열한 오븐에 구워요']


def _mock_draft(version) -> dict:
    """LLM_MOCK: 기준 버전에서 온도 −10℃, 휴지 +30분, 첫 재료 −10%. 기준이 없으면 170℃ · 12분. 과정은 테스트 3줄"""
    if version is None:
        return {'bake': {'ovenTemp': {'value': 170, 'reason': '[테스트 제안] 실제 AI 제안이 아니에요.'},
                         'bakeMinutes': {'value': 12, 'reason': '[테스트 제안] 실제 AI 제안이 아니에요.'}},
                'steps': MOCK_STEPS}
    data = {
        'bake': {
            'ovenTemp': {'value': max(1, version.oven_temp - 10), 'reason': '[테스트 제안] 온도를 조금 낮춰 봐요.'},
            'restMinutes': {'value': min(1440, (version.rest_minutes or 0) + 30),
                            'reason': '[테스트 제안] 휴지를 30분 더 해 봐요.'},
        },
        'ingredients': [],
        'steps': MOCK_STEPS,
    }
    if not version.rest_type:
        data['bake']['restType'] = {'value': '휴지', 'reason': '[테스트 제안] 냉장 휴지예요.'}
    first = next((i for i in version.ingredients or [] if i.get('name') and _number(i.get('amount'))), None)
    if first:
        data['ingredients'].append({'name': first['name'], 'amount': round(_number(first['amount']) * 0.9, 1),
                                    'unit': first.get('unit') or '', 'reason': '[테스트 제안] 10% 줄여 봐요.'})
    return data


def suggest_draft(session, messages, version) -> dict:
    """{'suggestions': 값 제안 목록, 'steps': 과정 줄 목록}. messages는 오래된 순, 1개 이상. version은 기준 버전(없으면 None)"""
    if settings.LLM_MOCK:
        data = _mock_draft(version)
        return {'suggestions': parse_draft(data, version), 'steps': parse_steps(data, version)}

    from .services.llm import LLMError, chat_json
    from .services.prompts import CHAT_DRAFT_SYSTEM

    user_input = build_draft_input(messages, version)
    dialogue = '\n'.join(message.content for message in messages[-SUMMARY_MAX_MESSAGES:])
    last_error = None
    for _ in range(2):
        try:
            data, _usage = chat_json(CHAT_DRAFT_SYSTEM, user_input, feature='draft', account=session.user)
            return {'suggestions': parse_draft(data, version, dialogue), 'steps': parse_steps(data, version, dialogue)}
        except (LLMError, ValueError) as e:
            last_error = e
            logger.warning('기록 초안 제안 실패(session=%s): %s', session.pk, e)
    raise DraftFailed(str(last_error)) from last_error
