"""NCS 학습모듈 PDF → 기본 레시피 JSON (OVENOTE-141). GMS(AI)는 쓰지 않고 코드로만 뽑는다.

실행 (data 폴더에서): python -m scripts.ncs.extract_recipes
입력: data/raw/ncs_pdf/*.pdf   (git에는 없다. 팀원 PC에만 있음)
결과: data/processed/recipes_ncs_ko.json   (git에 올린다 → load_recipes 가 서버에서 읽는다)

어떻게 뽑나
- 재료: PDF 쪽의 배합표 글(재료 · 비율(%) · 무게(g))을 읽는다.
  무게는 "기준 재료(비율 100%) 무게 × 비율 ÷ 100"으로 코드가 다시 계산한다.
  기준 무게는 그 배합표에 적힌 100% 재료의 무게(= NCS 실습 1배합)를 그대로 쓴다. 예: 파운드케이크 박력분 800g.
  계산값과 PDF 무게가 2% 안에서 같으면 PDF 무게(학습모듈이 반올림한 값, 예: 슈 버터 67% → 200g)를 쓰고,
  2% 넘게 다르면 계산값을 쓰고 grams_mismatch 로 남겨 사람이 확인하게 한다.
  "물30120"처럼 글자가 붙어 나온 줄은 "비율 × 기준 ÷ 100 = 무게"가 맞는 자리에서 끊는다.
- 과정: 혼합·정형·굽기 학습모듈의 '수행 순서' 번호 문장(1. 2. …)을 그대로 모은다. 그림 설명·체크리스트는 뺀다.
- 굽기: 굽기 학습모듈 문장에서 윗불·아랫불 온도와 시간을 코드로 찾는다.
  가정용 오븐은 위아래 온도가 같아서 ovenTemp 는 (윗불+아랫불)÷2 를 5℃ 단위로 반올림한 값으로 쓴다.
  범위(25∼30분, 190∼200℃)는 가운데 값.
- 사람이 직접 넣은 값은 hand_fixes 에 이유와 함께 적는다.

출처 표시: 각 레시피에 학습모듈 이름·코드·쪽을 남긴다(교육부 · 한국직업능력개발원 NCS 학습모듈).
서비스에서 보여 줄 때 source_name(학습모듈 이름)을 함께 표시한다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..common.config import PROCESSED_DIR, RAW_DIR

PDF_DIR = RAW_DIR / "ncs_pdf"
OUT = PROCESSED_DIR / "recipes_ncs_ko.json"
NCS_URL = "https://www.ncs.go.kr"
MISMATCH = 0.02  # PDF 무게와 계산 무게가 2% 넘게 다르면 표시

# 학습모듈 코드 끝 4자리 → PDF 파일
MODULES = {"0101": "제과_LM2102010101_과자류제품+개발.pdf",
           "0102": "제과_LM2102010102_과자류제품+재료+혼합.pdf",
           "0103": "제과_LM2102010103_과자류제품+반죽+정형.pdf",
           "0104": "제과_LM2102010104_과자류제품+반죽+익힘.pdf"}

# 레시피마다 어느 쪽을 읽을지. table=(모듈, 쪽, 배합표 이름 | None=g표), steps=[(모듈, [쪽], 시작 문장, 끝 문장|None)]
# bake=(모듈, [쪽], 시작 문장). menu 는 우리 메뉴와 분명히 같을 때만(아니면 None = 기타)
RECIPES = [
    dict(title="오트밀 레이즌 쿠키", menu=None, servings="18개",
         tables=[("0101", 38, None, "")],
         steps=[("0101", [38], "[조리법", "[제조 시")],
         bake=("0101", [38], "오븐 온도")),
    dict(title="파운드케이크", menu="파운드케이크",
         tables=[("0102", 22, "파운드케이크 배합표", "")],
         steps=[("0102", [22], "크림법으로 반죽한다", None)],
         bake=("0104", [18], "파운드케이크 굽기 준비와 굽기를 한다")),
    dict(title="버터쿠키", menu=None,
         tables=[("0102", 24, "버터 쿠키 배합표", "")],
         steps=[("0102", [24, 25], "크림법으로 반죽을 한다", None),
                ("0103", [50], "짜내는 쿠키의 반죽을 정형한다", "냉장(냉동) 쿠키의 반죽을 정형한다")],
         bake=("0104", [31], "버터쿠키 굽기 준비와 굽기를 한다")),
    dict(title="과일케이크", menu=None,
         tables=[("0102", 26, "과일케이크 배합표", "")],
         steps=[("0102", [27, 28], "복합법으로 반죽을 한다", None)],
         bake=("0104", [21], "과일파운드케이크 굽기 준비와 굽기를 한다")),
    dict(title="마들렌", menu="마들렌",
         tables=[("0102", 30, "마들렌 배합표", "")],
         steps=[("0102", [30, 31], "1단계법으로 반죽한다", None)],
         bake=("0104", [37], "마들렌 굽기 준비와 굽기를 한다")),
    dict(title="버터스펀지케이크(공립법)", menu="제누와즈",
         tables=[("0102", 40, "버터스펀지케이크 배합표(공립법)", "")],
         steps=[("0102", [41], "공립법으로 반죽한다", None)],
         bake=("0104", [28], "버터스펀지케이크 굽기 준비와 굽기를 한다")),
    dict(title="버터스펀지케이크(별립법)", menu=None,
         tables=[("0102", 43, "버터스펀지케이크 배합표(별립법)", "")],
         steps=[("0102", [43, 44], "별립법으로 반죽을 한다", None)],
         bake=("0104", [28], "버터스펀지케이크 굽기 준비와 굽기를 한다")),
    dict(title="시폰케이크", menu="시폰케이크",
         tables=[("0102", 46, "시폰케이크 배합표", "")],
         steps=[("0102", [46, 47], "시퐁법으로 반죽한다", None)],
         bake=("0104", [26], "시폰케이크 굽기 준비와 굽기를 한다")),
    dict(title="마카롱(이탤리언 머랭)", menu="마카롱",
         tables=[("0102", 48, "마카롱 배합표", "")],
         steps=[("0102", [49], "반죽을 한다", None),
                ("0103", [50], "마카롱 쿠키의 반죽을 정형한다", None)],
         bake=("0104", [35], "마카롱(이탤리언 머랭) 굽기 준비와 굽기를 한다"),
         rest=("건조", 30, 40)),
    dict(title="슈", menu="슈",
         tables=[("0102", 99, "슈 반죽 배합표", "")],
         steps=[("0102", [99, 100], "슈 반죽을 제조한다", None)],
         bake=("0104", [43], "슈 굽기 준비와 굽기를 한다")),
    dict(title="아몬드 타르트", menu="타르트",
         tables=[("0102", 101, "타르트 반죽 배합표", ""), ("0102", 75, "아몬드크림 배합표", "[필링] ")],
         steps=[("0102", [102], "타르트 반죽을 제조한다", None),
                ("0102", [75, 76], "아몬드크림을 제조한다", None),
                ("0103", [71, 72], "타르트의 반죽을 정형한다", None)],
         bake=("0104", [44], "아몬드타르트 굽기 준비와 굽기를 한다"),
         rest=("휴지", 60, 120)),
    dict(title="밤과자", menu=None,
         tables=[("0102", 103, "밤과자 반죽 배합표", "")],
         steps=[("0102", [104], "밤과자 반죽을 제조한다", None),
                ("0103", [73, 74], "밤과자의 반죽을 정형한다", "캐러멜 색소를 바른다")],
         bake=("0104", [45], "밤과자 굽기 준비와 굽기를 한다"),
         rest=("휴지", 20, 30),
         extra_ingredients=[{"name": "[필링] 흰 앙금", "amount": None, "unit": "개당 40g"}],
         hand_fixes=["배합표에 없는 흰 앙금을 정형 과정(반죽정형 74쪽 '흰 앙금(40g)')에서 가져와 [필링]으로 추가"]),
    dict(title="치즈케이크", menu=None,
         tables=[("0102", 109, "치즈케이크 반죽 배합표", "")],
         steps=[("0102", [109], "치즈케이크 반죽을 제조한다", None)],
         bake=("0104", [61], "치즈케이크 굽기 준비와 굽기를 한다")),
]

CIRCLED = re.compile("[\U000F02B1-\U000F02BA]")  # PDF의 ①②③ (사용자 정의 글자)
HEADING_END_WORDS = ("체크리스트", "반죽의 온도", "반죽 온도", "비중을", "비중 을")
NUM = r"\d+(?:\.\d+)?"


def module_name(code: str) -> str:
    stem = Path(MODULES[code]).stem  # 제과_LM2102010102_과자류제품+재료+혼합
    _, lm, name = stem.split("_", 2)
    return f"{name.replace('+', ' ')}({lm})"


def mid(low: float, high: float | None) -> float:
    return low if high is None else (low + high) / 2


def half_up(x: float) -> int:
    return int(x + 0.5)


def round5(x: float) -> int:
    return int(x / 5 + 0.5) * 5


# ── 재료 ─────────────────────────────────────────────────────────────

def _split_glued(name_digits: str, base: float | None):
    """'물30120' → ('물', 30, 120). 비율×기준÷100 = 무게가 맞는 자리에서 끊는다."""
    m = re.match(r"^(\D+?)(\d[\d.]*)$", name_digits)
    if not m or base is None:
        return None
    name, digits = m.group(1).strip(), m.group(2)
    for cut in range(1, len(digits)):
        pct_s, g_s = digits[:cut], digits[cut:]
        try:
            pct, grams = float(pct_s), float(g_s)
        except ValueError:
            continue
        if grams and abs(pct * base / 100 - grams) <= max(1, grams * MISMATCH):
            return name, pct, grams
    return None


def parse_percent_table(text: str, caption: str):
    """'재료 비율(%) 무게(g)' 표 → [(이름, 비율, PDF 무게)], 섹션 이름(예: 이탤리언 머랭)은 뒤 재료에 붙인다."""
    end = text.index(caption)
    start = text.rfind("비율(%)", 0, end)
    lines = text[start:end].splitlines()[1:]
    rows, section, base = [], "", None
    row_re = re.compile(rf"^(?:\d+\s*)?(.+?)\s*({NUM})\s+([\d,]+(?:\.\d+)?)(?:\(.*\))?\s*$")
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith(("합계", "계 ", "<표")):
            continue
        m = row_re.match(line)
        if m:
            name, pct, grams = m.group(1).strip(), float(m.group(2)), float(m.group(3).replace(",", ""))
        else:
            glued = _split_glued(re.sub(r"^\d+\s*", "", line), base)
            if not glued:
                section = line  # 숫자 없는 줄 = 섹션 이름 (예: '이탤리언 머랭')
                continue
            name, pct, grams = glued
        name = re.sub(r"^\d+\s*", "", name)
        if section:
            name = f"{name}({section.replace('이탤리언 ', '')})"
        if base is None and pct == 100:
            base = grams
        rows.append((name, pct, grams))
    return rows, base


def parse_gram_table(text: str):
    """'무염 버터 260 g 오트밀 300 g' 처럼 두 칸짜리 g 표 → [(이름, None, 무게)]"""
    start = text.index("재   료   명")
    end = text.index("[조리법")
    rows = []
    for line in text[start:end].splitlines()[1:]:
        for name, grams in re.findall(r"([가-힣][가-힣 ]*?)\s*(\d+)\s*g\b", line):
            rows.append((name.strip(), None, float(grams)))
    return rows


def ingredients_from(pages, tables):
    out, mismatches, basis = [], [], []
    for code, page, caption, prefix in tables:
        text = pages[code][page - 1]
        if caption is None:
            rows, base = parse_gram_table(text), None
        else:
            rows, base = parse_percent_table(text, caption)
            if base is None:
                raise ValueError(f"{caption}: 비율 100% 기준 재료가 없습니다")
            basis.append(f"{rows[0][0]} {base:g}g" if rows[0][1] == 100 else f"기준 {base:g}g")
        for name, pct, printed in rows:
            grams = printed if pct is None else round(pct * base / 100, 1)
            if pct is not None and abs(grams - printed) > max(1, printed * MISMATCH):
                mismatches.append({"name": name, "percent": pct, "pdf_grams": printed, "computed": grams})
            elif pct is not None:
                grams = printed  # 계산이 맞으면 학습모듈이 반올림한 값을 그대로 쓴다
            out.append({"name": f"{prefix}{name}", "amount": int(grams) if grams == int(grams) else grams,
                        "unit": "g", **({"percent": pct} if pct is not None else {})})
    return out, mismatches, basis


# ── 과정 ─────────────────────────────────────────────────────────────

def _clean(step: str) -> str:
    step = re.sub(r"\[그림 [\d\-]+\]\s*(과|와)\s*같이\s*", "", step)
    return re.sub(r"\s+", " ", step).strip()


def numbered_steps(text: str, start: str, end: str | None) -> list[str]:
    i = text.index(start) + len(start)
    j = text.index(end, i) if end else len(text)
    steps: list[str] = []
    joiner = " "  # 앞 줄이 띄어쓰기로 끝났으면 " ", 낱말 가운데서 끊겼으면 "" (PDF는 줄 끝 공백을 남긴다)
    for raw in text[i:j].splitlines():
        line = raw.strip()
        if not line or line.isdigit() or line.startswith(("[그림", "<표", "출처", "순번", "번호")) or "출처:" in line:
            continue  # 빈 줄 · 쪽 번호 · 그림 설명 · 표 · 체크리스트 머리
        if CIRCLED.match(line):
            if steps and any(w in line for w in HEADING_END_WORDS):
                break
            continue
        if "수행 tip" in line or line.startswith("[제조 시"):
            break
        m = re.match(r"^(\d+)\s*[.,]\s*(.+)", line)
        sub = re.match(r"^\(\d+\)\s*(.+)", line)
        if m:
            steps.append(m.group(2))
        elif sub and steps:
            steps[-1] += " " + sub.group(1)
        elif steps and not steps[-1].endswith(("다.", ")")):
            steps[-1] += joiner + line  # 줄바꿈으로 끊긴 문장 이어 붙이기
        else:
            continue
        joiner = " " if raw.endswith(" ") else ""
    return [s for s in map(_clean, steps) if "체크리스트" not in s]


# ── 굽기 ─────────────────────────────────────────────────────────────

def bake_from(text: str) -> dict:
    t = text.replace("∼", "~")
    top = re.search(rf"윗불\s*({NUM})℃", t)
    bottom = re.search(rf"(?:아랫불|밑불)\s*({NUM})(?:~({NUM}))?℃", t)
    slash = re.search(rf"({NUM})℃\s*/\s*({NUM})℃", t)
    single = re.search(rf"({NUM})\s*(?:~|-)\s*({NUM})℃|({NUM})℃", t)
    if top:
        hi = float(top.group(1))
        lo = mid(float(bottom.group(1)), float(bottom.group(2)) if bottom and bottom.group(2) else None) if bottom else hi
        note = f"윗불 {hi:g}℃ · 아랫불 {lo:g}℃"
    elif slash:
        hi, lo = float(slash.group(1)), float(slash.group(2))
        note = f"윗불 {hi:g}℃ · 아랫불 {lo:g}℃"
    else:
        hi = lo = mid(float(single.group(1)), float(single.group(2))) if single.group(1) else float(single.group(3))
        note = f"{single.group(1)}~{single.group(2)}℃" if single.group(1) else f"{hi:g}℃"
    total = re.search(rf"총 굽는 시간은\s*({NUM})\s*~\s*({NUM})분", t)
    minutes = total or re.search(rf"({NUM})\s*(?:~|-)\s*({NUM})\s*분", t) or re.search(rf"({NUM})\s*분", t)
    lo_min = float(minutes.group(1))
    hi_min = float(minutes.group(2)) if minutes.lastindex and minutes.lastindex >= 2 else None
    return {"top": hi, "bottom": lo, "note": note, "ovenTemp": round5((hi + lo) / 2),
            "bakeMinutes": half_up(mid(lo_min, hi_min))}


# ── 전체 ─────────────────────────────────────────────────────────────

def read_pages() -> dict[str, list[str]]:
    from pypdf import PdfReader  # PDF가 있는 PC에서만 필요하다
    return {code: [p.extract_text() or "" for p in PdfReader(PDF_DIR / name).pages] for code, name in MODULES.items()}


def build(pages: dict[str, list[str]]) -> list[dict]:
    recipes = []
    for spec in RECIPES:
        ingredients, mismatches, basis = ingredients_from(pages, spec["tables"])
        ingredients += spec.get("extra_ingredients", [])
        steps = []
        for code, nums, start, end in spec["steps"]:
            steps += numbered_steps("\n".join(pages[code][n - 1] for n in nums), start, end)
        code, nums, start = spec["bake"]
        bake_text = "\n".join(pages[code][n - 1] for n in nums)
        bake = bake_from(bake_text[bake_text.index(start):])
        if spec["bake"][0] != "0101":  # 오트밀 쿠키는 과정 안에 굽기가 이미 들어 있다
            steps += numbered_steps(bake_text, start, None)
        if bake["top"] != bake["bottom"]:
            steps.append(f"{bake['note']} 오븐 기준이다. 가정용 오븐(위아래 같은 온도)은 {bake['ovenTemp']}℃로 맞춘다.")
        rest = spec.get("rest")
        main = spec["tables"][0][0]
        refs = sorted({spec["tables"][0][0], *(s[0] for s in spec["steps"]), code})
        recipes.append({
            "title": spec["title"], "menu": spec["menu"],
            "servings": spec.get("servings") or f"NCS 실습 1배합({', '.join(basis)} 기준)",
            "ingredients": ingredients, "steps": steps,
            "bake": {"ovenTemp": bake["ovenTemp"], "bakeMinutes": bake["bakeMinutes"],
                     "restMinutes": half_up(mid(rest[1], rest[2])) if rest else None,
                     "restType": rest[0] if rest else None},
            "ovenNote": bake["note"],
            "source": "NCS 학습모듈", "sourceName": f"NCS 학습모듈 {module_name(main)}",
            "sourceUrl": NCS_URL,
            "references": [module_name(c) for c in refs],
            "pages": {"table": [f"{c}:{p}" for c, p, *_ in spec["tables"]],
                      "steps": [f"{c}:{','.join(map(str, n))}" for c, n, *_ in spec["steps"]],
                      "bake": f"{code}:{','.join(map(str, nums))}"},
            "grams_mismatch": mismatches, "hand_fixes": spec.get("hand_fixes", []),
            "verified": False,
        })
    return recipes


def main() -> None:
    recipes = build(read_pages())
    OUT.write_text(json.dumps(recipes, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for r in recipes:
        b = r["bake"]
        print(f"{r['title']:<22} 메뉴 {r['menu'] or '기타':<8} 재료 {len(r['ingredients']):>2} 과정 {len(r['steps']):>2} "
              f"{b['ovenTemp']}℃({r['ovenNote']}) {b['bakeMinutes']}분  무게 확인 필요 {len(r['grams_mismatch'])}")
    print(f"레시피 {len(recipes)}개 → {OUT}")


if __name__ == "__main__":
    main()
