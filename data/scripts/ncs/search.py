"""RAG 검색 헬퍼 (AI 분석 API 에서 import 해서 사용).

    from data.scripts.ncs.search import search_knowledge
    search_knowledge("마카롱 피에가 안 생기고 속이 빔", menu="마카롱", k=5)

실행: python -m scripts.ncs.search "식빵 옆면이 주저앉음" 식빵
"""
from __future__ import annotations

import sys

from ..common.gms import embed
from .build_index import get_collection


def search_knowledge(query: str, menu: str | None = None, k: int = 5) -> list[dict]:
    col = get_collection()
    qv = embed([query])[0]
    # 결함 관련 청크 우선 검색, 메뉴 일치 결과에 가산점
    res = col.query(query_embeddings=[qv], n_results=k * 3, where={"is_defect": True})
    hits = []
    for doc, meta, dist in zip(res["documents"][0], res["metadatas"][0], res["distances"][0]):
        score = 1 - dist + (0.05 if menu and menu in (meta.get("menus") or "") else 0)
        hits.append({"text": doc, "score": round(score, 4), **meta})
    hits.sort(key=lambda h: h["score"], reverse=True)
    return hits[:k]


if __name__ == "__main__":
    q = sys.argv[1] if len(sys.argv) > 1 else "마카롱 피에가 안 생기고 속이 빔"
    m = sys.argv[2] if len(sys.argv) > 2 else None
    for h in search_knowledge(q, m):
        print(f"{h['score']:.3f} [{h['source']}/{h['heading']}] {h['text'][:120]}")
