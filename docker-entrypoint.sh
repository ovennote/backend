#!/bin/sh
# 컨테이너가 뜰 때마다 DB 스키마·기준 데이터·정적 파일을 맞춘 뒤 서버를 띄운다 (모두 여러 번 실행해도 안전)
set -e

python manage.py migrate --noinput
python manage.py load_menus
python manage.py load_recipes
python manage.py collectstatic --noinput

exec "$@"
