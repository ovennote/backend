import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.management.color import no_style
from django.db import connection, transaction

from bakings.models import Menu, SymptomTag

DEFAULT_PATH = Path(settings.BASE_DIR) / 'data' / 'seed' / 'menus.json'


class Command(BaseCommand):
    help = '팀 시드(data/seed/menus.json)의 메뉴·실패 증상 태그를 DB에 적재한다. 여러 번 실행해도 안전(upsert).'

    def add_arguments(self, parser):
        parser.add_argument('--path', type=Path, default=DEFAULT_PATH, help='menus.json 경로')

    @transaction.atomic
    def handle(self, *args, path, **options):
        if not path.exists():
            raise CommandError(f'시드 파일이 없습니다: {path}')
        menus = json.loads(path.read_text(encoding='utf-8'))

        menu_count = symptom_count = 0
        for m in menus:
            # 시드의 menuId·symptomId를 PK로 그대로 쓴다 → 다른 시드(레시피 등)의 FK와 AI RAG 문서 ID가 맞물림
            menu, _ = Menu.objects.update_or_create(
                pk=m['menuId'],
                defaults={
                    'name': m['name'],
                    'category': m['category'],
                    'aliases': m.get('aliases') or [],
                    'image_url': m.get('imageUrl') or '',
                },
            )
            menu_count += 1
            for s in m['symptoms']:
                SymptomTag.objects.update_or_create(
                    pk=s['symptomId'],
                    defaults={
                        'menu': menu,
                        'name': s['name'],
                        'description': s['description'],
                        'causes': s.get('causes') or [],
                        'fixes': s.get('fixes') or [],
                    },
                )
                symptom_count += 1

        # PK를 직접 지정해 넣으면 PostgreSQL 시퀀스가 따라오지 않아, 이후 관리자 화면 등에서
        # 새로 만들 때 PK 1부터 다시 시도하며 충돌한다 → 시퀀스를 현재 최대값으로 맞춘다 (SQLite는 빈 목록)
        with connection.cursor() as cursor:
            for sql in connection.ops.sequence_reset_sql(no_style(), [Menu, SymptomTag]):
                cursor.execute(sql)

        self.stdout.write(self.style.SUCCESS(f'메뉴 {menu_count}개, 증상 태그 {symptom_count}개 적재 완료'))
