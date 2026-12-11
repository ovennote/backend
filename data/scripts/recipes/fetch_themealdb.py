"""TheMealDB 디저트 레시피 원본 다운로드.

실행: python -m scripts.recipes.fetch_themealdb
결과: data/raw/themealdb/desserts.json  (lookup 결과 원본 그대로)
개발/학습용 테스트 키 '1' 사용. 서비스 공개 시엔 후원 키로 교체 권장.
"""
from __future__ import annotations

import json
import time

import requests

from ..common.config import RAW_DIR

BASE = "https://www.themealdb.com/api/json/v1/1"


def main() -> None:
    out = RAW_DIR / "themealdb" / "desserts.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    meals = requests.get(f"{BASE}/filter.php", params={"c": "Dessert"}, timeout=10).json()["meals"]
    print(f"디저트 {len(meals)}개 목록 수신")
    full = []
    for i, m in enumerate(meals, 1):
        detail = requests.get(f"{BASE}/lookup.php", params={"i": m["idMeal"]}, timeout=10).json()["meals"][0]
        full.append(detail)
        print(f"  {i}/{len(meals)} {detail['strMeal']}")
        time.sleep(0.2)
    out.write_text(json.dumps(full, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
