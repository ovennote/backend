"""seed/*.json + (있으면) 번역 레시피 → Django fixture.

ERD 확정 전이라 모델명은 옵션으로 바꿀 수 있게 했다. 기본 가정:
  {app}.Menu(name, category, image_url)
  {app}.Symptom(menu FK, name, description, causes JSONField, fixes JSONField)
  {app}.SeedRecipe(menu FK, title, servings, ingredients JSON, steps JSON, bake JSON, source, source_url, image_url)
실행: python -m scripts.build_fixture --app bakings
      → data/processed/fixtures/seed.json  (python manage.py loaddata 로 적재)
"""
from __future__ import annotations

import argparse
import json

from .common.config import PROCESSED_DIR, SEED_DIR


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", default="bakings")
    ap.add_argument("--with-themealdb", action="store_true", help="번역된 TheMealDB 레시피도 포함(오븐 사용 레시피만)")
    ap.add_argument("--with-youtube", action="store_true",
                    help="YouTube 설명란에서 뽑은 레시피도 포함(scripts.recipes.extract_youtube)")
    args = ap.parse_args()

    menus = json.loads((SEED_DIR / "menus.json").read_text(encoding="utf-8"))
    recipes = json.loads((SEED_DIR / "recipes_ko.json").read_text(encoding="utf-8"))
    name_to_id = {m["name"]: m["menuId"] for m in menus}
    fx = []
    for m in menus:
        fx.append({"model": f"{args.app}.menu", "pk": m["menuId"],
                   "fields": {"name": m["name"], "category": m["category"], "image_url": m["imageUrl"]}})
        for s in m["symptoms"]:
            fx.append({"model": f"{args.app}.symptom", "pk": s["symptomId"],
                       "fields": {"menu": m["menuId"], "name": s["name"], "description": s["description"],
                                  "causes": s["causes"], "fixes": s["fixes"]}})
    pk = 0
    for r in recipes:
        pk += 1
        fx.append({"model": f"{args.app}.seedrecipe", "pk": pk, "fields": {
            "menu": r["menuId"], "title": r["title"], "servings": r["servings"], "ingredients": r["ingredients"],
            "steps": r["steps"], "bake": r["bake"], "source": r["source"], "source_url": None, "image_url": None}})
    if args.with_themealdb:
        path = PROCESSED_DIR / "recipes_themealdb_ko.json"
        for r in json.loads(path.read_text(encoding="utf-8")):
            if r.get("skipped") or not r.get("is_baked"):
                continue
            pk += 1
            fx.append({"model": f"{args.app}.seedrecipe", "pk": pk, "fields": {
                "menu": name_to_id.get(r.get("menu")), "title": r["title"], "servings": r.get("servings"),
                "ingredients": r["ingredients"], "steps": r["steps"], "bake": r.get("bake"),
                "source": "TheMealDB", "source_url": r["sourceUrl"], "image_url": r.get("imageUrl")}})
    if args.with_youtube:
        path = PROCESSED_DIR / "recipes_youtube_ko.json"
        for r in json.loads(path.read_text(encoding="utf-8")):
            if r.get("skipped"):
                continue
            pk += 1
            fx.append({"model": f"{args.app}.seedrecipe", "pk": pk, "fields": {
                "menu": r["menuId"], "title": r["title"], "servings": r.get("servings"),
                "ingredients": r["ingredients"], "steps": r["steps"], "bake": r.get("bake"),
                "source": f"YouTube · {r['channel']}", "source_url": r["sourceUrl"],
                "image_url": r.get("imageUrl")}})
    out = PROCESSED_DIR / "fixtures" / "seed.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(fx, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(fx)}개 레코드 → {out}")


if __name__ == "__main__":
    main()
