"""YouTube 설명란 → GMS 로 레시피 구조 추출 (영상 1개당 GMS 호출 1회).

입력: data/raw/youtube/candidates.json  (scripts.recipes.fetch_youtube)
실행: python -m scripts.recipes.extract_youtube --estimate  # GMS 없이 남은 영상 수·예상 크레딧만 보기
      python -m scripts.recipes.extract_youtube --limit 3   # 품질 확인 (끝에 실제 토큰·크레딧 출력)
      python -m scripts.recipes.extract_youtube             # 나머지 (이미 한 건 건너뜀)
결과: data/processed/recipes_youtube_ko.json
출처: 채널명·영상 링크를 함께 저장한다. 서비스에서 레시피를 보여줄 때 반드시 원본 영상 링크를 표시.
설명란 원문은 저장하지 않는다(재료·온도·시간 같은 배합 정보만 구조화).
"""
from __future__ import annotations

import argparse
import json

from ..common.config import PROCESSED_DIR, RAW_DIR
from ..common.gms import USAGE, chat_json, credits

SYSTEM = """너는 제과제빵 레시피 정리가다. 유튜브 영상 설명란에서 레시피만 뽑아 정해진 JSON 으로 옮긴다.
규칙:
- 설명란에 적힌 내용만 쓴다. 적혀 있지 않은 재료·양·온도·시간은 지어내지 말고 null.
- 본체(꼬끄·반죽·시트) 재료는 이름 그대로 쓰고, 그 밖의 재료는 빠짐없이 모두 이름 앞에 "[필링]", "[크림]", "[토핑]", "[시럽]" 같은 구분을 붙인다.
- 양은 g 을 우선하고, 개수가 자연스러우면 '개'. 단위가 없으면 null.
- steps 는 설명란에 순서가 있으면 짧은 한국어 문장 배열로, 없으면 빈 배열.
- bake.ovenTemp 는 섭씨 정수, bakeMinutes 는 대표 굽기 시간(범위면 가운데 정수).
  restMinutes/restType 은 발효·휴지·건조·냉장 중 가장 긴 대기 단계.
- 설명란에 오븐에 굽는 본체의 배합(재료 3개 이상)이 없으면 is_recipe=false. 필링·크림만 있는 영상도 false.
- title 은 메뉴 이름 위주의 짧은 한국어 제목(채널명·영어·이모지 제외).
반드시 아래 JSON 으로만 답한다:
{"is_recipe": bool, "title": str,
 "ingredients": [{"name": str, "amount": number|null, "unit": "g"|"ml"|"개"|"꼬집"|"약간"|null}],
 "steps": [str],
 "bake": {"ovenTemp": int|null, "bakeMinutes": int|null, "restMinutes": int|null, "restType": "발효"|"휴지"|"건조"|"냉장"|null},
 "servings": str|null}"""


HEADER_TAILS = ("꼬끄", "잼", "크림", "반죽", "필링", "시트", "가나슈", "글레이즈", "토핑")


def clean_ingredients(items: list[dict]) -> list[dict]:
    """양 없는 소제목 줄(예: "마카롱 꼬끄", "[필링]우유 잼") 제거."""
    out = []
    for x in items:
        name = (x.get("name") or "").strip()
        bare = name.split("]")[-1].strip()
        if not name or (x.get("amount") is None and bare.endswith(HEADER_TAILS)):
            continue
        out.append(x)
    return out


def body_count(items: list[dict]) -> int:
    """구분 표시([필링] 등)가 없는 본체 재료 중 양이 있는 것 수."""
    return sum(1 for x in items if not x["name"].startswith("[") and x.get("amount") is not None)


# 예상 토큰: 한국어는 글자 1개가 토큰 약 0.6~1개 (tiktoken 없이 어림). 출력은 레시피 JSON 약 400~700토큰.
# --limit 3 시험의 실제 값으로 다시 맞추면 된다.
TOKENS_PER_CHAR = (0.6, 1.0)
OUTPUT_TOKENS = (400, 700)


def prompt_for(c: dict) -> str:
    return f"메뉴: {c['menu']}\n영상 제목: {c['title']}\n\n설명란:\n{c['description'][:5000]}"


def estimate(todo: list[dict], model: str = "gpt-4o-mini") -> tuple[float, float]:
    """GMS 를 부르지 않고 예상 크레딧 (적게, 많게)"""
    chars = sum(len(SYSTEM) + len(prompt_for(c)) for c in todo)
    low = credits(model, int(chars * TOKENS_PER_CHAR[0]), OUTPUT_TOKENS[0] * len(todo))
    high = credits(model, int(chars * TOKENS_PER_CHAR[1]), OUTPUT_TOKENS[1] * len(todo))
    return float(low), float(high)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="이번에 GMS 로 처리할 최대 영상 수")
    ap.add_argument("--estimate", action="store_true", help="GMS 를 부르지 않고 남은 영상 수와 예상 크레딧만 출력")
    args = ap.parse_args()

    cands = json.loads((RAW_DIR / "youtube" / "candidates.json").read_text(encoding="utf-8"))
    out_path = PROCESSED_DIR / "recipes_youtube_ko.json"
    done = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else []
    done_ids = {d["videoId"] for d in done} | {d["videoId"] for d in done if d.get("skipped")}
    todo = [c for c in cands if c["videoId"] not in done_ids]
    if args.limit:
        todo = todo[: args.limit]
    print(f"후보 {len(cands)}개, 처리 완료 {len(done)}개, 이번 GMS 호출 {len(todo)}회")
    if args.estimate:
        per_menu: dict[str, int] = {}
        for c in todo:
            per_menu[c["menu"]] = per_menu.get(c["menu"], 0) + 1
        print("메뉴별 새 영상: " + ", ".join(f"{k} {v}" for k, v in per_menu.items()))
        low, high = estimate(todo)
        print(f"예상 크레딧: 약 {low:.0f}~{high:.0f} (영상 1개 약 {low / max(len(todo), 1):.1f}~{high / max(len(todo), 1):.1f})")
        return

    for i, c in enumerate(todo, 1):
        before = {m: dict(r) for m, r in USAGE.items()}
        res = chat_json(SYSTEM, prompt_for(c))
        for m, r in USAGE.items():
            used_in = r["input"] - before.get(m, {}).get("input", 0)
            used_out = r["output"] - before.get(m, {}).get("output", 0)
            print(f"  [{i}/{len(todo)}] 토큰 입력 {used_in} · 출력 {used_out} → {credits(m, used_in, used_out)}크레딧")
        base = {"videoId": c["videoId"], "menuId": c["menuId"], "menu": c["menu"],
                "source": "YouTube", "channel": c["channel"], "sourceUrl": c["url"],
                "imageUrl": c.get("thumbnail"), "videoTitle": c["title"]}
        ings = clean_ingredients(res.get("ingredients") or [])
        if not res.get("is_recipe") or body_count(ings) < 3:
            done.append({**base, "skipped": True})
            print(f"  [{i}/{len(todo)}] 건너뜀(배합 없음): {c['title'][:40]}")
        else:
            done.append({**base, "title": res.get("title") or c["title"], "servings": res.get("servings"),
                         "ingredients": ings, "steps": res.get("steps") or [], "bake": res.get("bake"),
                         "verified": False})
            print(f"  [{i}/{len(todo)}] {c['menu']} - 재료 {len(ings)}개: {c['title'][:40]}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")

    ok = [d for d in done if not d.get("skipped")]
    print(f"완료: 레시피 {len(ok)}개 (건너뜀 {len(done) - len(ok)}개) → {out_path}")


if __name__ == "__main__":
    main()
