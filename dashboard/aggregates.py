"""대시보드 집계 (OVENOTE-35). DB 조회 없이 넘겨받은 값만 계산하는 함수는 여기 모은다."""


def month_starts(now):
    """(이번 달 1일 0시, 지난달 1일 0시). now는 지역 시간(KST) 기준 aware datetime."""
    this_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if this_month.month == 1:
        last_month = this_month.replace(year=this_month.year - 1, month=12)
    else:
        last_month = this_month.replace(month=this_month.month - 1)
    return this_month, last_month


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _clean(number):
    """부동소수점 찌꺼기 정리 (0.1 + 0.2 같은 값). 정수면 정수로."""
    number = round(number, 2)
    return int(number) if float(number).is_integer() else number


def ingredient_changes(versions):
    """버전별 재료 배합 변화표.

    versions: version_no 오름차순 [(version_no, ingredients)], ingredients는 [{name, amount, unit}]
    반환: {
        versionNos: [1, 2, 3],
        rows: [{ name, values: [{ amount, unit, delta } | None, ...] }],   # values는 versionNos와 같은 순서
    }
    - 재료는 이름(앞뒤 공백·대소문자 무시)으로 맞추고, 처음 나온 순서·이름 그대로 행을 만든다
    - delta: 바로 앞 버전과 단위가 같고 둘 다 양이 있을 때만 차이, 아니면 None
    - 한 버전 안에 같은 재료가 두 번 있으면 첫 번째만 쓴다
    """
    version_nos = [no for no, _ in versions]
    rows = {}
    for column, (_, ingredients) in enumerate(versions):
        for item in ingredients or []:
            name = str(item.get('name') or '').strip()
            if not name:
                continue
            key = name.casefold()
            row = rows.setdefault(key, {'name': name, 'values': [None] * len(versions)})
            if row['values'][column] is not None:
                continue
            amount = item.get('amount')
            row['values'][column] = {
                'amount': _clean(amount) if _is_number(amount) else None,
                'unit': item.get('unit') or '',
                'delta': None,
            }

    for row in rows.values():
        values = row['values']
        for column in range(1, len(values)):
            current, previous = values[column], values[column - 1]
            if (
                current and previous
                and current['amount'] is not None and previous['amount'] is not None
                and current['unit'] == previous['unit']
            ):
                current['delta'] = _clean(current['amount'] - previous['amount'])
    return {'versionNos': version_nos, 'rows': list(rows.values())}
