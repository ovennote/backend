"""버전 비교 분석 (OVENOTE-100).

한 페이지의 ver1, ver2, ver3…를 나란히 놓고 무엇이 효과 있었는지 알려 준다.
흐름: 버전마다 요약 → 앞 버전과 달라진 점 계산과 판정(우리 코드) → GMS 1회 호출 → 답 검사

달라진 점과 "좋아짐/나빠짐"을 AI에게 맡기지 않는 이유: 숫자 비교는 코드가 정확하고 공짜다.
채점은 코드가 하고, AI는 사람이 읽기 쉬운 문장으로 바꾸는 일만 맡는다.
DB 저장과 API는 이 파일에서 하지 않는다. RAG와 사진도 쓰지 않아서 크레딧이 적게 든다.
"""
from .analysis import get_oven_offset

MIN_VERSIONS = 2  # 비교하려면 적어도 2개가 있어야 한다
MAX_ITEMS = 3     # 목록마다 보여 줄 최대 개수
RESULT_KEYS = ("effective_changes", "ineffective_changes", "next_suggestion")

# 방의 기온·습도는 매번 조금씩 다르다. 이만큼 넘게 달라졌을 때만 "바뀐 것"으로 친다
ROOM_TEMP_GAP = 3   # ℃
HUMIDITY_GAP = 10   # %


class NotEnoughVersions(Exception):
    """버전이 1개 이하라 비교할 수 없을 때."""


class ComparisonFormatError(Exception):
    """AI 답이 약속한 모양과 다를 때."""


# ---- 1. 버전 1개를 비교하기 쉬운 모양으로 ----

def _number(value) -> str:
    """100.0은 100으로, 2.5는 2.5 그대로."""
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def _amounts(ingredients) -> dict[str, str]:
    """재료 목록을 {'설탕': '75g'} 모양으로. 같은 재료가 두 번 나오면 '50g + 25g'처럼 이어 적는다."""
    result = {}
    for item in ingredients:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            amount = item.get("amount")
            text = "양 모름" if amount in (None, "") else f"{_number(amount)}{item.get('unit') or ''}"
        else:
            name, text = str(item).strip(), "양 모름"
        if name:
            result[name] = f"{result[name]} + {text}" if name in result else text
    return result


def version_row(version, offset: int) -> dict:
    """버전 1개 요약. offset은 오븐 오차라서, 실제 온도 = 설정 온도 + offset."""
    return {
        "no": version.version_no,
        "ingredients": _amounts(version.ingredients),
        "steps": [str(step).strip() for step in version.steps],
        "oven_set": version.oven_temp,
        "oven_real": version.oven_temp + offset,
        "bake_minutes": version.bake_minutes,
        "rest": f"{version.rest_type or '휴지'} {version.rest_minutes}분" if version.rest_minutes else "휴지 없음",
        "room_temp": version.temperature,
        "humidity": version.humidity,
        "symptoms": [tag.name for tag in version.symptoms.all()],
        "rating": version.rating,
    }


def _rating(value) -> str:
    return "별점 없음" if value is None else f"별점 {value}"


def _row_line(row: dict) -> str:
    """[버전별 기록]에 들어갈 한 줄."""
    parts = [
        "재료 " + (", ".join(f"{name} {amount}" for name, amount in row["ingredients"].items()) or "기록 없음"),
        f"오븐 설정 {row['oven_set']}℃(실제 약 {row['oven_real']}℃) {row['bake_minutes']}분",
        row["rest"],
    ]
    if row["room_temp"] is not None:
        parts.append(f"방 기온 {_number(row['room_temp'])}℃")
    if row["humidity"] is not None:
        parts.append(f"방 습도 {_number(row['humidity'])}%")
    parts.append("증상 " + (", ".join(row["symptoms"]) or "없음"))
    parts.append(_rating(row["rating"]))
    return f"ver{row['no']}: " + " / ".join(parts)


# ---- 2. 앞 버전과 달라진 점 찾기 ----

def diff_rows(prev: dict, cur: dict) -> tuple[list[str], list[str]]:
    """앞 버전(prev)과 이번 버전(cur)을 비교해 (바꾼 것, 결과) 두 목록을 돌려준다."""
    changes = []
    before, after = prev["ingredients"], cur["ingredients"]
    for name in before:
        if name not in after:
            changes.append(f"재료 빠짐: {name} {before[name]}")
        elif before[name] != after[name]:
            changes.append(f"재료 {name} {before[name]}→{after[name]}")
    changes += [f"재료 추가: {name} {after[name]}" for name in after if name not in before]
    removed = [step for step in prev["steps"] if step not in cur["steps"]]
    added = [step for step in cur["steps"] if step not in prev["steps"]]
    if len(removed) == len(added):  # "머랭 3분"을 "머랭 5분"으로 고친 것은 2개가 아니라 1개로 센다
        changes += [f"과정 바뀜: {old}→{new}" for old, new in zip(removed, added)]
    else:
        changes += [f"과정 빠짐: {step}" for step in removed] + [f"과정 추가: {step}" for step in added]
    if prev["oven_set"] != cur["oven_set"]:
        changes.append(f"오븐 설정 {prev['oven_set']}→{cur['oven_set']}℃")
    if prev["bake_minutes"] != cur["bake_minutes"]:
        changes.append(f"굽기 시간 {prev['bake_minutes']}→{cur['bake_minutes']}분")
    if prev["rest"] != cur["rest"]:
        changes.append(f"{prev['rest']}→{cur['rest']}")
    for key, label, unit, gap in [
        ("room_temp", "방 기온", "℃", ROOM_TEMP_GAP), ("humidity", "방 습도", "%", HUMIDITY_GAP),
    ]:
        if prev[key] is not None and cur[key] is not None and abs(prev[key] - cur[key]) >= gap:
            changes.append(f"{label} {_number(prev[key])}→{_number(cur[key])}{unit}")

    results = []
    for label, names in [
        ("증상 사라짐", [s for s in prev["symptoms"] if s not in cur["symptoms"]]),
        ("증상 새로 생김", [s for s in cur["symptoms"] if s not in prev["symptoms"]]),
        ("증상 그대로", [s for s in cur["symptoms"] if s in prev["symptoms"]]),
    ]:
        if names:
            results.append(f"{label}: {', '.join(names)}")
    if prev["rating"] == cur["rating"]:
        results.append(f"{_rating(cur['rating'])} 그대로" if cur["rating"] is not None else "별점 없음")
    else:
        results.append(f"{_rating(prev['rating'])}→{_rating(cur['rating'])}")
    return changes, results


def judge(prev: dict, cur: dict) -> str:
    """좋아졌는지 코드가 채점한다. 별점이 달라졌으면 별점이 먼저, 아니면 증상으로 판단한다."""
    if prev["rating"] is not None and cur["rating"] is not None and prev["rating"] != cur["rating"]:
        return "좋아짐" if cur["rating"] > prev["rating"] else "나빠짐"
    gone = set(prev["symptoms"]) - set(cur["symptoms"])  # 사라진 증상
    new = set(cur["symptoms"]) - set(prev["symptoms"])   # 새로 생긴 증상
    if gone and new:
        return "섞임"
    if gone:
        return "좋아짐"
    return "나빠짐" if new else "그대로"


# ---- 3. AI에게 묻고 답 검사하기 ----

def build_comparison_input(page, versions) -> str:
    """AI에게 보낼 주문서. 칸 이름은 prompts.py의 COMPARISON_SYSTEM과 똑같이 맞춘다."""
    offset = get_oven_offset(page.user)
    rows = [version_row(version, offset) for version in versions]
    lines = [f"메뉴: {page.menu.name}", "", "[버전별 기록]", *map(_row_line, rows), "", "[바뀐 점]"]
    for prev, cur in zip(rows, rows[1:]):  # (ver1, ver2), (ver2, ver3)…처럼 이웃끼리 짝짓는다
        changes, results = diff_rows(prev, cur)
        lines.append(f"ver{prev['no']}→ver{cur['no']}")
        lines.append("  바꾼 것: " + (" / ".join(changes) or "없음"))
        lines.append("  결과: " + " / ".join(results))
        together = f" (함께 바뀜 {len(changes)}개)" if len(changes) >= 2 else ""
        lines.append(f"  판정: {judge(prev, cur)}{together}")
    return "\n".join(lines)


def parse_comparison_result(data) -> dict:
    """AI 답 검사. 세 목록이 모두 있어야 하고, 목록마다 앞에서 MAX_ITEMS개까지만 쓴다."""
    if not isinstance(data, dict):
        raise ComparisonFormatError("답이 JSON 객체가 아닙니다.")
    result = {}
    for key in RESULT_KEYS:
        items = data.get(key)
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            raise ComparisonFormatError(f"{key}는 글자 목록이어야 합니다.")
        result[key] = [item.strip() for item in items if item.strip()][:MAX_ITEMS]
    return result


def compare_page(page) -> dict:
    """페이지의 모든 버전을 비교한다. 비공개 버전도 들어가므로 페이지 주인이 요청할 때만 부른다.

    돌려주는 것 (저장은 [BE]에서):
      effective_changes / ineffective_changes / next_suggestion = 효과 있던 변화 / 없던 변화 / 다음 시도
      version_ids, covered_version_count = 어떤 버전을 몇 개 비교했나
      model, prompt_version, usage
    """
    # 함수 안에서 불러오는 이유: 테스트에서 가짜로 바꿔 끼우기 쉽게 (analysis.py와 같은 방식)
    from .llm import chat_json
    from .prompts import COMPARISON_PROMPT_VERSION, COMPARISON_SYSTEM

    versions = list(page.versions.prefetch_related("symptoms").order_by("version_no"))
    if len(versions) < MIN_VERSIONS:
        raise NotEnoughVersions(f"버전이 {MIN_VERSIONS}개 이상 있어야 비교할 수 있습니다.")

    data, usage = chat_json(
        COMPARISON_SYSTEM, build_comparison_input(page, versions), feature="comparison", account=page.user,
    )
    return {
        **parse_comparison_result(data),
        "version_ids": [version.id for version in versions],
        "covered_version_count": len(versions),
        "model": usage["model"],
        "prompt_version": COMPARISON_PROMPT_VERSION,
        "usage": usage,
    }
