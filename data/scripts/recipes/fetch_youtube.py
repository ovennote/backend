"""YouTube 한국 베이킹 영상 → 배합이 적힌 설명란 후보 수집 (GMS 사용 안 함).

시드 메뉴 22개마다 "{메뉴} 레시피" 로 검색하고, 설명란에 g 단위 재료가 3개 이상이고
오븐 온도(℃/도)가 적힌 영상만 남긴다. 메뉴당 조회수 높은 순으로 --per-menu 개.
쿼터: 검색 1회 100 + 상세 1회 1 → 22개 메뉴 약 2,300 (하루 기본 10,000)

실행: python -m scripts.recipes.fetch_youtube [--per-menu 3]
결과: data/raw/youtube/candidates.json
다음: python -m scripts.recipes.extract_youtube --limit 3   (GMS 사용)
"""
from __future__ import annotations

import argparse
import json
import re

import requests

from ..common.config import RAW_DIR, SEED_DIR, env

API = "https://www.googleapis.com/youtube/v3"
GRAM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:g|그램)\b", re.I)
TEMP_RE = re.compile(r"\d{3}\s*(?:℃|°C|°c|도|C\b)")


def has_recipe(desc: str) -> bool:
    return len(GRAM_RE.findall(desc)) >= 3 and bool(TEMP_RE.search(desc))


def get(path: str, **params) -> dict:
    params["key"] = env("YOUTUBE_API_KEY", required=True)
    r = requests.get(f"{API}/{path}", params=params, timeout=20)
    if r.status_code != 200:
        raise SystemExit(f"[youtube] {path} 실패 {r.status_code}: {r.json().get('error', {}).get('message')}")
    return r.json()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-menu", type=int, default=3)
    ap.add_argument("--search-size", type=int, default=25)
    args = ap.parse_args()

    menus = json.loads((SEED_DIR / "menus.json").read_text(encoding="utf-8"))
    out, seen = [], set()
    for m in menus:
        res = get("search", part="id", q=f"{m['name']} 레시피", type="video", maxResults=args.search_size,
                  regionCode="KR", relevanceLanguage="ko", safeSearch="strict")
        ids = [it["id"]["videoId"] for it in res.get("items", []) if it["id"].get("videoId")]
        if not ids:
            print(f"{m['name']}: 검색 결과 없음")
            continue
        vids = get("videos", part="snippet,statistics", id=",".join(ids))["items"]
        names = [m["name"], *m.get("aliases", [])]
        ok = []
        for v in vids:
            sn, desc = v["snippet"], v["snippet"].get("description", "")
            title = sn.get("title", "")
            if v["id"] in seen or not has_recipe(desc) or not any(n.replace(" ", "") in title.replace(" ", "") for n in names):
                continue
            ok.append({
                "menuId": m["menuId"], "menu": m["name"], "videoId": v["id"], "title": title,
                "channel": sn.get("channelTitle"), "publishedAt": sn.get("publishedAt"),
                "viewCount": int(v.get("statistics", {}).get("viewCount", 0)),
                "url": f"https://www.youtube.com/watch?v={v['id']}",
                "thumbnail": (sn.get("thumbnails", {}).get("high") or {}).get("url"),
                "description": desc,
            })
        ok.sort(key=lambda x: x["viewCount"], reverse=True)
        pick = ok[: args.per_menu]
        seen.update(p["videoId"] for p in pick)
        out += pick
        print(f"{m['name']}: 영상 {len(vids)}개 중 배합 있음 {len(ok)}개 → {len(pick)}개 선택")

    path = RAW_DIR / "youtube" / "candidates.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"총 {len(out)}개 → {path}")


if __name__ == "__main__":
    main()
