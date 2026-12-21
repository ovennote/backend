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


# ---- 전체 현황 (OVENOTE-168) ----

ACTIVITY_MONTHS = 6  # 월별 기록 그래프: 이번 달 포함 최근 6개월
TOP_SYMPTOMS = 5

# 내가 자주 바꾼 조건: version_changes의 field → 묶음. 재료는 이름과 관계없이 '재료 양' 하나로 센다
CHANGE_GROUPS = (
    ('ovenTemp', '온도'),
    ('bakeMinutes', '굽기 시간'),
    ('restMinutes', '휴지·발효 시간'),
    ('ingredient', '재료 양'),
)


def recent_months(now, count=ACTIVITY_MONTHS):
    """now(지역 시간)가 속한 달까지 최근 count개월 [(year, month)], 오래된 달부터."""
    year, month = now.year, now.month
    months = []
    for _ in range(count):
        months.append((year, month))
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return months[::-1]


def _average(ratings):
    return round(sum(ratings) / len(ratings), 1) if ratings else None


def monthly_activity(records, now, count=ACTIVITY_MONTHS):
    """월별 기록 수와 평균 별점.

    records: [(created_at 지역 시간, rating 또는 None)]
    반환: [{ month: 'YYYY-MM', versionCount, averageRating(소수 첫째 자리, 별점이 없으면 None) }] 오래된 달부터
    """
    months = recent_months(now, count)
    buckets = {key: [0, []] for key in months}
    for created_at, rating in records:
        bucket = buckets.get((created_at.year, created_at.month))
        if bucket is None:
            continue
        bucket[0] += 1
        if rating is not None:
            bucket[1].append(rating)
    return [
        {'month': f'{year}-{month:02d}', 'versionCount': buckets[(year, month)][0],
         'averageRating': _average(buckets[(year, month)][1])}
        for year, month in months
    ]


def change_counts(transitions):
    """내가 자주 바꾼 조건.

    transitions: 같은 페이지 안 이웃한 두 버전마다의 version_changes 결과 목록
    반환: { comparedCount: 비교한 버전 쌍 수, items: [{ field, label, count }] }
    - 한 쌍에서 같은 묶음이 여러 번 바뀌어도(재료 3개) 1번으로 센다
    - count 큰 순, 같으면 CHANGE_GROUPS 순서. 한 번도 안 바꾼 묶음은 뺀다
    """
    counts = dict.fromkeys((field for field, _ in CHANGE_GROUPS), 0)
    for changes in transitions:
        for field in {c['field'] for c in changes}:
            if field in counts:
                counts[field] += 1
    order = {field: i for i, (field, _) in enumerate(CHANGE_GROUPS)}
    items = [
        {'field': field, 'label': label, 'count': counts[field]}
        for field, label in CHANGE_GROUPS if counts[field]
    ]
    items.sort(key=lambda item: (-item['count'], order[item['field']]))
    return {'comparedCount': len(transitions), 'items': items}


def symptom_summary(pages, limit=TOP_SYMPTOMS):
    """자주 만난 증상.

    pages: { page_id: [[(symptom_id, name, menu_name), ...] 버전별, version_no 오름차순] }
    반환: [{ symptomId, name, menuName, count, resolved }]
    - count: 그 증상을 고른 버전 수
    - resolved: 그 증상이 나온 모든 페이지에서, 가장 최근 버전에는 더 이상 그 증상이 없으면 true
    - count 큰 순, 같으면 이름 순. limit개까지
    """
    stats = {}
    for versions in pages.values():
        latest = {sid for sid, _, _ in versions[-1]} if versions else set()
        seen_here = set()
        for tags in versions:
            for sid, name, menu_name in tags:
                item = stats.setdefault(sid, {'symptomId': sid, 'name': name, 'menuName': menu_name,
                                              'count': 0, 'resolved': True})
                item['count'] += 1
                seen_here.add(sid)
        for sid in seen_here & latest:
            stats[sid]['resolved'] = False
    items = sorted(stats.values(), key=lambda item: (-item['count'], item['name']))
    return items[:limit]
