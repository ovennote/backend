# backend

## Docker로 실행 (배포)

backend·frontend 저장소를 같은 폴더 아래에 나란히 받아 두고 **backend 폴더에서** 실행해요.

```
ovenote/
├── backend/    ← docker-compose.yml
└── frontend/   ← Dockerfile, nginx.conf
```

1. `.env.example`을 `.env`로 복사하고 값을 채워요.
   - `SECRET_KEY`: 필수
   - `DATA_GO_KR_KEY`: 날씨 자동 입력용. Docker에서는 `data/.env`를 읽지 않으니 **여기에** 적어요
   - `GMS_KEY`: AI 실패 분석용 팀 키. Docker에서는 **여기에** 적어요. `LLM_MOCK=result`로 두면 키 없이 고정 응답으로 화면을 확인할 수 있어요
   - `DJANGO_ALLOWED_HOSTS`: 접속 주소(도메인·IP)를 쉼표로. 예: `13.124.0.1`
   - `DJANGO_CSRF_TRUSTED_ORIGINS`: 관리자 로그인용. 예: `http://13.124.0.1`
   - `WEB_PORT`: 서버에서 열 포트. 비우면 8080, 서버에서는 보통 80
2. 지식자료 벡터DB(Chroma) 폴더를 `backend/data/processed/chroma/`에 둬요.
   - git과 이미지에 들어가지 않아서 **서버마다 직접 복사**해야 해요(팀 공유 파일, 약 25MB).
     `data/processed/chroma/chroma.sqlite3`가 보이면 맞게 둔 거예요
   - 리눅스 서버에서는 컨테이너 사용자(uid 1000)가 쓸 수 있게 한 번 권한을 줘요:
     `sudo chown -R 1000:1000 data/processed/chroma`
   - 폴더가 없어도 서버는 떠요. 대신 챗봇·AI 분석이 지식자료 없이 답해요
3. 실행

   ```sh
   docker compose up -d --build
   ```

   컨테이너가 뜰 때마다 `migrate` → `load_menus` → `load_recipes` → `collectstatic`을 자동으로 해요.
4. 접속: `http://localhost:8080` (API 문서는 `/api/docs/`)

### 구성

| 서비스 | 내용 |
|---|---|
| `backend` | Django + gunicorn (워커 3개). 바깥으로 포트를 열지 않음 |
| `web` | Vue 빌드 결과를 nginx로 서빙. `/api`·`/admin`은 backend로 넘기고, `/media`·`/static`은 volume에서 바로 줌 |

| volume | 내용 |
|---|---|
| `db` | SQLite 파일 (`/var/lib/ovenote/db/db.sqlite3`) |
| `media` | 업로드한 사진 |
| `static` | collectstatic 결과 (관리자 화면 CSS 등) |

| 폴더 연결 | 내용 |
|---|---|
| `./data/processed/chroma` → `/var/lib/ovenote/chroma` | 지식자료 벡터DB. 서버의 이 폴더를 그대로 씀(`CHROMA_DIR`). 지식자료를 바꾸면 폴더만 바꾸고 `docker compose restart backend` |

`docker compose down`은 volume을 남겨요. **`down -v`는 DB와 사진까지 지우니** 조심하세요.

### 자주 쓰는 명령

```sh
docker compose logs -f backend                      # 로그
docker compose exec backend python manage.py createsuperuser
docker compose exec backend python manage.py shell -c "from ai.services import rag; print(rag.get_collection().count())"   # 지식자료 개수 (GMS 안 씀)
docker compose up -d --build                        # 코드 받은 뒤 다시 배포
```

## 로컬 개발

Docker 없이 `python manage.py runserver`로 실행하면 지금처럼 `DEBUG=True`, `db.sqlite3`, `media/`를 그대로 써요. 위 환경변수는 Docker에서만 바뀌어요.
