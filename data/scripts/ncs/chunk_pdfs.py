"""NCS 학습모듈 PDF → RAG 청크(JSONL).

1) ncs.go.kr > 학습모듈 검색에서 제과(21020101)·제빵(21020102) 학습모듈 PDF를 받아
   data/raw/ncs_pdf/ 에 넣는다. 파일명 앞에 '제과_' 또는 '제빵_' 을 붙이면 분류가 정확해진다.
2) python -m scripts.ncs.chunk_pdfs
   → data/processed/ncs_chunks.jsonl
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from pypdf import PdfReader

from ..common.config import PROCESSED_DIR, RAW_DIR, SEED_DIR

MAX_CHARS = 900
OVERLAP = 150

# 소제목으로 보고 청크를 끊는 패턴 (학습 1, 1-1., 1., 가., (1) 등)
HEADING_RE = re.compile(r"^(학습\s*\d+|\d+-\d+\.?\s|\d+\.\s|[가-하]\.\s|\(\d+\)\s|【.+】|\[.+\])")
# 실패·결함 관련 청크를 찾는 키워드 (검색 시 가중치용 플래그)
DEFECT_WORDS = ["결함", "원인", "불량", "문제점", "대처", "조치", "주저앉", "갈라", "터짐", "수축",
                "부피", "기공", "착색", "껍질", "옆면", "윗면", "꺼짐", "과발효", "발효 부족", "질기"]


def load_keywords() -> tuple[list[str], list[str]]:
    menus_path = SEED_DIR / "menus.json"
    if not menus_path.exists():
        return [], []
    menus = json.loads(menus_path.read_text(encoding="utf-8"))
    names = [m["name"] for m in menus] + [a for m in menus for a in m.get("aliases", [])]
    symptoms = sorted({s["name"] for m in menus for s in m["symptoms"]})
    return names, symptoms


def symptom_in(symptom: str, text: str) -> bool:
    """'옆면 주저앉음' ↔ '옆면이 주저앉는' 처럼 어미가 달라도 잡히게 단어별 앞부분으로 비교."""
    words = symptom.split()
    return all(w[: max(2, len(w) - 1)] in text for w in words)


def clean_chars(text: str) -> str:
    """PDF 글꼴 기호(사용자 영역 글자), 제어 문자, 대체 문자(U+FFFD)를 지운다. ai/services/rag.clean_text와 같은 규칙."""
    import unicodedata
    return "".join(
        " " if unicodedata.category(ch) in ("Co", "Cs", "Cc", "Cf") or ch == "\ufffd" else ch
        for ch in text
    )


def clean_page(text: str) -> list[str]:
    lines = []
    for raw in text.splitlines():
        line = re.sub(r"\s{2,}", " ", clean_chars(raw)).strip()
        if not line or re.fullmatch(r"[-\d\s·.]+", line):  # 쪽번호 등
            continue
        lines.append(line)
    return lines


def repeated_lines(pages: list[list[str]]) -> set[str]:
    """머리말·꼬리말처럼 여러 페이지에 반복되는 줄 제거용."""
    cnt = Counter(l for p in pages for l in set(p[:2] + p[-2:]))
    limit = max(3, len(pages) // 3)
    return {l for l, c in cnt.items() if c >= limit}


def split_long(text: str) -> list[str]:
    if len(text) <= MAX_CHARS:
        return [text]
    out, start = [], 0
    while start < len(text):
        end = min(len(text), start + MAX_CHARS)
        cut = text.rfind(". ", start + MAX_CHARS // 2, end)
        end = cut + 1 if cut != -1 and end < len(text) else end
        out.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - OVERLAP, start + 1)
    return out


def chunk_pdf(path: Path, menu_words: list[str], symptom_words: list[str]) -> list[dict]:
    reader = PdfReader(str(path))
    pages = [clean_page(p.extract_text() or "") for p in reader.pages]
    noise = repeated_lines(pages)
    category = "제과" if "제과" in path.stem else "제빵" if "제빵" in path.stem else "제과제빵"

    sections: list[dict] = []
    cur = {"heading": path.stem, "lines": [], "page_start": 1, "page_end": 1}
    for pno, lines in enumerate(pages, start=1):
        for line in lines:
            if line in noise:
                continue
            if HEADING_RE.match(line) and len(line) < 60:
                if cur["lines"]:
                    sections.append(cur)
                cur = {"heading": line, "lines": [], "page_start": pno, "page_end": pno}
            cur["lines"].append(line)
            cur["page_end"] = pno
    if cur["lines"]:
        sections.append(cur)

    chunks = []
    for sec in sections:
        body = re.sub(r"\s+", " ", " ".join(sec["lines"])).strip()
        if len(body) < 80:  # 목차 조각 등
            continue
        for i, piece in enumerate(split_long(body)):
            chunks.append({
                "id": f"ncs::{path.stem}::{sec['page_start']}::{len(chunks)}",
                "text": piece,
                "metadata": {
                    "source": "NCS 학습모듈",
                    "file": path.name,
                    "category": category,
                    "heading": sec["heading"][:80],
                    "page_start": sec["page_start"],
                    "page_end": sec["page_end"],
                    "menus": ",".join(sorted({w for w in menu_words if w in piece})),
                    "symptoms": ",".join(sorted({w for w in symptom_words if symptom_in(w, piece)})),
                    "is_defect": any(w in piece for w in DEFECT_WORDS),
                },
            })
    return chunks


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf-dir", type=Path, default=RAW_DIR / "ncs_pdf")
    ap.add_argument("--out", type=Path, default=PROCESSED_DIR / "ncs_chunks.jsonl")
    args = ap.parse_args()

    pdfs = sorted(args.pdf_dir.glob("*.pdf"))
    if not pdfs:
        raise SystemExit(f"{args.pdf_dir} 에 PDF 가 없습니다. ncs.go.kr 에서 제과·제빵 학습모듈을 받아 넣어 주세요.")
    menu_words, symptom_words = load_keywords()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with args.out.open("w", encoding="utf-8") as f:
        for pdf in pdfs:
            chunks = chunk_pdf(pdf, menu_words, symptom_words)
            defect = sum(c["metadata"]["is_defect"] for c in chunks)
            print(f"{pdf.name}: {len(chunks)}개 청크 (결함 관련 {defect}개)")
            for c in chunks:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
            total += len(chunks)
    print(f"총 {total}개 → {args.out}")


if __name__ == "__main__":
    main()
