"""버전 실패 분석 (OVENOTE-88).

흐름: 버전 기록 → 주문서(글) 만들기 → 참고자료 검색(RAG) → GMS 1회 호출 → 결과 확인
이 파일은 "AI에게 무엇을 보낼지, 받은 답이 맞는 모양인지"까지만 맡는다.
DB 저장(AIAnalysis)과 API는 [BE] 이슈(OVENOTE-86, 90)에서 한다.
"""
import re


def _ingredient_line(item) -> str:
    """재료 1개를 '박력분 100g' 같은 글로. {name, amount, unit} 또는 문자열 둘 다 받는다."""
    if isinstance(item, dict):
        amount = item.get("amount", "")
        unit = item.get("unit", "")
        return f"{item.get('name', '')} {amount}{unit}".strip()
    return str(item)


NEAR_SUCCESS_RATING = 4  # 별점 4 이상이면 "거의 성공" → 큰 변경을 하지 않는다 (v9)
NEAR_SUCCESS_TEMP_LIMIT = 10  # 거의 성공한 기록에서 허용하는 굽기 온도 변경 폭(℃)


def _fmt(value, unit: str) -> str:
    return f"{value:g}{unit}" if value is not None else "모름"


def environment_lines(version) -> list[str]:
    """환경 줄. 기상청 값은 '바깥 날씨'라고 분명히 적는다 (AI가 -1.8℃를 방 온도로 착각한 적이 있어서).
    실내 온도·습도 칸(room_temperature, room_humidity)이 있고 값이 있으면 그 줄을 따로 쓴다."""
    lines = []
    if version.temperature is not None or version.humidity is not None:
        if getattr(version, "env_source", "KMA") == "KMA":
            label = "바깥 날씨(기상청 실외 값, 실내 온도 아님)"
        else:
            label = "날씨(사용자가 고친 값)"
        lines.append(f"{label}: 기온 {_fmt(version.temperature, '℃')}, 습도 {_fmt(version.humidity, '%')}")
    room_temp = getattr(version, "room_temperature", None)
    room_hum = getattr(version, "room_humidity", None)
    if room_temp is not None or room_hum is not None:
        lines.append(f"실내 온도·습도(사용자 입력): 온도 {_fmt(room_temp, '℃')}, 습도 {_fmt(room_hum, '%')}")
    return lines


def build_version_info(version) -> str:
    """[버전 정보] 칸. 지시서 [입력]에 적은 순서 그대로 한 줄씩 쓴다."""
    lines = [
        f"메뉴: {version.page.menu.name}",
        "재료: " + (", ".join(_ingredient_line(i) for i in version.ingredients) or "기록 없음"),
    ]
    if version.steps:
        lines.append("과정:")
        lines += [f"  {n}. {step}" for n, step in enumerate(version.steps, start=1)]
    lines.append(f"굽기: {version.oven_temp}℃ (오븐 설정 온도), {version.bake_minutes}분")
    if version.rest_minutes is not None:  # v9.4: 0분도 적는다. 빠지면 AI가 "휴지를 안 했다"를 볼 수 없다
        lines.append(f"{version.rest_type or '휴지'}: {version.rest_minutes}분" + ("" if version.rest_minutes else " (안 함)"))
    lines += environment_lines(version)
    goal = version.goal or version.page.goal
    if goal:
        lines.append(f"목표: {goal}")
    tags = [t.name for t in version.symptoms.all()]
    lines.append("실패 증상 태그: " + (", ".join(tags) or "없음"))
    lines.append(f"증상 설명: {version.symptom_text}")
    if getattr(version, "rating", None):
        lines.append(f"별점(사용자 자기평가): {version.rating}/5" + (" ← 거의 성공" if version.rating >= NEAR_SUCCESS_RATING else ""))
    if version.additional_info:
        lines.append(f"추가 정보: {version.additional_info}")
    return "\n".join(lines)


def user_words(version) -> list[str]:
    """사용자가 증상 설명·추가 정보에 직접 적은 문장들 (v9.4). 주문서에 따로 뽑아 AI가 먼저 보게 한다.
    왜: 시험에서 "반죽을 바로 구웠더니", "밀랍을 두껍게 바른 것 같아요"라고 적었는데도 다른 원인을 골랐다."""
    text = f"{version.symptom_text or ''}\n{version.additional_info or ''}"
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", text) if s.strip()]


def tag_values(version, field: str) -> list[str]:
    """고른 증상 태그들의 원인(causes) 또는 개선법(fixes)을 겹치지 않게 모은다 (v9.4)."""
    return list(dict.fromkeys(v for tag in version.symptoms.all() for v in getattr(tag, field) or []))


def get_oven_offset(user) -> int:
    """오븐 보정값(OVENOTE-66). 오븐 성향을 아직 안 적은 사람은 0."""
    oven = getattr(user, "oven", None)  # OneToOne이 없으면 예외 대신 None
    return oven.temp_offset if oven else 0


# 직전 버전과 비교해 "크게 바뀐 것"으로 표시하는 기준
BIG_OVEN_GAP = 10       # 오븐 설정 온도 10℃ 이상
BIG_TIME_RATIO = 0.2    # 굽기 시간 20% 이상


def previous_version(version):
    """같은 페이지에서 바로 앞 번호 버전. 없으면 None."""
    return (version.page.versions.filter(version_no__lt=version.version_no)
            .order_by("-version_no").prefetch_related("symptoms").first())


def previous_diff_lines(version) -> list[str]:
    """직전 버전과 달라진 조건 (v9). 비교 분석(comparison.py)과 같은 diff_rows로 찾고, 크게 바뀐 것은 표시한다.

    왜: 테스트 ver.2에서 오븐을 20℃ 올렸고 메모에 "갈색", "바닥 탐"이 있었는데 AI가 원인을 머랭으로 봤다.
    한 버전만 보면 "무엇을 바꿨는지"를 모르니, 바꾼 조건을 따로 적어 먼저 검토하게 한다.
    """
    from .comparison import diff_rows, version_row

    prev = previous_version(version)
    if prev is None:
        return []
    offset = get_oven_offset(version.page.user)
    before, after = version_row(prev, offset), version_row(version, offset)
    changes, results = diff_rows(before, after)
    lines = []
    for change in changes:
        change = change.replace("방 기온", "바깥 기온(기상청)").replace("방 습도", "바깥 습도(기상청)")
        big = (change.startswith("오븐 설정") and abs(after["oven_set"] - before["oven_set"]) >= BIG_OVEN_GAP) or (
            change.startswith("굽기 시간") and before["bake_minutes"]
            and abs(after["bake_minutes"] - before["bake_minutes"]) / before["bake_minutes"] >= BIG_TIME_RATIO
        ) or (change == f"{before['rest']}→{after['rest']}" and _big_rest_change(prev, version))
        lines.append(f"- {change}" + (" ← 크게 바뀜" if big else ""))
    lines += [f"- 결과: {r}" for r in results]
    return [f"ver{prev.version_no} → ver{version.version_no}"] + (lines or ["- 바꾼 조건 없음"])


BIG_REST_RATIO = 0.5    # 건조·휴지·발효 시간 50% 이상 (예: 건조 30분 → 60분)


def _big_rest_change(prev, version) -> bool:
    """건조·휴지 시간이 크게 바뀌었나 (v9.1). 시험에서 건조 30→60분(2배)인데 표시가 안 붙었다.
    종류가 바뀌거나(건조→냉장 휴지) 없던 휴지가 생겨도 크게 바뀐 것으로 본다."""
    a, b = prev.rest_minutes or 0, version.rest_minutes or 0
    if (prev.rest_type or "") != (version.rest_type or "") or not a or not b:
        return a != b or (prev.rest_type or "") != (version.rest_type or "")
    return abs(b - a) / a >= BIG_REST_RATIO


def previous_evidence(version, variable: str = "") -> list[str]:
    """직전 버전 값도 숫자 근거로 쓴다 (v9.1). 예: ver4 150℃ → ver5 170℃로 올려서 탔으면 "170℃ → 160℃"는
    참고자료에 160이 없어도 두 기록 사이 값이라 근거가 있다. 두 버전 사이 범위("150~170℃")로 넘긴다.
    v9.2: variable을 주면 그 변수의 값만 근거로 쓴다. 굽기 시간과 건조 시간은 둘 다 "분"이라,
    안 그러면 건조 30분 기록이 "굽기 14분 → 30분"의 근거로 잘못 통과한다."""
    prev = previous_version(version)
    if prev is None:
        return []
    rows = [("굽기 온도", prev.oven_temp, version.oven_temp, "℃"),
            ("굽기 시간", prev.bake_minutes, version.bake_minutes, "분"),
            ("건조·휴지·발효", prev.rest_minutes, version.rest_minutes, "분")]
    out = []
    for name, before, after, unit in rows:
        if variable and name != variable:
            continue
        if before and after and before != after:
            low, high = sorted((before, after))
            out.append(f"직전 버전 기록 {low}~{high}{unit}")
    return out


def _ingredient_name(item) -> str:
    name = item.get("name", "") if isinstance(item, dict) else str(item)
    return re.sub(r"\s+", "", name).replace("슈거", "슈가").replace("계란", "달걀").replace("분말", "가루")


def unusual_ingredients(version) -> list[str]:
    """이 메뉴의 기본 레시피들에 한 번도 안 나오는 재료 (v9).

    왜: 마카롱에 고구마·감자·박력분을 적었는데 AI가 재료는 보지 않고 증상 태그만 보고 분석했다.
    레시피 표(recipes.Recipe)에서 같은 메뉴 레시피의 재료 이름을 모아, 거기에 없는 재료를 따로 알려 준다.
    "흰자"와 "달걀흰자"처럼 한쪽이 다른 쪽을 품으면 같은 재료로 본다. 메뉴 레시피가 없으면 검사하지 않는다.
    """
    from recipes.models import Recipe

    known = set()
    for ingredients in Recipe.objects.filter(menu_id=version.page.menu_id).values_list("ingredients", flat=True):
        known |= {_ingredient_name(i) for i in ingredients or []}
    known.discard("")
    if len(known) < 3:
        return []
    odd = []
    for item in version.ingredients:
        name = _ingredient_name(item)
        if name and not any(name in k or k in name for k in known):
            odd.append(_ingredient_line(item))
    return odd


CORE_SHARE = 0.6  # 같은 메뉴 레시피의 60% 이상에 나오면 기본 재료로 본다 (v9.5)
# 빠져도 "다른 메뉴"가 되지 않는 조연 재료 (v9.7). 시폰에 물·바닐라·베이킹파우더·소금이 없다고 재료 경고가 붙었다
MINOR_INGREDIENTS = ("소금", "물", "바닐라", "베이킹파우더", "베이킹소다", "색소", "향", "레몬즙", "레몬제스트", "럼")
EGG_PARTS = ("노른자", "흰자", "전란")  # 달걀을 적었으면 노른자·흰자도 있는 것으로 본다 (v9.7)


def _is_minor(name: str) -> bool:
    return any(name == m or name.startswith(m) for m in MINOR_INGREDIENTS)


def _has_ingredient(core: str, mine: list[str]) -> bool:
    """기본 재료 core가 내 재료 목록에 있나. 이름이 서로 품거나, 달걀 ↔ 노른자·흰자면 있다고 본다."""
    if any(core in m or m in core for m in mine):
        return True
    if any(part in core for part in EGG_PARTS):
        return any("달걀" in m for m in mine)
    if "달걀" in core:
        return any(part in m for m in mine for part in EGG_PARTS)
    return False


def missing_core_ingredients(version) -> list[str]:
    """이 메뉴 기본 재료가 절반 이상 빠졌으면 빠진 재료 목록, 아니면 빈 목록 (v9.5).

    왜: 마카롱에 고구마·감자·박력분만 넣었는데 "건조 부족"이 나왔다(배포 사이트 versions/41).
    이상한 재료([재료 확인])를 알려 줘도 AI는 [원인 후보](태그 원인)에서만 골랐다. 그래서 빠진 기본 재료도 센다.
    한두 개 빠진 건 사용자가 적다 만 것일 수 있어 절반 이상일 때만 본다.
    레시피가 3개보다 적거나 사용자가 재료를 안 적었으면 검사하지 않는다.
    """
    from recipes.models import Recipe

    recipes = [{n for n in map(_ingredient_name, ingredients or []) if n and not n.startswith("[")}  # [크림] 같은 속재료 제외
               for ingredients in Recipe.objects.filter(menu_id=version.page.menu_id).values_list("ingredients", flat=True)]
    mine = [n for n in map(_ingredient_name, version.ingredients) if n]
    if len(recipes) < 3 or not mine:
        return []
    names = set().union(*recipes)
    common = {n for n in names if sum(any(n in k for k in r) for r in recipes) >= CORE_SHARE * len(recipes)}
    core = sorted(n for n in common if not any(c != n and c in n for c in common))  # 달걀흰자는 흰자로 센다
    core = [n for n in core if not _is_minor(n)]  # v9.7: 소금·물·바닐라 같은 조연 재료는 기본 재료로 안 센다
    missing = [n for n in core if not _has_ingredient(n, mine)]
    # 기본 재료가 2개뿐이면(타르트: 버터·설탕) 슈가파우더를 쓴 것만으로 절반이 빠져 보여서 3개 이상일 때만
    return missing if len(core) >= 3 and len(missing) * 2 >= len(core) else []


def ingredient_candidate(version) -> tuple[str, list[str]]:
    """[원인 후보]에 넣을 재료 후보 한 줄과 빠진 기본 재료 (v9.5). 재료에 문제가 없으면 ("", [])."""
    missing = missing_core_ingredients(version)
    odd = [_ingredient_name(i) for i in version.ingredients if _ingredient_line(i) in unusual_ingredients(version)]
    if missing:
        extra = f" 기본 레시피에 없는 {', '.join(odd)}이(가) 들어감" if odd else ""
        return f"재료·배합: 기본 재료({', '.join(missing)})가 빠짐.{extra}", missing
    if odd:
        return f"재료·배합: 기본 레시피에 없는 재료({', '.join(odd)})가 들어감", []
    return "", []


def menu_symptoms(version) -> list[tuple[str, str]]:
    """이 메뉴의 실패 증상 태그 (이름, 설명) 전부. AI가 사진에서 본 증상을 이 이름으로 고르게 한다 (v9.2).
    v9.3: 설명(생김새)도 같이 준다. 이름만 주니 시험에서 윗면이 갈라진 사진을 보고 '피에 없음', '속 빔'을 골랐다."""
    return list(version.page.menu.symptoms.values_list("name", "description"))


def menu_symptom_names(version) -> list[str]:
    return [name for name, _ in menu_symptoms(version)]


def read_photo_symptoms(data: dict, version) -> list[str]:
    """AI 답의 photo_symptoms 중 이 메뉴의 증상 이름과 맞는 것만, 사용자가 태그로 이미 고른 건 빼고 (v9.2).

    왜: 시험(12/21)에서 사진은 윗면이 갈라졌는데 태그가 '기울어짐'뿐이라, AI가 사진을 받고도 답에 갈라짐을 안 적었다.
    그래서 사진에서 본 증상을 따로 칸으로 받고, 코드가 원인 문장에 붙인다.
    메뉴 증상 이름에 없는 말은 버린다(지어낸 증상을 막고, 이름을 화면과 똑같이 맞추려고).
    태그와 사진이 충돌할 때(태그엔 있는데 사진엔 안 보임)는 글이 우선이라 여기서 할 일이 없다. 태그는 그대로 분석된다."""
    raw = data.get("photo_symptoms")
    if not isinstance(raw, list):
        return []
    names = {_plain(n): n for n in menu_symptom_names(version)}
    chosen = {_plain(t.name) for t in version.symptoms.all()}
    out = []
    for item in raw:
        if not isinstance(item, str):
            continue
        key = _plain(item)
        match = names.get(key) or next(
            (n for k, n in names.items() if k and (k in key or all(w in item for w in n.split()))), None)
        if match and _plain(match) not in chosen and match not in out:
            out.append(match)
    return out[:2]


def add_photo_symptoms(cause: str, photo_symptoms: list[str]) -> str:
    """원인 문장에 사진에서만 보인 증상을 한 문장 덧붙인다. 이미 문장에 있으면 그대로 (v9.2)."""
    missing = [s for s in photo_symptoms if _plain(s) not in _plain(cause)]
    if not missing:
        return cause
    listed = ", ".join(f"'{s}'" for s in missing)
    if cause and cause[-1] not in ".!?。":
        cause += "."  # v9.3: 시험에서 "치우쳤어요 사진에서는…"처럼 마침표 없이 붙었다
    return f"{cause} 사진에서는 태그에 없는 {listed}도 보여요."


def add_ingredient_warning(cause: str, cause_variable: str, version) -> str:
    """기본 재료가 절반 이상 빠졌는데 AI가 재료를 원인으로 안 골랐으면 원인 앞에 한 문장 붙인다 (v9.5 안전망)."""
    missing = missing_core_ingredients(version)
    # v9.7: 이상한 재료도 함께 있을 때만. 재료를 적다 만 기록에 "메뉴와 맞지 않아요"를 붙이지 않게
    if not missing or not unusual_ingredients(version) or canonical_variable(cause_variable) == "재료·배합":
        return cause
    return f"재료가 이 메뉴와 맞지 않아요(빠진 기본 재료: {', '.join(missing)}). {cause}"


def build_analysis_input(version, knowledge: list[str], photo_count: int = 0) -> str:
    """AI에게 보낼 주문서(user 메시지). 칸 이름은 prompts.py 지시서와 똑같이 맞춘다."""
    offset = get_oven_offset(version.page.user)
    real = version.oven_temp + offset
    symptom_list = "\n".join(f"- {name}: {desc}" for name, desc in menu_symptoms(version))
    photos = (f"[사진]\n{photo_count}장 첨부. 태그와 상관없이 사진에 보이는 증상을 먼저 모두 찾아 photo_symptoms에 적어.\n"
              "사진에서 눈으로 확실히 보이는 것만 골라. 속 빔처럼 잘라 봐야 아는 증상은 단면이 찍혔을 때만 골라.\n"
              f"이 메뉴의 증상 이름(이름: 생김새):\n{symptom_list}\n\n"
              if photo_count else "")  # 없으면 칸을 아예 뺀다
    diff = previous_diff_lines(version)
    diff_part = "[직전 버전과 달라진 점]\n" + "\n".join(diff) + "\n\n" if diff else ""
    odd = unusual_ingredients(version)
    odd_part = (f"[재료 확인]\n이 메뉴 기본 레시피에 없는 재료: {', '.join(odd)}\n\n" if odd else "")
    refs = "\n".join(f"- {k}" for k in knowledge) or "- 관련 자료 없음"
    words = user_words(version)
    words_part = "[사용자가 직접 적은 말]\n" + "\n".join(f"- {w}" for w in words) + "\n\n" if words else ""
    guesses = [f"사용자 짐작: {w}" for w in words if re.search(r"것 같|때문|탓|그런가", w)]
    causes = guesses + tag_values(version, "causes")  # 지시문만으로는 AI가 사용자 짐작을 후보에 안 넣었다
    ingredient, missing = ingredient_candidate(version)
    if ingredient:
        # v9.5: 기본 재료가 많이 빠졌으면 맨 앞(실험: 맨 앞에 넣으니 "건조 부족" → 재료로 바뀜).
        # 이상한 재료만 있으면 맨 뒤. 맛을 더하는 재료(말차가루 등)까지 맨 앞에 두면 AI가 그걸 고를까 봐
        causes = [ingredient] + causes if missing else causes + [ingredient]
    causes_part = "[원인 후보]\n" + "\n".join(f"- {c}" for c in causes) + "\n\n" if causes else ""
    return (
        f"[버전 정보]\n{build_version_info(version)}\n\n"
        f"[오븐 보정값]\n{offset:+d}℃ (설정 {version.oven_temp}℃ → 실제 약 {real}℃)\n\n"
        f"{words_part}{diff_part}{odd_part}{photos}{causes_part}"
        f"[참고자료]\n{refs}"
    )


class AnalysisFormatError(Exception):
    """AI 답이 지시서 [답변 형식]과 다를 때. 저장하면 화면이 깨지니 여기서 막는다."""


def _improvement_item(item) -> dict:
    """개선 1개를 {variable, change, reason}으로. v8은 객체로 받고, 예전 모양(글자 한 줄)도 받아 준다."""
    if isinstance(item, str):
        return {"variable": "", "change": item.strip(), "reason": ""}
    if isinstance(item, dict) and isinstance(item.get("change"), str):
        variable = item.get("variable") if isinstance(item.get("variable"), str) else ""
        reason = item.get("reason") if isinstance(item.get("reason"), str) else ""
        return {"variable": variable.strip(), "change": item["change"].strip(), "reason": reason.strip()}
    raise AnalysisFormatError("improvements는 {variable, change, reason} 목록이어야 합니다.")


def parse_analysis_result(data: dict) -> dict:
    """AI 답 검사. 약속한 두 모양 중 하나면 깨끗하게 정리해서 돌려준다.

    결과: {"type": "result", "cause": str, "cause_variable": str, "improvements": [str, ...],
           "improvement_items": [{"variable", "change", "reason"}, ...]}  (개선 0~2개, 규칙 2·8)
           improvements(글자 목록)는 화면·저장용 = 각 항목의 change
    되묻기: {"type": "question", "question": str}
    """
    if not isinstance(data, dict):
        raise AnalysisFormatError("답이 JSON 객체가 아닙니다.")
    kind = data.get("type")

    if kind == "result":
        cause = data.get("cause")
        raw_items = data.get("improvements", [])
        if not isinstance(cause, str) or not cause.strip():
            raise AnalysisFormatError("cause가 비어 있습니다.")
        if not isinstance(raw_items, list):
            raise AnalysisFormatError("improvements는 목록이어야 합니다.")
        items = [i for i in (_improvement_item(r) for r in raw_items) if i["change"]]
        if len(items) > 2:
            raise AnalysisFormatError("개선 방법이 2개를 넘었습니다.")
        cause_variable = data.get("cause_variable") if isinstance(data.get("cause_variable"), str) else ""
        return {
            "type": "result", "cause": cause.strip(), "cause_variable": cause_variable.strip(),
            "improvements": [i["change"] for i in items], "improvement_items": items,
        }

    if kind == "question":
        question = data.get("question")
        if not isinstance(question, str) or not question.strip():
            raise AnalysisFormatError("question이 비어 있습니다.")
        return {"type": "question", "question": question.strip()}

    raise AnalysisFormatError(f"알 수 없는 type: {kind!r}")


# 문장 속 낱말로 변수를 짐작하는 표. AI가 붙인 변수 이름이 문장과 다를 때를 잡으려고 쓴다
VARIABLE_KEYWORDS = {
    "굽기 온도": ("굽기 온도", "굽는 온도", "오븐 온도", "오븐 설정", "오븐이 뜨거", "오븐이 약", "온도가 높", "온도가 낮",
               "온도를 올", "온도를 높", "윗불", "아랫불", "과열", "고온", "갈색", "탔", "타서", "색이 진", "열이 강"),
    "굽기 시간": ("굽기 시간", "굽는 시간", "덜 구", "오래 구", "너무 구", "과하게 구", "더 굽"),
    "건조·휴지·발효": ("건조", "휴지", "발효", "숙성", "말리"),
    "재료·배합": ("배합", "비율", "분량", "설탕", "버터", "밀가루", "아몬드", "달걀", "계란", "우유", "이스트",
               "베이킹파우더", "재료"),
    "반죽·머랭 다루기": ("머랭", "마카로나주", "치대", "치댐", "믹싱", "섞", "거품", "휘핑", "글루텐"),
    "작업 환경": ("실내", "방 온도", "방이"),
    "팬 위치·오븐 다루기": ("치우침", "치우쳐", "한쪽", "고르지", "팬 위치", "위치", "돌려", "돌리", "선반", "열선",
                      "오븐 문", "예열"),
}


def guess_variables(text: str) -> set[str]:
    """문장에 나온 낱말로 어떤 변수 이야기인지 짐작한다. 예: "건조가 부족했어요" → {"건조·휴지·발효"}"""
    return {name for name, words in VARIABLE_KEYWORDS.items() if any(w in text for w in words)}


def canonical_variable(name: str) -> str:
    """AI가 줄여 쓴 변수 이름을 목록 이름으로. 예: "건조" → "건조·휴지·발효", "머랭" → "반죽·머랭 다루기".
    실제 시험에서 AI가 "건조·휴지·발효" 대신 "건조"라고 써서 맞는 제안까지 빠진 적이 있다. 못 맞추면 ""."""
    from .prompts import VARIABLES

    name = (name or "").strip()
    if not name or name in VARIABLES:
        return name
    for full in VARIABLES:
        parts = [p.strip() for p in full.replace("·", " ").split()]
        if name in parts or name in full:
            return full
    guessed = guess_variables(name)
    return guessed.pop() if len(guessed) == 1 else ""


def allowed_variables(cause: str, cause_variable: str) -> set[str]:
    """원인이 고칠 변수(허용 변수). 비어 있으면 검사하지 않는다는 뜻."""
    cause_variable = canonical_variable(cause_variable)
    guessed = guess_variables(cause)
    if cause_variable and cause_variable in guessed:
        return {cause_variable}
    if guessed:
        return guessed
    return {cause_variable} if cause_variable else set()


def check_cause_match(cause: str, cause_variable: str, items: list[dict]) -> tuple[list[dict], list[dict]]:
    """개선 방법이 1순위 원인을 직접 고치는 변수인지 코드로 확인한다 (v8 검문소).

    왜: 시험에서 원인은 "건조가 부족했어요"인데 제안은 "굽기 온도 150℃ → 155℃"로 따로 논 적이 있다.
    1) 원인이 고칠 변수(허용 변수)를 정한다.
       - 원인 문장 낱말로 짐작한 변수 안에 AI가 붙인 cause_variable이 있으면 그것 하나만 허용
       - AI 이름이 문장과 안 맞으면(문장은 '건조'인데 이름은 '굽기 온도') 문장 쪽을 믿는다
       - 문장으로 짐작이 안 되면 AI 이름을 믿는다. 둘 다 없으면 검사하지 않는다
    2) 개선 항목의 변수(없으면 change 문장으로 짐작)가 허용 변수가 아니면 뺀다.
    다 빠지면 개선 0개(원인만). check_improvement_numbers와 같은 방침이다.
    돌려주는 것: (남길 항목, 뺀 항목)
    """
    allowed = allowed_variables(cause, cause_variable)
    if not allowed:
        return list(items), []

    kept, dropped = [], []
    for item in items:
        variable = canonical_variable(item["variable"])
        variables = {variable} if variable else guess_variables(item["change"])
        (kept if variables & allowed else dropped).append(item)
    return kept, dropped


def check_near_success(version, items: list[dict]) -> tuple[list[dict], list[dict]]:
    """거의 성공한 기록(별점 4 이상)에서 굽기 온도를 10℃ 넘게 바꾸는 큰 변경은 뺀다 (v9).
    왜: 테스트 ver.4(거의 성공)에서 원인은 열 치우침인데 온도를 크게 내리라고 했다. 거의 다 된 기록은 작게 고친다."""
    if (getattr(version, "rating", None) or 0) < NEAR_SUCCESS_RATING:
        return list(items), []
    kept, dropped = [], []
    for item in items:
        change = item["change"]
        big = False
        if "℃" in change and ("→" in change or "->" in change):
            left, right = re.split(r"→|->", change, maxsplit=1)
            x, y = _quantities(left), _quantities(right)
            if x and y and abs(y[0][0] - x[-1][0]) > NEAR_SUCCESS_TEMP_LIMIT:
                big = True
        (dropped if big else kept).append(item)
    return kept, dropped


# 서로 반대되는 말. 제안이 태그 개선법과 반대 방향인지 볼 때 쓴다 (v9.4)
OPPOSITES = [
    (("올리", "올려", "높여", "늘리", "늘려", "늘림", "길게", "연장", "오래"),
     ("낮추", "낮춰", "줄이", "줄여", "짧게", "단축")),
    (("단단", "꼿꼿", "뻣뻣"), ("휘는", "부드럽", "무르")),
    (("차갑", "차가운", "냉장"), ("따뜻", "실온", "녹인")),
]


def _side(text: str, pair: tuple) -> int | None:
    """글이 반대말 짝 중 어느 쪽인가. 0 또는 1, 둘 다 있거나 없으면 None(판단 안 함).
    "20분 → 30분"처럼 숫자만 있으면 커졌는지 작아졌는지로 본다."""
    if pair is OPPOSITES[0] and "→" in text:
        x, y = (_quantities(part) for part in text.rsplit("→", 1))
        if x and y and x[-1][2] == y[0][2] and x[-1][0] != y[0][0]:
            return 0 if y[0][0] > x[-1][0] else 1
    first, second = (any(w in text for w in words) for words in pair)
    return None if first == second else (0 if first else 1)


def _same_target(change: str, fix: str) -> bool:
    """같은 것을 바꾸는 말인가. 변수가 같고, 개선법의 낱말(머랭, 온도, 설탕…)이 제안에도 있어야 한다.
    변수만 보면 "설탕 줄이기" 때문에 "밀가루 늘리기"까지 반대라고 잘못 본다."""
    words = {re.sub(r"(을|를|은|는|이|가|로|의)$", "", w) for w in re.findall(r"[가-힣]+", fix)}
    variables = guess_variables(fix)  # "온도 10℃ 낮추기"처럼 변수를 모르면 낱말만 본다
    return (not variables or bool(guess_variables(change) & variables)) and any(len(w) >= 2 and w in change for w in words)


def check_reference_fix(cause: str, items: list[dict], causes: list[str], fixes: list[str]) -> tuple[list[dict], list[dict]]:
    """제안이 증상 태그의 개선법과 반대이거나, 고른 원인이 아닌 다른 원인을 고치는 것이면 뺀다 (v9.4).

    왜: 시험에서 개선법은 "뿔이 살짝 휘는 단계까지만"인데 "단단한 뿔이 서는 단계까지"라고 거꾸로 말했고,
    원인은 "버터가 반죽에 흡수됨"인데 제안은 다른 원인인 "버터 양 적음"을 고치는 것이었다.
    같은 방향의 개선법이 하나라도 있으면 남긴다. 돌려주는 것: (남길 항목, 뺀 항목)
    """
    want = set(_plain(cause))
    chosen = max(causes, key=lambda c: len(set(_plain(c)) & want) / max(len(set(_plain(c))), 1), default=None)
    kept, dropped = [], []
    for item in items:
        change = item["change"]
        same = [f for f in fixes if _same_target(change, f)]
        opposite = False
        for pair in OPPOSITES:
            sides = {_side(f, pair) for f in same} - {None}
            side = _side(change, pair)
            opposite = opposite or (side is not None and bool(sides) and side not in sides)
        other_cause = any(c != chosen and _plain(c) in _plain(change) for c in causes)
        (dropped if opposite or other_cause else kept).append(item)
    return kept, dropped


def same_unit(change: str) -> str:
    """"1440분 → 48시간"처럼 화살표 앞뒤 단위가 다르면 뒤쪽 단위로 맞춘다 → "24시간 → 48시간" (v9.4)."""
    if change.count("→") != 1:
        return change
    left, right = change.split("→")
    x = re.search(r"(\d+)\s*(분|시간)(?!.*\d)", left)
    y = re.search(r"\d+\s*(분|시간)", right)
    if not x or not y or x[2] == y[1] or len(re.findall(r"\d+", left)) != 1:
        return change
    minutes = int(x[1]) * (60 if x[2] == "시간" else 1)
    if y[1] == "시간" and minutes % 60:
        return change  # 90분처럼 시간으로 딱 떨어지지 않으면 그대로 둔다
    value = minutes // 60 if y[1] == "시간" else minutes
    return f"{left[:x.start()]}{value}{y[1]}{left[x.end():]}→{right}"


def with_label(change: str, variable: str, version) -> str:
    """"0분 → 30분"처럼 숫자로 시작하면 무엇을 바꾸는지 앞에 붙인다 → "휴지 시간 0분 → 30분" (v9.4)."""
    variable = canonical_variable(variable)
    if not re.match(r"\d", change) or not variable:
        return change
    label = f"{version.rest_type or '휴지'} 시간" if variable == "건조·휴지·발효" else variable
    return f"{label} {change}"


def fallback_improvement(cause: str, cause_variable: str, knowledge: list[str], fixes: list[str] | None = None) -> str | None:
    """검문소에서 제안이 다 빠졌을 때, 참고자료의 "개선 방법:" 칸에서 원인 변수에 맞는 한 조각을 그대로 가져온다.

    왜: 실제 시험에서 원인("건조가 부족했어요")과 맞는 제안("건조 30분 → 40분")이 참고자료에 숫자가 없어서 빠지고
    원인만 남았다. 숫자를 지어내지 않으면서도 할 일을 보여 주려고, 자료에 적힌 개선 방법(예: "겉이 손에 묻지 않을
    때까지 건조")을 쓴다. 자료 문장이라 근거 문제가 없다. 맞는 조각이 없으면 None(원인만).
    v9.4: 고른 증상 태그의 개선법(fixes)을 먼저 보고, 없으면 다른 참고자료를 본다.
    """
    allowed = allowed_variables(cause, cause_variable)
    if not allowed:
        return None
    if fixes:
        found = fallback_improvement(cause, cause_variable, ["개선 방법: " + "; ".join(fixes)])
        if found:
            return found
    want = set(_plain(cause))
    best, best_score = None, -1
    for doc in knowledge:
        for line in doc.split("\n"):
            if not line.startswith("개선 방법:"):
                continue
            for piece in re.split(r";\s*", line[len("개선 방법:"):]):
                piece = piece.strip()
                if len(piece) < 4 or not (guess_variables(piece) & allowed):
                    continue
                score = len(set(_plain(piece)) & want)
                if score > best_score:
                    best, best_score = piece, score
    return best


def _plain(text: str) -> str:
    """띄어쓰기·문장부호를 뺀 글자만. '"부피 작음".'과 '부피 작음'을 같게 본다."""
    return re.sub(r"[\W_]+", "", text)


def drop_tag_clues(clues: list, tag_names: list) -> list:
    """단서 중 증상 태그 이름을 그대로 옮긴 것은 뺀다 (v7 안전망). 태그는 결과 모양이지 만든 과정 단서가 아니다."""
    tags = {_plain(name) for name in tag_names}
    return [c for c in clues if _plain(c) not in tags]


# 숫자 하나 또는 범위(26~28) + 단위. 단위까지 맞아야 근거로 본다("50%"는 "50분"의 근거가 아니다)
_QUANTITY = re.compile(r"(\d+(?:\.\d+)?)(?:\s*[~∼\-]\s*(\d+(?:\.\d+)?))?\s*(℃|°C|시간|분|초|kg|g|ml|%|cm|mm|개)?")


def _quantities(text: str) -> list[tuple[float, float, str]]:
    """글 속의 숫자를 (작은 값, 큰 값, 단위) 목록으로. 범위가 아니면 두 값이 같다. 단위가 없으면 ''."""
    found = []
    for low, high, unit in _QUANTITY.findall(text):
        found.append((float(low), float(high or low), "℃" if unit == "°C" else unit))
    return found


def _supported(y: float, unit: str, x: float | None, evidence: list) -> bool:
    """숫자 y(단위 unit)가 참고자료에 있는가. 같은 단위로 그대로 있거나, 같은 단위 범위(26~28℃) 안이면 근거가 있다고 본다.
    온도(℃) 줄은 "5~10℃ 낮추기"처럼 바꾸는 폭만 적힌 자료가 많아서, 바꾼 폭(x와 y의 차이)이 있어도 인정한다."""
    def found(value):
        return any((not unit or u == unit) and low <= value <= high for low, high, u in evidence)
    if found(y):
        return True
    return unit == "℃" and x is not None and found(abs(y - x))


def check_improvement_numbers(improvements: list[str], knowledge: list[str]) -> tuple[list[str], list[str]]:
    """개선 줄 중 근거 없는 숫자가 있는 줄을 뺀다 (v7 코드 검문소).

    왜: 지시서에 "참고자료에 없는 숫자는 쓰지 마"라고 적어도 AI가 숫자를 지어낼 때가 있다
    (시험에서 참고자료에 없는 "2차 발효 40분 → 50분"). 그래서 코드가 한 번 더 확인한다.
    - "X → Y" 모양 줄만 본다. Y(화살표 오른쪽) 숫자가 같은 단위로 [참고자료]에 없으면 그 줄을 뺀다.
      (시험에서 "굽는 시간의 50%"가 "50분"의 근거로 잘못 통과한 적이 있어서 단위까지 맞춘다)
      Y는 참고자료에서 가져오라고 지시서 3번에 적었으므로, 사용자 기록 숫자는 근거로 치지 않는다.
    - 화살표 없는 줄(예: "막이 생길 때까지 치대세요")은 그대로 둔다.
    - 다 빠져도 되살리지 않는다. 개선 0개로 원인만 보여 주는 게 지어낸 숫자를 보여 주는 것보다 안전하다
      (시험에서 "5분 → 10분", "50분 → 60분" 두 줄이 다 빠질 때 원래 답으로 되돌려 숫자가 그대로 나간 적이 있다).
      개선 0개는 지시서 규칙 8번과 parse_analysis_result(개선 0~2개)가 원래 허용하는 모양이다.
    돌려주는 것: (남길 줄, 뺀 줄)
    """
    text = "\n".join(knowledge)
    evidence = _quantities(text)
    # v9.4: "시간을 1~2분 늘림"처럼 시간을 바꾸는 폭이 적혀 있으면 "14분 → 16분"의 근거로 본다
    widths = [_quantities(w)[0] for w in re.findall(r"\d+(?:\s*[~∼\-]\s*\d+)?\s*분\s*(?:늘|줄|연장|단축)", text)]

    kept, dropped = [], []
    for line in improvements:
        arrow = "→" if "→" in line else ("->" if "->" in line else None)
        if arrow is None:
            kept.append(line)
            continue
        left, right = line.rsplit(arrow, 1)
        left_values = _quantities(left)
        x = left_values[-1][0] if left_values else None
        ok = all(
            _supported(y, unit, x, evidence)
            or (unit == "분" and x is not None and any(low <= abs(y - x) <= high for low, high, _ in widths))
            for low, high, unit in _quantities(right) for y in (low, high)
        )
        (kept if ok else dropped).append(line)

    return kept, dropped


def analyze_version(version) -> dict:
    """버전 하나를 분석한다. 버튼 1번 = 이 함수 1번 (도연님 [BE] 분석 API에서 부른다).

    순서: 검색어 → 참고자료 찾기(RAG) → 사진 준비 → 주문서 → GMS 1회 호출 → 답 검사
    돌려주는 것 (저장은 [BE]에서):
      결과:   {"type": "result", "cause", "improvements", "clues", "sources", "model", "prompt_version", "usage"}
      되묻기: {"type": "question", "question", "clues", "sources", "model", "prompt_version", "usage"}  ← 저장하지 않는다
      photo_count = AI에게 실제로 보낸 사진 수 (OVENOTE-94), photo_ids = 그 사진들의 id (OVENOTE-92, 화면에 보여 줌)
      clues = AI가 기록에서 찾은 단서(v3). 저장용은 아니고 시험·디버깅용
      improvement_items = 개선마다 {variable, change, reason} (v8). dropped_improvements = 검문소에서 뺀 줄
    """
    # 함수 안에서 불러오는 이유: 테스트에서 가짜로 바꿔 끼우기 쉽게
    from .llm import analysis_model, chat_json
    from .photos import encode_photo_items
    from .prompts import ANALYSIS_SYSTEM, PROMPT_VERSION
    from .rag import KnowledgeUnavailable, build_query, search_knowledge, seed_ids

    account = version.page.user  # AI 가계부(OVENOTE-39)에 "누가 썼나"로 적힌다
    try:
        knowledge = search_knowledge(
            build_query(version), menu=version.page.menu.name, pinned_ids=seed_ids(version), account=account,
        )
    except KnowledgeUnavailable:
        knowledge = []  # 벡터DB가 없어도 분석은 한다. 지시서 6번(지어내지 마)이 있어서 근거 없으면 되묻기 쉽다

    photo_items = encode_photo_items(version)  # 앞 2장. 사진이 없으면 빈 목록
    images = [url for _, url in photo_items]
    data, usage = chat_json(
        ANALYSIS_SYSTEM, build_analysis_input(version, knowledge, len(images)), model=analysis_model(), account=account, images=images,
    )
    result = parse_analysis_result(data)
    clues = [c for c in data.get("clues", []) if isinstance(c, str)] if isinstance(data.get("clues"), list) else []
    clues = drop_tag_clues(clues, [t.name for t in version.symptoms.all()])
    photo_symptoms = read_photo_symptoms(data, version) if images else []
    dropped = []
    if result["type"] == "result":
        # 검문소 1: 원인과 같은 변수인가 (v8) → 검문소 2: 숫자에 근거가 있나 (v6.1)
        items, off_cause = check_cause_match(result["cause"], result["cause_variable"], result["improvement_items"])
        items, too_big = check_near_success(version, items)  # 검문소 1.5 (v9): 거의 성공이면 큰 변경 빼기
        fixes = tag_values(version, "fixes")
        items, against = check_reference_fix(result["cause"], items, tag_values(version, "causes"), fixes)  # v9.4
        numbers_ok, no_evidence = [], []
        for item in items:  # v9.1: 직전 버전 값도 근거, v9.2: 같은 변수 값만
            variable = canonical_variable(item["variable"]) or canonical_variable(result["cause_variable"])
            ok, bad = check_improvement_numbers([item["change"]], knowledge + previous_evidence(version, variable))
            numbers_ok += ok
            no_evidence += bad
        result["improvement_items"] = [
            {**i, "change": with_label(same_unit(i["change"]), i["variable"] or result["cause_variable"], version)}
            for i in items if i["change"] in numbers_ok]
        result["improvements"] = [i["change"] for i in result["improvement_items"]]
        dropped = [i["change"] for i in off_cause + too_big + against] + no_evidence
        if dropped and not result["improvements"]:
            # 검문소 3 (v8.1): 다 빠졌으면 참고자료의 개선 방법 중 원인 변수에 맞는 한 조각으로 채운다
            fallback = fallback_improvement(result["cause"], result["cause_variable"], knowledge, fixes)
            if fallback:
                result["improvements"] = [fallback]
                result["improvement_items"] = [{"variable": "", "change": fallback, "reason": "참고자료의 개선 방법"}]
        # v9.2: 검문소를 다 지난 뒤에 붙인다(증상 낱말이 원인 변수 짐작에 섞이지 않게)
        result["cause"] = add_photo_symptoms(result["cause"], photo_symptoms)
        result["cause"] = add_ingredient_warning(result["cause"], result["cause_variable"], version)
    return {
        **result, "clues": clues, "photo_symptoms": photo_symptoms, "dropped_improvements": dropped, "sources": knowledge, "photo_count": len(images),
        "photo_ids": [pk for pk, _ in photo_items],
        "model": usage["model"], "prompt_version": PROMPT_VERSION, "usage": usage,
    }
