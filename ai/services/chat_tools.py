"""챗봇 도구 5개 (OVENOTE-107).

요리사가 필요할 때만 냉장고·레시피북·온도계를 꺼내 쓰듯, 챗봇도 필요할 때만 도구를 쓴다.
  TOOLS    = AI에게 보여 주는 도구 설명서 (OpenAI tools 형식)
  run_tool = AI가 "이 도구를 이렇게 써 줘"라고 하면 우리 코드가 실제로 실행하는 곳

가장 중요한 약속: 기록 도구는 "묻는 사람 본인"의 기록만 본다 (_my_versions).
남의 글은 공개 글이라도 섞지 않는다. 섞이면 챗봇이 남의 기록을 내 기록처럼 말할 수 있다.
"""
import json
import logging

from django.utils import timezone

logger = logging.getLogger(__name__)

MAX_RESULT_CHARS = 1500  # 도구 결과 1개의 최대 글자 수. 길면 AI에게 보내는 토큰(크레딧)이 늘어난다
SEARCH_COUNT = 4         # 자료 검색 결과 수
SEARCH_TEXT_CHARS = 300  # 자료 1개에서 보내는 글자 수
HISTORY_DEFAULT = 3      # 내 기록 기본 개수
HISTORY_MAX = 5          # 내 기록 최대 개수
NOT_MINE = "내 기록에서 찾을 수 없어요"

# 자료 종류: AI에게 보이는 이름 → 벡터DB에 적힌 source 값 (data/scripts/ncs/build_index.py)
SOURCES = {"seed": "팀 시드", "ncs": "NCS 학습모듈", "textbook": "재료 교재"}


def _tool(name, description, properties=None, required=()):
    return {"type": "function", "function": {
        "name": name,
        "description": description,
        "parameters": {"type": "object", "properties": properties or {}, "required": list(required)},
    }}


TOOLS = [
    _tool(
        "search_baking_knowledge",
        "제과제빵 지식자료(팀이 정리한 실패 원인·해결법, NCS 학습모듈, 재료 교재)에서 질문과 뜻이 가까운 내용을 찾는다. "
        "원인이나 방법에 근거가 필요할 때 쓴다.",
        {
            "query": {"type": "string", "description": "찾을 내용. 예: '마카롱 피에가 안 생기는 이유'"},
            "source": {"type": "string", "enum": list(SOURCES),
                       "description": "자료 종류를 좁힐 때만. seed=실패 원인·해결법, ncs=NCS 학습모듈, textbook=재료 교재"},
        },
        ["query"],
    ),
    _tool(
        "get_my_bake_history",
        "사용자 본인의 지난 베이킹 기록을 최근 것부터 짧게 본다. '지난번', '전에', '내 기록' 같은 말이 나오면 쓴다.",
        {
            "menu": {"type": "string", "description": "메뉴 이름으로 좁힐 때. 예: '마카롱'"},
            "symptom": {"type": "string", "description": "실패 증상으로 좁힐 때. 예: '피에 없음'"},
            "limit": {"type": "integer", "minimum": 1, "maximum": HISTORY_MAX,
                      "description": f"몇 개 볼지 (기본 {HISTORY_DEFAULT}, 최대 {HISTORY_MAX})"},
        },
    ),
    _tool(
        "get_my_version_detail",
        "사용자 본인의 기록 하나를 재료·과정까지 자세히 본다. version_id는 get_my_bake_history 결과에서 얻는다.",
        {"version_id": {"type": "integer", "description": "기록 번호"}},
        ["version_id"],
    ),
    _tool(
        "calculate_ingredient_amounts",
        "재료 양을 줄이거나 늘렸을 때의 새 양을 정확히 계산한다. 재료 양을 바꾸라고 숫자로 말하기 전에 반드시 쓴다. "
        "여러 재료(예: 황설탕과 설탕)를 함께 바꾸면 지금 비율대로 나눠 준다. change, new_total, percent 중 하나만 쓴다.",
        {
            "ingredients": {
                "type": "array", "description": "바꿀 재료와 지금 양. 단위가 같은 것끼리만",
                "items": {"type": "object", "properties": {
                    "name": {"type": "string"}, "amount": {"type": "number", "description": "지금 양"}},
                    "required": ["name", "amount"]},
            },
            "unit": {"type": "string", "description": "단위 (기본 g)"},
            "change": {"type": "number", "description": "합쳐서 바꿀 양. 줄이면 음수. 예: 모두 합쳐 5g 줄이면 -5"},
            "new_total": {"type": "number", "description": "바꾼 뒤 합계"},
            "percent": {"type": "number", "description": "바꿀 비율(%). 줄이면 음수"},
        },
        ["ingredients"],
    ),
    _tool(
        "get_current_weather",
        "지금 기온과 습도를 본다(서울 기준). 오늘 날씨가 반죽·건조·발효에 주는 영향을 말할 때 쓴다.",
    ),
]


# ---- 내 기록 ----

def _my_versions(user):
    """묻는 사람 본인의 버전만. 모든 기록 도구는 반드시 여기서 시작한다 (visible_to를 쓰면 남의 공개 글이 섞인다)."""
    from bakings.models import Version

    return (
        Version.objects.filter(page__user=user)
        .select_related("page__menu", "analysis")
        .prefetch_related("symptoms")
    )


def _short(text, limit) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def version_summary(version) -> dict:
    """기록 1개 요약. 챗봇이 내 기록을 말할 때 쓰는 기본 모양."""
    rest = f"{version.rest_type or '휴지'} {version.rest_minutes}분" if version.rest_minutes else "휴지 없음"
    summary = {
        "version_id": version.id,
        "menu": version.page.menu.name,
        "page_title": version.page.title,
        "version": f"ver{version.version_no}",
        "bake": f"설정 {version.oven_temp}℃, {version.bake_minutes}분",
        "rest": rest,
        "symptoms": [tag.name for tag in version.symptoms.all()],
        "rating": version.rating,
        "date": timezone.localtime(version.created_at).date().isoformat(),
    }
    if version.symptom_text.strip():  # 사용자가 직접 적은 단서("비 오는 날 건조 15분만…")를 목록에서도 보게 짧게 넣는다
        summary["symptom_text"] = _short(version.symptom_text, 80)
    analysis = getattr(version, "analysis", None)  # 아직 AI 분석을 안 받았으면 없다
    if analysis is not None:
        summary["ai_cause"] = analysis.cause
        summary["ai_improvements"] = analysis.improvements
    return summary


def get_my_bake_history(user, menu=None, symptom=None, limit=HISTORY_DEFAULT):
    versions = _my_versions(user).order_by("-created_at", "-id")
    if menu:
        versions = versions.filter(page__menu__name__icontains=str(menu).strip())
    if symptom:
        versions = versions.filter(symptoms__name__icontains=str(symptom).strip()).distinct()
    limit = max(1, min(int(limit or HISTORY_DEFAULT), HISTORY_MAX))
    items = [version_summary(v) for v in versions[:limit]]
    return {"versions": items} if items else {"versions": [], "note": "조건에 맞는 내 기록이 없어요"}


def get_my_version_detail(user, version_id):
    version = _my_versions(user).filter(pk=int(version_id)).first()
    if version is None:  # 남의 기록이든 없는 번호든 똑같이 답한다 (있는지조차 알려 주지 않는다)
        return {"error": NOT_MINE}
    from .analysis import _ingredient_line

    return {
        **version_summary(version),
        "ingredients": [_ingredient_line(item) for item in version.ingredients],
        "steps": [_short(step, 80) for step in version.steps],
        "room": {"temperature": version.temperature, "humidity": version.humidity},
        "symptom_text": _short(version.symptom_text, 200),
        "additional_info": _short(version.additional_info, 200),
    }


# ---- 지식자료 검색과 날씨 ----

def search_baking_knowledge(user, query, source=None):
    from .rag import KnowledgeUnavailable, search_documents

    query = str(query or "").strip()
    if not query:
        return {"error": "찾을 내용(query)이 비어 있어요"}
    if source is not None and source not in SOURCES:
        return {"error": f"source는 {', '.join(SOURCES)} 중 하나여야 해요"}
    try:
        docs = search_documents(query, k=SEARCH_COUNT, source=SOURCES.get(source), account=user)
    except KnowledgeUnavailable:
        return {"error": "지식자료를 지금 열 수 없어요"}
    return {"documents": [
        {"id": d["id"], "title": d["title"], "text": _short(d["text"], SEARCH_TEXT_CHARS)} for d in docs
    ]}


def get_current_weather(user):
    from bakings.weather import DEFAULT_LOCATION, WeatherUnavailable, current_weather

    # 사용자 위치는 아직 저장하지 않아서 기본 지역(서울)으로 본다
    try:
        data = current_weather(*DEFAULT_LOCATION)
    except WeatherUnavailable:
        return {"error": "지금은 날씨를 가져올 수 없어요"}
    return {"location": "서울(기본 지역)", "temperature": data["temperature"], "humidity": data["humidity"]}


# ---- 재료 양 계산 ----

def calculate_ingredient_amounts(user, ingredients, unit="g", change=None, new_total=None, percent=None):
    """재료 양을 바꾼 결과를 코드가 계산한다. AI는 이 숫자를 그대로 말하기만 한다.

    왜: 진짜 AI 시험에서 몽실이가 "설탕류를 10g 줄여 황설탕 70g, 설탕 20g으로"라고 했다. 실제로는 20g이 준다.
    """
    from ai.chat_draft import split_by_ratio

    amounts = {}
    for item in ingredients if isinstance(ingredients, list) else []:
        name = str(item.get("name") or "").strip() if isinstance(item, dict) else ""
        amount = float(item.get("amount") or 0) if name else 0
        if not name or name in amounts or not 0 < amount <= 100000:
            return {"error": "재료마다 이름과 지금 양(0보다 큰 숫자)을 한 번씩만 넣어 주세요"}
        amounts[name] = int(amount) if amount.is_integer() else amount
    given = [v for v in (change, new_total, percent) if v is not None]
    if not amounts or len(given) != 1:
        return {"error": "재료와, change·new_total·percent 중 하나만 넣어 주세요"}

    before = sum(amounts.values())
    if new_total is not None:
        after = float(new_total)
    elif change is not None:
        after = before + float(change)
    else:
        after = before * (1 + float(percent) / 100)
    if not 0 <= after <= 100000:
        return {"error": "바꾼 뒤 양이 0보다 작거나 너무 커요"}
    whole = all(isinstance(v, int) for v in amounts.values()) and (percent is not None or after.is_integer())
    after = round(after) if whole else round(after, 1)  # 저울로 잴 수 있게 1g(소수 기록이면 0.1g) 단위로

    parts = split_by_ratio(after, amounts)
    gap = round(after - before, 1)
    move = "그대로예요" if not gap else f"{abs(gap):g}{unit} {'줄어요' if gap < 0 else '늘어요'}"
    return {
        "total": f"{before:g}{unit} → {after:g}{unit} ({move})",
        "ingredients": [f"{name} {amount:g}{unit} → {parts[name]:g}{unit}" for name, amount in amounts.items()],
        "note": "이 숫자를 그대로 말하세요. 다시 계산하지 마세요.",
    }


# ---- AI가 부르면 실행하기 ----

RUNNERS = {
    "search_baking_knowledge": search_baking_knowledge,
    "get_my_bake_history": get_my_bake_history,
    "get_my_version_detail": get_my_version_detail,
    "calculate_ingredient_amounts": calculate_ingredient_amounts,
    "get_current_weather": get_current_weather,
}


def _fit(result: dict) -> dict:
    """결과가 MAX_RESULT_CHARS를 넘으면 목록 끝에서부터 덜어 낸다. 그래도 길면 글자로 자른다."""
    def size(data):
        return len(json.dumps(data, ensure_ascii=False))

    for key in ("documents", "versions"):
        items = result.get(key)
        while isinstance(items, list) and len(items) > 1 and size(result) > MAX_RESULT_CHARS:
            items.pop()
            result["note"] = "길어서 일부만 보여 줘요"
    if size(result) > MAX_RESULT_CHARS:
        result = {"text": json.dumps(result, ensure_ascii=False)[:MAX_RESULT_CHARS], "note": "길어서 잘랐어요"}
    return result


def run_tool(name, args, user) -> dict:
    """AI가 고른 도구를 실행한다. 어떤 실수가 와도 예외 대신 {"error": ...}를 돌려줘서 대화가 끊기지 않게 한다.

    args: AI가 보낸 인자. JSON 글자({"menu": "마카롱"})로 와도, dict로 와도 된다.
    """
    runner = RUNNERS.get(name)
    if runner is None:
        return {"error": f"없는 도구예요: {name}"}
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except ValueError:
            return {"error": "도구 인자가 JSON이 아니에요"}
    if not isinstance(args, dict):
        return {"error": "도구 인자는 {이름: 값} 모양이어야 해요"}
    try:
        result = runner(user, **args)
    except (TypeError, ValueError) as e:  # 없는 인자 이름, 숫자가 아닌 version_id 등
        logger.warning("챗봇 도구 인자 오류(%s): %s", name, e)
        return {"error": "도구 인자가 잘못됐어요"}
    return _fit(result)
