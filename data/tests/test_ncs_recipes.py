"""NCS 학습모듈 배합표 → 레시피 (OVENOTE-141). PDF 없이 글 조각으로 규칙을 확인한다.
실행 (data 폴더에서): python -m pytest tests/test_ncs_recipes.py
"""
import json

from scripts.common.config import PROCESSED_DIR, SEED_DIR
from scripts.ncs.extract_recipes import (
    RECIPES, _split_glued, bake_from, numbered_steps, parse_percent_table, round5,
)

TABLE = """재료 비율(%) 무게(g)
박력분 100 400
설탕(A) 65 260
식용유 40 160
물30120
합계 205 940
<표 2-5> 시폰케이크 배합표
"""


def test_percent_table_and_glued_line():
    rows, base = parse_percent_table(TABLE, "시폰케이크 배합표")
    assert base == 400
    assert rows == [("박력분", 100, 400), ("설탕(A)", 65, 260), ("식용유", 40, 160), ("물", 30, 120)]


def test_glued_line_is_cut_where_math_fits():
    assert _split_glued("럼1680", 500) == ("럼", 16, 80)     # 500 × 16% = 80
    assert _split_glued("럼2.510", 400) == ("럼", 2.5, 10)   # 400 × 2.5% = 10
    assert _split_glued("소금", 400) is None                 # 숫자 없음 = 섹션 이름


def test_section_name_is_added_to_following_rows():
    text = "재료 비율(%) 무게(g)\n아몬드 분말 100 150\n이탤리언 머랭\n설탕 40 60\n<표 2-7> 마카롱 배합표"
    rows, _ = parse_percent_table(text, "마카롱 배합표")
    assert rows[1] == ("설탕(머랭)", 40, 60)


def test_numbered_steps_join_lines_and_skip_figures():
    text = ("󰊲 크림법으로 반죽한다.\n"
            "1. 버터를 넣고 부드럽게 풀어 준 뒤 설탕과 \n"  # 줄 끝 공백 = 낱말 사이에서 끊김
            "소금을 넣고 크림화한다.\n") + """[그림 1-1] 버터 크림화
출처: 교육부(2018). 과자류제품 재료 혼합(LM2102010102_16v3).
2. 반죽이 투명해질 때까지 호화시킨
다.
60
3. [그림 1-3]과 같이 밀가루를 넣고 가볍게 섞어 준다.
(1) 너무 많이 섞지 않는다.
󰊳 반죽의 온도를 확인한다.
4. 이 줄은 들어가면 안 된다."""
    assert numbered_steps(text, "크림법으로 반죽한다", None) == [
        "버터를 넣고 부드럽게 풀어 준 뒤 설탕과 소금을 넣고 크림화한다.",
        "반죽이 투명해질 때까지 호화시킨다.",
        "밀가루를 넣고 가볍게 섞어 준다. 너무 많이 섞지 않는다.",
    ]


def test_bake_temperatures_and_minutes():
    two = bake_from("1. 윗불 170℃, 아랫불 150℃로 예열한다.\n3. 오븐에서 15분간 굽는다.")
    assert (two["ovenTemp"], two["bakeMinutes"], two["note"]) == (160, 15, "윗불 170℃ · 아랫불 150℃")
    one = bake_from("1. 오븐 온도를 190∼200℃로 예열한다.\n4. 35-45분 굽는다.")
    assert (one["ovenTemp"], one["bakeMinutes"], one["note"]) == (195, 40, "190~200℃")
    choux = bake_from("윗불 200℃, 아랫불 180℃로 예열한다. 20∼25분 구운 뒤 … 총 굽는 시간은 30∼35분 정도")
    assert choux["bakeMinutes"] == 33  # 총 시간의 가운데 (반올림)
    assert round5(172.5) == 175


def test_processed_file_matches_specs():
    recipes = json.loads((PROCESSED_DIR / "recipes_ncs_ko.json").read_text(encoding="utf-8"))
    menus = {m["name"] for m in json.loads((SEED_DIR / "menus.json").read_text(encoding="utf-8"))}
    assert [r["title"] for r in recipes] == [s["title"] for s in RECIPES]
    for r in recipes:
        assert r["menu"] is None or r["menu"] in menus
        assert r["sourceName"].startswith("NCS 학습모듈 ") and "(LM21020" in r["sourceName"]  # 출처 표시
        assert len([i for i in r["ingredients"] if i["amount"]]) >= 3
        assert r["steps"] and 100 <= r["bake"]["ovenTemp"] <= 260 and r["bake"]["bakeMinutes"]
        assert r["verified"] is False  # 검수는 check_recipes(OVENOTE-142)가 한다
