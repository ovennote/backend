# OVENOTE backend — Django + gunicorn (OVENOTE-150)
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 의존성만 먼저 설치해서 코드만 바뀌었을 때는 이 층을 재사용한다
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# SQLite·업로드 사진·collectstatic 결과는 named volume에 둔다 (docker-compose.yml)
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /var/lib/ovenote/db /var/lib/ovenote/media /var/lib/ovenote/static \
    && chown -R app:app /var/lib/ovenote \
    && chmod +x docker-entrypoint.sh

ENV DJANGO_DEBUG=0 \
    SQLITE_PATH=/var/lib/ovenote/db/db.sqlite3 \
    MEDIA_ROOT=/var/lib/ovenote/media \
    STATIC_ROOT=/var/lib/ovenote/static

USER app
EXPOSE 8000

ENTRYPOINT ["./docker-entrypoint.sh"]
# SQLite라 워커를 많이 두지 않는다. LLM 응답을 기다리는 요청이 있어 timeout은 넉넉히
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "120", "--access-logfile", "-"]
