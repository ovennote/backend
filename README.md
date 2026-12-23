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

### 안 쓰는 사진 정리

```sh
docker compose exec backend python manage.py cleanup_uploads                     # 올리고 글에 안 붙인 지 24시간 지난 버전 사진
docker compose exec backend python manage.py cleanup_uploads --files --dry-run   # DB에 없는 파일 미리 보기
docker compose exec backend python manage.py cleanup_uploads --files             # DB에 없는 파일까지 지우기
```

- 컨테이너가 뜰 때 첫 줄(안 붙인 사진만)을 자동으로 실행해요. `--hours N`으로 기준 시간을 바꿀 수 있어요(1 이상)
- `--files`는 media의 `versions`·`covers`·`profiles`만 보고, 방금 올린 파일(기준 시간 안)은 건드리지 않아요. DB에 사진이 하나도 없으면(DB 경로를 잘못 잡았을 때) 멈춰요

### 시연 데이터 (발표용)

```sh
docker compose exec backend python manage.py load_demo            # 넣기 (다시 실행하면 지우고 새로 만듦)
docker compose exec backend python manage.py load_demo --delete   # 시연 데이터만 지우기
python manage.py load_demo                                        # Docker 없이 로컬에서
```

- 더미 계정 4개, 비밀번호는 모두 `ovenote1234!`: `main@demo.ovenote`(몽글베이커, 시연 주인공) · `butter@demo.ovenote`(버터한스푼) · `dawn@demo.ovenote`(새벽반죽) · `canele@demo.ovenote`(까눌레요정)
- 몽글베이커의 마카롱 시리즈: ver1 피에 없음·윗면 갈라짐(별 1) → ver2 속 빔(별 3) → ver3 극복(별 5), AI 분석·비교 결과는 미리 써 둔 고정 문장
- 서버(Docker)는 컨테이너가 뜰 때 `load_demo --if-missing`을 자동으로 실행해서, 시연 계정이 없을 때만 넣어요.
- GMS를 부르지 않아요(크레딧 0). `@demo.ovenote` 계정만 지우고 다시 만들어서 진짜 회원 데이터는 그대로예요

## CI/CD (GitHub Actions → Lightsail)

`.github/workflows/ci-cd.yml` (frontend 저장소에도 같은 이름으로 있음)

| 언제 | 하는 일 |
|---|---|
| PR, develop push | 테스트. backend: `makemigrations --check` + `manage.py test`(AI 키 없이) / frontend: vitest + 빌드 |
| develop push + 테스트 통과 | 서버에 배포 전용 키로 SSH → [`deploy/deploy.sh`](deploy/deploy.sh) |
| Actions 탭 → CI/CD → Run workflow | 손으로 다시 배포 (테스트부터) |

`deploy.sh`가 하는 일: backend·frontend `develop` 받기(fast-forward만, 서버에서 고친 게 있으면 멈춤) → `docker compose up -d --build` → `/api/v1/`이 응답할 때까지 최대 3분 기다림 → 이전 이미지 정리.
두 저장소가 동시에 머지돼도 서버에서 하나씩 돌아요(`flock`).

### 처음 한 번: 서버 준비

서버 폴더는 `~/ovenote/backend`, `~/ovenote/frontend` (위 'Docker로 실행'과 같음). `.env`, `data/processed/chroma`는 git 밖이라 배포해도 그대로예요.

1. **배포 전용 키 만들기 (내 컴퓨터)** — Lightsail 기본 키는 GitHub에 올리지 않아요

   ```sh
   ssh-keygen -t ed25519 -N '' -C ovenote-github-deploy -f ~/ovenote-deploy-key
   ```

2. **서버에 등록하면서 "deploy.sh만 실행"으로 묶기** — 키가 새어도 셸은 못 열어요

   ```sh
   KEY=~/.ssh/LightsailDefaultKey-ap-northeast-2.pem   # 지금 쓰는 접속 키
   HOST=54.180.180.41
   ( printf 'command="bash /home/ubuntu/ovenote/backend/deploy/deploy.sh",restrict '; cat ~/ovenote-deploy-key.pub ) \
     | ssh -i $KEY ubuntu@$HOST 'cat >> ~/.ssh/authorized_keys'
   ssh -i ~/ovenote-deploy-key ubuntu@$HOST   # 배포가 한 번 돌고 끝나면 성공
   ```

3. **GitHub Secrets 등록** — backend·frontend **두 저장소 모두**: Settings → Secrets and variables → Actions → New repository secret

   | 이름 | 값 |
   |---|---|
   | `DEPLOY_HOST` | `54.180.180.41` |
   | `DEPLOY_SSH_KEY` | `cat ~/ovenote-deploy-key` 출력 전체 (`-----BEGIN`부터 `END-----`까지) |
   | `DEPLOY_KNOWN_HOSTS` | `ssh-keyscan -t ed25519 54.180.180.41 2>/dev/null` 출력 한 줄 |

   `DEPLOY_KNOWN_HOSTS`는 처음 서버에 접속할 때 본 지문과 같은지 `ssh-keygen -lf <(ssh-keyscan -t ed25519 54.180.180.41 2>/dev/null)`로 확인해요.
   등록이 끝나면 내 컴퓨터의 `~/ovenote-deploy-key`는 지워도 돼요(다시 필요하면 1번부터).
   Secrets가 없으면 배포 단계는 경고만 남기고 건너뛰어요.

### HTTPS (서버 앞단 Caddy)

서버에는 Caddy가 443을 받아 `127.0.0.1:8080`(web)으로 넘겨요. 도메인 없이 IP 인증서(Let's Encrypt, 약 6일짜리를 Caddy가 자동 갱신)를 써요.

```
# /etc/caddy/Caddyfile
{
	default_sni 54.180.180.41   # 브라우저는 IP로 접속할 때 SNI를 안 보냄 → 없으면 ERR_SSL_PROTOCOL_ERROR
}
54.180.180.41 {
	tls {
		issuer acme {
			profile shortlived   # IP 인증서는 shortlived만 발급됨
		}
	}
	reverse_proxy 127.0.0.1:8080
}
```

이때 서버 `.env`:

```
WEB_PORT=8080
DJANGO_ALLOWED_HOSTS=54.180.180.41
DJANGO_CSRF_TRUSTED_ORIGINS=https://54.180.180.41
DJANGO_HTTPS=1
DJANGO_NUM_PROXIES=2      # Caddy + nginx
```

Lightsail 방화벽은 22·80·443만 열어요(8080은 닫힌 채로).

## 로컬 개발

Docker 없이 `python manage.py runserver`로 실행하면 지금처럼 `DEBUG=True`, `db.sqlite3`, `media/`를 그대로 써요. 위 환경변수는 Docker에서만 바뀌어요.
