"""공개 교재 "Understanding Ingredients for the Canadian Baker" PDF → 한국어 RAG 청크(JSONL).

재료(밀가루·설탕·유지·달걀·팽창제 등)의 '기능' 설명을 실패 원인 분석 근거로 쓰기 위한 자료.
NCS 청크(결함별 대책)와 달리 '왜 그렇게 되는지' 원리를 담는다.

출처: The BC Cook Articulation Committee, BCcampus Open Education, CC BY 4.0
      https://opentextbc.ca/ingredients/  (서비스에서 쓸 때 출처 표시 필수)

1) 위 페이지의 'Download this book > Digital PDF' 를
   data/raw/textbook_pdf/ingredients_canadian_baker.pdf 로 저장
2) python -m scripts.textbook.chunk_translate --limit 5   # 번역 품질 확인
3) python -m scripts.textbook.chunk_translate             # 전체 (이미 번역한 건 건너뜀)
   → data/processed/textbook_chunks.jsonl
4) python -m scripts.ncs.build_index                       # 벡터DB 에 추가
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from pypdf import PdfReader

from ..common.config import PROCESSED_DIR, RAW_DIR
from ..common.gms import chat_json
from ..ncs.chunk_pdfs import DEFECT_WORDS, load_keywords, symptom_in

SOURCE = "Understanding Ingredients for the Canadian Baker"
LICENSE = "CC BY 4.0"
URL = "https://opentextbc.ca/ingredients/"
AUTHOR = "The BC Cook Articulation Committee (BCcampus)"

MAX_CHARS = 1600   # 영어 기준 (한국어로 옮기면 대략 700~900자)
OVERLAP = 200
# 본문이 아닌 장(앞뒤 부록)은 건너뜀
SKIP_TITLES = {"Contents", "Accessbility Statement", "Accessibility Statement", "About BCcampus Open Education",
               "Preface", "Key Terms", "References", "About the Authors",
               "List of Links by Chapter for Print Users", "Versioning History"}
FOOTER_RE = re.compile(r"^Understanding Ingredients\s+\d+$|^\d+\s+.*Understanding Ingredients$")

SYSTEM = """너는 제과제빵 교재 번역가다. 캐나다 제빵 교재의 영어 본문을 한국 홈베이커가 읽기 쉬운 한국어로 옮긴다.
규칙:
- 문장은 "~다" 체로 통일하고, 뜻을 빠짐없이 자연스럽게 번역하고, 원문에 없는 내용은 덧붙이지 마라.
- 용어는 한국 제과제빵에서 쓰는 말로(gluten→글루텐, shortening→쇼트닝, baking soda→베이킹소다, proof→발효, oven spring→오븐 스프링).
- 화씨는 섭씨를 괄호로 덧붙여라. 예: 350°F(175°C)
- 'See the chapter...', 그림 번호 같은 안내 문구는 빼도 된다.
- useful_for_diagnosis: 이 내용이 재료·공정이 제품 결과(부피, 색, 식감, 퍼짐, 기공, 꺼짐, 갈라짐 등)에 어떤 영향을 주는지 설명해서 실패 원인 분석 근거로 쓸 수 있으면 true, 역사·규정·유통·영양 설명 위주면 false.
반드시 JSON 으로만 답한다: {"heading_ko": str, "text_ko": str, "useful_for_diagnosis": bool}"""


def outline_sections(reader: PdfReader) -> list[dict]:
    """PDF 책갈피(장/절)를 페이지 범위로 바꾼다."""
    flat: list[tuple[str, str, int]] = []  # (chapter, title, page_index)

    def walk(items, chapter=None):
        last = None
        for it in items:
            if isinstance(it, list):
                walk(it, last)
            else:
                last = it.title.strip()
                flat.append((chapter or last, last, reader.get_destination_page_number(it)))

    walk(reader.outline)
    flat.sort(key=lambda x: x[2])
    sections = []
    for i, (chapter, title, start) in enumerate(flat):
        end = flat[i + 1][2] if i + 1 < len(flat) else len(reader.pages)
        if chapter in SKIP_TITLES or title in SKIP_TITLES:
            continue
        sections.append({"chapter": chapter, "title": title, "start": start, "end": max(end, start + 1)})
    return sections


def page_text(reader: PdfReader, idx: int) -> str:
    lines = []
    for raw in (reader.pages[idx].extract_text() or "").splitlines():
        line = raw.strip()
        if not line or FOOTER_RE.match(line) or re.fullmatch(r"\d+", line):
            continue
        lines.append(line)
    return re.sub(r"\s+", " ", " ".join(lines)).strip()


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


def english_chunks(pdf: Path) -> list[dict]:
    reader = PdfReader(str(pdf))
    chunks, seen = [], []
    for sec in outline_sections(reader):
        body = " ".join(page_text(reader, p) for p in range(sec["start"], sec["end"])).strip()
        if len(body) < 120:  # 장 표지 등
            continue
        for n, piece in enumerate(split_long(body)):
            norm = re.sub(r"\W+", "", piece.lower())
            key = norm[100:300]  # 장 표지에 반복되는 소개문 중복 제거
            if len(key) == 200 and any(key in prev for prev in seen):
                continue
            seen.append(norm)
            slug = re.sub(r"[^a-z0-9]+", "-", sec["title"].lower()).strip("-")
            chunks.append({"id": f"textbook::ingredients::{sec['start'] + 1}::{slug}::{n}",
                           "chapter": sec["chapter"], "title": sec["title"], "text_en": piece,
                           "page_start": sec["start"] + 1, "page_end": sec["end"]})
    return chunks


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", type=Path, default=RAW_DIR / "textbook_pdf" / "ingredients_canadian_baker.pdf")
    ap.add_argument("--out", type=Path, default=PROCESSED_DIR / "textbook_chunks.jsonl")
    ap.add_argument("--limit", type=int, default=0, help="테스트용: 새로 N개만 번역")
    args = ap.parse_args()

    if not args.pdf.exists():
        raise SystemExit(f"{args.pdf} 가 없습니다. {URL} 에서 Digital PDF 를 받아 넣어 주세요.")
    src = english_chunks(args.pdf)
    done = set()
    if args.out.exists():
        done = {json.loads(l)["id"] for l in args.out.read_text(encoding="utf-8").splitlines() if l.strip()}
    todo = [c for c in src if c["id"] not in done]
    if args.limit:
        todo = todo[: args.limit]
    print(f"영어 청크 {len(src)}개, 번역 완료 {len(done)}개, 이번에 번역 {len(todo)}개")

    menu_words, symptom_words = load_keywords()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("a", encoding="utf-8") as f:
        for i, c in enumerate(todo, 1):
            res = chat_json(SYSTEM, f"[장] {c['chapter']}\n[절] {c['title']}\n\n{c['text_en']}")
            ko = (res.get("text_ko") or "").strip()
            if not ko:
                print(f"  [{i}] 번역 비어 있음, 건너뜀: {c['id']}")
                continue
            useful = bool(res.get("useful_for_diagnosis")) or any(w in ko for w in DEFECT_WORDS)
            row = {
                "id": c["id"],
                "text": ko,
                "metadata": {
                    "source": "재료 교재",
                    "source_title": SOURCE,
                    "source_author": AUTHOR,
                    "license": LICENSE,
                    "url": URL,
                    "kind": "ingredient_function",
                    "file": args.pdf.name,
                    "category": "제과제빵",
                    "chapter": c["chapter"],
                    "heading": (res.get("heading_ko") or c["title"])[:80],
                    "heading_en": c["title"][:80],
                    "page_start": c["page_start"],
                    "page_end": c["page_end"],
                    "menus": ",".join(sorted({w for w in menu_words if w in ko})),
                    "symptoms": ",".join(sorted({w for w in symptom_words if symptom_in(w, ko)})),
                    # search_knowledge 가 is_defect=True 만 찾으므로, 실패 분석에 쓸 원리 설명은 True
                    "is_defect": useful,
                    "text_en": c["text_en"][:2000],
                },
            }
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            print(f"  [{i}/{len(todo)}] {c['title']} (진단용={useful})")
    total = sum(1 for l in args.out.read_text(encoding="utf-8").splitlines() if l.strip())
    print(f"완료: 누적 {total}개 → {args.out}")


if __name__ == "__main__":
    main()
