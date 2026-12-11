import json

from scripts.common.config import SEED_DIR
from scripts.ncs.chunk_pdfs import HEADING_RE, split_long


def test_seed_integrity():
    menus = json.loads((SEED_DIR / "menus.json").read_text(encoding="utf-8"))
    recipes = json.loads((SEED_DIR / "recipes_ko.json").read_text(encoding="utf-8"))
    ids = [s["symptomId"] for m in menus for s in m["symptoms"]]
    assert len(ids) == len(set(ids))
    assert {r["menuId"] for r in recipes} == {m["menuId"] for m in menus}
    for m in menus:
        assert 3 <= len(m["symptoms"]) <= 8
        for s in m["symptoms"]:
            assert s["causes"] and s["fixes"]
    for r in recipes:
        assert all(i["amount"] > 0 for i in r["ingredients"])
        assert 100 <= r["bake"]["ovenTemp"] <= 250


def test_split_long_overlaps_and_caps():
    text = ("반죽 온도가 높으면 과발효가 된다. " * 120).strip()
    parts = split_long(text)
    assert len(parts) > 1 and all(len(p) <= 900 for p in parts)


def test_heading_regex():
    assert HEADING_RE.match("학습 2 빵류 반죽 굽기")
    assert HEADING_RE.match("2-1. 굽기 결함과 원인")
    assert not HEADING_RE.match("오븐 온도가 높으면 껍질이 빨리 착색된다")
