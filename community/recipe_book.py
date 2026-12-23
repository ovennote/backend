"""레시피북 카드 계산 (OVENOTE-36). DB 조회 없이 넘겨받은 버전만 다룬다.

Figma v2 · book 카드: "기록 4개 · 최근 ver.4" / "건조 30분 → 60분" / "매끈한 꼬끄를 완성했어요."
"""
from bakings.outcome import is_success
from dashboard.aggregates import ingredient_changes

DEFAULT_REST_LABEL = '휴지'


def pick_highlight(versions):
    """(대표 버전, 바로 앞 버전). versions는 version_no 오름차순, 보는 사람에게 보이는 것만.

    대표 버전 = 가장 최근의 성공한 기록(결과 만족 또는 별 5개), 없으면 가장 최근 버전. 버전이 없으면 (None, None).
    """
    if not versions:
        return None, None
    index = next(
        (i for i in range(len(versions) - 1, -1, -1) if is_success(versions[i])),
        len(versions) - 1,
    )
    return versions[index], (versions[index - 1] if index > 0 else None)


def _change(field, label, before, after, unit):
    return {'field': field, 'label': label, 'before': before, 'after': after, 'unit': unit}


def version_changes(previous, current):
    """바로 앞 버전 대비 바뀐 굽기 조건·재료 양. 앞 버전이 없으면 빈 목록.

    순서: 온도 → 굽기 시간 → 휴지·발효·건조 시간 → 재료(처음 나온 순서).
    재료는 이름이 같고 단위가 같은데 양이 달라진 것만 넣는다(추가·삭제된 재료는 뺌).
    """
    if previous is None or current is None:
        return []

    changes = []
    if previous.oven_temp != current.oven_temp:
        changes.append(_change('ovenTemp', '온도', previous.oven_temp, current.oven_temp, '°C'))
    if previous.bake_minutes != current.bake_minutes:
        changes.append(_change('bakeMinutes', '굽기', previous.bake_minutes, current.bake_minutes, '분'))
    if previous.rest_minutes != current.rest_minutes:
        label = current.rest_type or previous.rest_type or DEFAULT_REST_LABEL
        changes.append(_change('restMinutes', label, previous.rest_minutes, current.rest_minutes, '분'))

    table = ingredient_changes([
        (previous.version_no, previous.ingredients),
        (current.version_no, current.ingredients),
    ])
    for row in table['rows']:
        before, after = row['values']
        if after and after['delta'] not in (None, 0):
            changes.append(_change('ingredient', row['name'], before['amount'], after['amount'], after['unit']))
    return changes
