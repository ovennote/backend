"""TheMealDB 원본 → GMS 로 한국어 번역 + g 단위 변환 → 서비스 레시피 스키마.

스키마는 API 명세서 VersionRequest 의 ingredients / steps / bake 와 같다.
실행: python -m scripts.recipes.translate_recipes [--limit 5]
결과: data/processed/recipes_themealdb_ko.json  (이미 번역한 건 건너뜀 → 중간에 끊겨도 이어서 실행 가능)
"""
from __future__ import annotations

import argparse
import json

from ..common.config import PROCESSED_DIR, RAW_DIR, SEED_DIR
from ..common.gms import chat_json

SYSTEM = """너는 제과제빵 레시피 번역가다. 영어 레시피를 한국 홈베이커용으로 옮긴다.
규칙:
- 재료명은 한국에서 쓰는 이름(예: plain flour→중력분, caster sugar→설탕, icing sugar→슈가파우더, double cream→생크림).
- 양은 가능한 한 g 로 변환(1cup 밀가루=120g, 설탕=200g, 버터 1stick=113g, 1tbsp=15ml, 1tsp=5ml, 달걀 1개=약 50g). 개수로 쓰는 게 자연스러운 건 '개'.
- 화씨는 섭씨로(정수, 5단위 반올림). Gas mark 도 섭씨로.
- 단계는 짧은 한국어 문장 배열로, 원문에 없는 내용은 만들지 마라.
- 오븐을 쓰지 않는 디저트면 is_baked=false, bake 값은 null.
- menu 는 주어진 메뉴 목록 중 가장 가까운 것, 없으면 "기타".
반드시 아래 JSON 형식으로만 답한다:
{"title": str, "menu": str, "is_baked": bool,
 "ingredients": [{"name": str, "amount": number|null, "unit": "g"|"ml"|"개"|"꼬집"|"약간"}],
 "steps": [str],
 "bake": {"ovenTemp": int|null, "bakeMinutes": int|null, "restMinutes": int|null, "restType": "발효"|"휴지"|"건조"|"냉장"|null} | null,
 "servings": str|null}"""


def to_prompt(meal: dict, menu_names: list[str]) -> str:
    ings = []
    for i in range(1, 21):
        name, measure = (meal.get(f"strIngredient{i}") or "").strip(), (meal.get(f"strMeasure{i}") or "").strip()
        if name:
            ings.append(f"- {measure} {name}".strip())
    return (
        f"메뉴 목록: {', '.join(menu_names)}\n\n"
        f"제목: {meal['strMeal']}\n재료:\n" + "\n".join(ings) + f"\n\n만드는 법:\n{meal['strInstructions']}"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="테스트용: 앞에서 N개만")
    args = ap.parse_args()

    raw = json.loads((RAW_DIR / "themealdb" / "desserts.json").read_text(encoding="utf-8"))
    menus = json.loads((SEED_DIR / "menus.json").read_text(encoding="utf-8"))
    menu_names = [m["name"] for m in menus]
    out_path = PROCESSED_DIR / "recipes_themealdb_ko.json"
    done = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else []
    done_ids = {r["sourceId"] for r in done}

    targets = [m for m in raw if m["idMeal"] not in done_ids]
    if args.limit:
        targets = targets[: args.limit]
    for i, meal in enumerate(targets, 1):
        print(f"[{i}/{len(targets)}] {meal['strMeal']}")
        r = chat_json(SYSTEM, to_prompt(meal, menu_names))
        r.update({
            "source": "TheMealDB",
            "sourceId": meal["idMeal"],
            "sourceTitle": meal["strMeal"],
            "sourceUrl": f"https://www.themealdb.com/meal/{meal['idMeal']}",
            "imageUrl": meal.get("strMealThumb"),
            "videoUrl": meal.get("strYoutube") or None,
        })
        done.append(r)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
    baked = sum(1 for r in done if r.get("is_baked"))
    print(f"완료: {len(done)}개 (오븐 사용 {baked}개) → {out_path}")


if __name__ == "__main__":
    main()
