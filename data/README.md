# data/ — 데이터 수집·가공 파이프라인

Python 3.11, 백엔드(Django)와 같은 가상환경에서 돌려도 됨.

```bash
cd data
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env    # 키 채우기
pytest -q               # 오프라인 테스트
```

## 바로 쓸 수 있는 결과물 (커밋됨)
| 파일 | 내용 |
|---|---|
| `seed/menus.json` | 메뉴 22개(제과 15·제빵 7) + 실패 증상 태그 86개. 증상마다 설명·원인·개선 방법 |
| `seed/recipes_ko.json` | 메뉴별 기본 레시피 22개. API 명세 `VersionRequest`와 같은 ingredients/steps/bake 구조 |

`verified: false` = 팀이 직접 구워 보거나 교재로 확인 전. 확인하면 true 로.

## 실행 순서
| 순서 | 명령 | 필요한 것 | 결과 |
|---|---|---|---|
| 1 | `python -m scripts.weather.kma 37.50 127.04` | DATA_GO_KR_KEY | 현재 기온·습도 (백엔드에서 `current_weather()` import) |
| 2 | ncs.go.kr 에서 제과·제빵 학습모듈 PDF를 `raw/ncs_pdf/`에 저장 (파일명 앞에 `제과_`/`제빵_`) | 수동 | |
| 3 | `python -m scripts.ncs.chunk_pdfs` | - | `processed/ncs_chunks.jsonl` |
| 4 | `python -m scripts.ncs.build_index --reset` | GMS_KEY | `processed/chroma/` (팀 시드 지식 + NCS 청크) |
| 5 | `python -m scripts.ncs.search "식빵 옆면이 주저앉음" 식빵` | GMS_KEY | RAG 검색 확인 |
| 6 | `python -m scripts.recipes.fetch_themealdb` | - | `raw/themealdb/desserts.json` |
| 7 | `python -m scripts.recipes.translate_recipes --limit 3` → 확인 후 전체 | GMS_KEY | `processed/recipes_themealdb_ko.json` |
| 7-1 | `python -m scripts.recipes.fetch_youtube` | YOUTUBE_API_KEY | `raw/youtube/candidates.json` (설명란에 배합 있는 영상, 메뉴당 3개) |
| 7-2 | `python -m scripts.recipes.extract_youtube --limit 3` → 확인 후 전체 | GMS_KEY (영상당 1회) | `processed/recipes_youtube_ko.json` |
| 7-3 | `python -m scripts.textbook.chunk_translate --limit 5` → 확인 후 전체, 다음 `build_index` | GMS_KEY (청크당 1회, 약 218회) | `processed/textbook_chunks.jsonl` (재료 교재, CC BY 4.0) |
| 8 | `python -m scripts.build_fixture --app bakings --with-themealdb --with-youtube` | - | `processed/fixtures/seed.json` → `manage.py loaddata` |
| - | `python -m scripts.naver.blog_search "마카롱 피에 원인"` | NAVER_HUB 키 | RAG 폴백 (저장 X) |

- GMS 주소가 다르면 `.env`의 `GMS_BASE_URL`만 바꾸면 됨 (OpenAI SDK 호환).
- fixture 모델명(Menu/Symptom/SeedRecipe)은 ERD 확정 전 가정. 바뀌면 `scripts/build_fixture.py`만 수정.
- `raw/`, `processed/chroma/`, `.env`는 커밋 안 함.

## 출처·라이선스
- 날씨: 기상청 단기예보 조회서비스(공공누리 1유형, 출처 표시)
- NCS 학습모듈: 교육부·한국직업능력연구원. 원문 길게 노출 X, AI 근거로만 사용하고 출처 표시
- TheMealDB: 개발용 키 1, 레시피 화면에 원문 링크 표시
- YouTube 레시피: 채널명·영상 링크를 함께 표시(설명란 원문은 저장 X, 배합만 구조화)
- 재료 교재: "Understanding Ingredients for the Canadian Baker", BC Cook Articulation Committee, BCcampus, CC BY 4.0 (https://opentextbc.ca/ingredients/)
- 네이버 블로그 검색: 스니펫만, 저장 X, 링크 표시
