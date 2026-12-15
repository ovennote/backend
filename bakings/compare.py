"""버전 나란히 비교 (OVENOTE-101, API 명세 9장). AI 호출 없이 고른 버전끼리 달라진 칸만 계산한다.

AI 비교 분석(8-2, ai/services/comparison.py)은 '앞 버전 대비 무엇이 효과 있었나'를 문장으로 쓰기 위한 것이고,
여기는 화면 표의 '바뀐 칸 강조'만 한다. 그래서 기온·습도도 문턱값 없이 값이 다르면 바뀐 것으로 본다.
"""

MIN_COMPARE = 2
MAX_COMPARE = 4

# 화면 표 순서와 같다. (diff 키, 버전에서 값을 꺼내는 함수)
FIELDS = [
    ('bake.ovenTemp', lambda v: v.oven_temp),
    ('bake.bakeMinutes', lambda v: v.bake_minutes),
    ('bake.restMinutes', lambda v: v.rest_minutes),
    ('bake.restType', lambda v: v.rest_type or None),
    ('environment.temperature', lambda v: v.temperature),
    ('environment.humidity', lambda v: v.humidity),
    ('steps', lambda v: [str(s).strip() for s in v.steps]),
    ('goal', lambda v: v.goal.strip()),
    ('symptoms', lambda v: sorted(t.name for t in v.symptoms.all())),
    ('rating', lambda v: v.rating),
]


def _amount_text(item) -> str:
    amount = item.get('amount')
    if amount in (None, ''):
        return (item.get('unit') or '').strip() or '양 모름'
    if isinstance(amount, float) and amount.is_integer():
        amount = int(amount)
    return f"{amount}{item.get('unit') or ''}"


def ingredient_amounts(ingredients) -> dict[str, str]:
    """[{name, amount, unit}] → {'설탕': '90g'}. 같은 재료가 두 번 나오면 '50g + 25g'로 잇는다."""
    result = {}
    for item in ingredients or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '').strip()
        if not name:
            continue
        text = _amount_text(item)
        result[name] = f'{result[name]} + {text}' if name in result else text
    return result


def diff_fields(versions) -> list[str]:
    """고른 버전들 사이에 값이 하나라도 다른 칸. 재료는 이름별로 'ingredients.설탕'처럼 낸다."""
    changed = []
    maps = [ingredient_amounts(v.ingredients) for v in versions]
    names = []
    for amounts in maps:  # 처음 나온 순서대로
        names += [n for n in amounts if n not in names]
    for name in names:
        if len({amounts.get(name) for amounts in maps}) > 1:  # 빠진 버전은 None이라 다름으로 잡힌다
            changed.append(f'ingredients.{name}')
    for key, getter in FIELDS:
        values = [getter(v) for v in versions]
        if any(value != values[0] for value in values[1:]):
            changed.append(key)
    return changed
