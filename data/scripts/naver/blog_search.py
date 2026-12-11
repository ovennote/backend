"""NAVER API HUB 블로그 검색 (RAG 결과가 부족할 때 폴백용).

본문은 주지 않고 description(요약 스니펫)만 온다. 저장하지 말고 요청 시점에만 프롬프트 보조 근거로 사용,
화면에는 link 로 출처 표시.
실행: python -m scripts.naver.blog_search "마카롱 피에 안생김 원인"
"""
from __future__ import annotations

import html
import re
import sys

import requests

from ..common.config import env

URL = "https://naverapihub.apigw.ntruss.com/search/v1/blog"


def blog_search(query: str, display: int = 5) -> list[dict]:
    headers = {
        "X-NCP-APIGW-API-KEY-ID": env("NAVER_HUB_KEY_ID", required=True),
        "X-NCP-APIGW-API-KEY": env("NAVER_HUB_KEY", required=True),
    }
    res = requests.get(URL, headers=headers, params={"query": query, "display": display, "sort": "sim"}, timeout=5)
    res.raise_for_status()
    strip = lambda s: html.unescape(re.sub(r"</?b>", "", s))  # noqa: E731
    return [{"title": strip(it["title"]), "snippet": strip(it["description"]), "link": it["link"],
             "postdate": it.get("postdate")} for it in res.json().get("items", [])]


if __name__ == "__main__":
    for r in blog_search(sys.argv[1] if len(sys.argv) > 1 else "마카롱 피에 안생김 원인"):
        print(f"- {r['title']} ({r['link']})\n  {r['snippet']}")
