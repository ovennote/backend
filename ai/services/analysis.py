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
    if version.rest_minutes:
        lines.append(f"{version.rest_type or '휴지'}: {version.rest_minutes}분")
    if version.temperature is not None or version.humidity is not None:
        temp = f"{version.temperature:g}℃" if version.temperature is not None else "모름"
        hum = f"{version.humidity:g}%" if version.humidity is not None else "모름"
        lines.append(f"작업 환경(방): 기온 {temp}, 습도 {hum}")
    goal = version.goal or version.page.goal
    if goal:
        lines.append(f"목표: {goal}")
    tags = [t.name for t in version.symptoms.all()]
    lines.append("실패 증상 태그: " + (", ".join(tags) or "없음"))
    lines.append(f"증상 설명: {version.symptom_text}")
    if version.additional_info:
        lines.append(f"추가 정보: {version.additional_info}")
    return "\n".join(lines)


def get_oven_offset(user) -> int:
    """오븐 보정값(OVENOTE-66). 오븐 성향을 아직 안 적은 사람은 0."""
    oven = getattr(user, "oven", None)  # OneToOne이 없으면 예외 대신 None
    return oven.temp_offset if oven else 0


def build_analysis_input(version, knowledge: list[str], photo_count: int = 0) -> str:
    """AI에게 보낼 주문서(user 메시지). 칸 이름은 prompts.py 지시서와 똑같이 맞춘다."""
    offset = get_oven_offset(version.page.user)
    real = version.oven_temp + offset
    photos = f"[사진]\n{photo_count}장 첨부\n\n" if photo_count else ""  # 없으면 칸을 아예 뺀다
    refs = "\n".join(f"- {k}" for k in knowledge) or "- 관련 자료 없음"
    return (
        f"[버전 정보]\n{build_version_info(version)}\n\n"
        f"[오븐 보정값]\n{offset:+d}℃ (설정 {version.oven_temp}℃ → 실제 약 {real}℃)\n\n"
        f"{photos}"
        f"[참고자료]\n{refs}"
    )


class AnalysisFormatError(Exception):
    """AI 답이 지시서 [답변 형식]과 다를 때. 저장하면 화면이 깨지니 여기서 막는다."""


def parse_analysis_result(data: dict) -> dict:
    """AI 답 검사. 약속한 두 모양 중 하나면 깨끗하게 정리해서 돌려준다.

    결과: {"type": "result", "cause": str, "improvements": [str, ...]}  (개선 0~2개, 규칙 2·8)
    되묻기: {"type": "question", "question": str}
    """
    if not isinstance(data, dict):
        raise AnalysisFormatError("답이 JSON 객체가 아닙니다.")
    kind = data.get("type")

    if kind == "result":
        cause = data.get("cause")
        improvements = data.get("improvements", [])
        if not isinstance(cause, str) or not cause.strip():
            raise AnalysisFormatError("cause가 비어 있습니다.")
        if not isinstance(improvements, list) or not all(isinstance(i, str) for i in improvements):
            raise AnalysisFormatError("improvements는 글자 목록이어야 합니다.")
        improvements = [i.strip() for i in improvements if i.strip()]
        if len(improvements) > 2:
            raise AnalysisFormatError("개선 방법이 2개를 넘었습니다.")
        return {"type": "result", "cause": cause.strip(), "improvements": improvements}

    if kind == "question":
        question = data.get("question")
        if not isinstance(question, str) or not question.strip():
            raise AnalysisFormatError("question이 비어 있습니다.")
        return {"type": "question", "question": question.strip()}

    raise AnalysisFormatError(f"알 수 없는 type: {kind!r}")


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
    evidence = _quantities("\n".join(knowledge))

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
    """
    # 함수 안에서 불러오는 이유: 테스트에서 가짜로 바꿔 끼우기 쉽게
    from .llm import chat_json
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
        ANALYSIS_SYSTEM, build_analysis_input(version, knowledge, len(images)), account=account, images=images,
    )
    result = parse_analysis_result(data)
    clues = [c for c in data.get("clues", []) if isinstance(c, str)] if isinstance(data.get("clues"), list) else []
    clues = drop_tag_clues(clues, [t.name for t in version.symptoms.all()])
    dropped = []
    if result["type"] == "result":
        result["improvements"], dropped = check_improvement_numbers(result["improvements"], knowledge)
    return {
        **result, "clues": clues, "dropped_improvements": dropped, "sources": knowledge, "photo_count": len(images),
        "photo_ids": [pk for pk, _ in photo_items],
        "model": usage["model"], "prompt_version": PROMPT_VERSION, "usage": usage,
    }
