#!/bin/sh
# 컨테이너가 뜰 때마다 DB 스키마·기준 데이터·정적 파일을 맞춘 뒤 서버를 띄운다 (모두 여러 번 실행해도 안전)
set -e

python manage.py migrate --noinput
python manage.py load_menus
python manage.py load_recipes
# 발표 시연용 더미 계정·글 (없을 때만 넣음, GMS 안 씀). 실패해도 서버는 뜨게 한다
python manage.py load_demo --if-missing || echo '시연 데이터 적재 실패 — 서버는 계속 띄움'
python manage.py collectstatic --noinput

exec "$@"
