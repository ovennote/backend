"""청크 → GMS 임베딩 → Chroma(로컬) 적재.

넣는 것:
  - data/processed/ncs_chunks.jsonl (NCS 학습모듈)
  - data/seed/menus.json 의 증상별 원인·개선 지식 (팀 작성)
실행: python -m scripts.ncs.build_index [--reset]
결과: data/processed/chroma/ (컬렉션 'baking_knowledge')
"""
from __future__ import annotations

import argparse
import json

import chromadb

from ..common.config import PROCESSED_DIR, SEED_DIR
from ..common.gms import embed

COLLECTION = "baking_knowledge"
CHROMA_DIR = PROCESSED_DIR / "chroma"


def seed_docs() -> list[dict]:
    menus = json.loads((SEED_DIR / "menus.json").read_text(encoding="utf-8"))
    docs = []
    for m in menus:
        for s in m["symptoms"]:
            if not s["causes"]:
                continue  # '기타'처럼 원인·개선법이 없는 태그는 자료가 아니다 (OVENOTE-177)
            text = (
                f"[{m['name']}] 증상: {s['name']} - {s['description']}\n"
                f"주요 원인: {'; '.join(s['causes'])}\n"
                f"개선 방법: {'; '.join(s['fixes'])}"
            )
            docs.append({
                "id": f"seed::{m['menuId']}::{s['symptomId']}",
                "text": text,
                "metadata": {"source": "팀 시드", "category": m["category"], "menus": m["name"],
                             "symptoms": s["name"], "is_defect": True, "heading": s["name"],
                             "file": "", "page_start": 0, "page_end": 0},
            })
    return docs


# 청크 파일들 (없으면 건너뜀). 새 자료를 추가하면 여기에 파일명만 넣는다.
CHUNK_FILES = [
    "ncs_chunks.jsonl",       # NCS 학습모듈 (scripts.ncs.chunk_pdfs)
    "textbook_chunks.jsonl",  # 재료 교재 CC BY 4.0 (scripts.textbook.chunk_translate)
]


def load_chunks() -> list[dict]:
    docs = []
    for name in CHUNK_FILES:
        path = PROCESSED_DIR / name
        if not path.exists():
            print(f"{name} 없음 → 건너뜀")
            continue
        rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
        print(f"{name}: {len(rows)}개")
        docs += rows
    return docs


def get_collection(reset: bool = False):
    db = chromadb.PersistentClient(path=str(CHROMA_DIR))
    if reset:
        try:
            db.delete_collection(COLLECTION)
        except Exception:  # noqa: BLE001
            pass
    return db.get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true")
    args = ap.parse_args()

    docs = seed_docs() + load_chunks()
    col = get_collection(args.reset)
    existing = set(col.get(ids=[d["id"] for d in docs])["ids"]) if docs else set()
    todo = [d for d in docs if d["id"] not in existing]
    print(f"전체 {len(docs)}개 중 신규 {len(todo)}개 임베딩")
    for i in range(0, len(todo), 64):
        batch = todo[i : i + 64]
        vecs = embed([d["text"] for d in batch])
        col.add(ids=[d["id"] for d in batch], documents=[d["text"] for d in batch],
                embeddings=vecs, metadatas=[d["metadata"] for d in batch])
        print(f"  {i + len(batch)}/{len(todo)}")
    print(f"완료: {col.count()}개 → {CHROMA_DIR}")


if __name__ == "__main__":
    main()
