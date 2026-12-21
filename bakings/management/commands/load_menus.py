import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.management.color import no_style
from django.db import connection, transaction

from bakings.models import Menu, SymptomTag

DEFAULT_PATH = Path(settings.BASE_DIR) / 'data' / 'seed' / 'menus.json'
# 분류표 (OVENOTE-172): 대분류 › 중분류 › 메뉴 순서와 새 메뉴(증상 태그·레시피 없이 이름만)
TAXONOMY_PATH = Path(settings.BASE_DIR) / 'data' / 'seed' / 'menu_taxonomy.json'


class Command(BaseCommand):
    help = ('팀 시드(data/seed/menus.json)의 메뉴·실패 증상 태그와 분류표(menu_taxonomy.json)를 DB에 적재한다. '
            '여러 번 실행해도 안전(upsert).')

    def add_arguments(self, parser):
        parser.add_argument('--path', type=Path, default=DEFAULT_PATH, help='menus.json 경로')
        parser.add_argument('--taxonomy', type=Path, default=TAXONOMY_PATH, help='menu_taxonomy.json 경로')

    @transaction.atomic
    def handle(self, *args, path, taxonomy, **options):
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

        self.symptom_count = 0
        added, placed = self._apply_taxonomy(taxonomy)
        symptom_count += self.symptom_count

        # PK를 직접 지정해 넣으면 PostgreSQL 시퀀스가 따라오지 않아, 이후 관리자 화면 등에서
        # 새로 만들 때 PK 1부터 다시 시도하며 충돌한다 → 시퀀스를 현재 최대값으로 맞춘다 (SQLite는 빈 목록)
        with connection.cursor() as cursor:
            for sql in connection.ops.sequence_reset_sql(no_style(), [Menu, SymptomTag]):
                cursor.execute(sql)

        self.stdout.write(self.style.SUCCESS(
            f'메뉴 {menu_count}개, 증상 태그 {symptom_count}개 적재 완료 (분류표: 새 메뉴 {added}개, 분류 {placed}개)'
        ))

    def _apply_taxonomy(self, path):
        """분류표 순서대로 대분류·중분류·순서를 매긴다. 'new' 메뉴는 없으면 만든다(PK 고정).
        팀 시드에 있는 메뉴는 이미 적재된 것만 고친다 — 시드 일부만 넣는 테스트·도구가 깨지지 않게."""
        if not path.exists():
            raise CommandError(f'분류표 파일이 없습니다: {path}')
        data = json.loads(path.read_text(encoding='utf-8'))
        categories = set(Menu.Category.values)
        added = placed = 0
        order = 0
        for category in data['categories']:
            if category['name'] not in categories:
                raise CommandError(f"분류표의 대분류가 Menu.Category에 없습니다: {category['name']}")
            for group in category['groups']:
                for m in group['menus']:
                    order += 1
                    values = {'category': category['name'], 'group': group['name'], 'sort_order': order}
                    # 서버가 뜰 때(docker-entrypoint) 돌므로 어긋난 행은 멈추지 않고 경고만 남기고 건너뛴다
                    menu = Menu.objects.filter(name=m['name']).first()
                    if menu is None and m.get('new'):
                        if Menu.objects.filter(pk=m['menuId']).exists():
                            self.stderr.write(f"분류표 건너뜀: {m['menuId']}번은 이미 다른 메뉴예요 ({m['name']})")
                            continue
                        menu = Menu.objects.create(pk=m['menuId'], name=m['name'], aliases=m.get('aliases') or [], **values)
                        added += 1
                    if menu is None:
                        continue  # 팀 시드 일부만 적재한 경우
                    if not m.get('new') and menu.pk != m['menuId']:
                        self.stderr.write(f"분류표 확인 필요: {m['name']}의 번호가 시드({m['menuId']})와 달라요 ({menu.pk})")
                    Menu.objects.filter(pk=menu.pk).update(**values)
                    placed += 1
                    if m.get('new'):
                        self.symptom_count += self._load_symptoms(menu, m.get('symptoms') or [])
        return added, placed

    def _load_symptoms(self, menu, symptoms):
        """새 메뉴의 실패 증상 태그. 메뉴에 증상이 하나도 없으면 글(버전)을 저장할 수 없어서 함께 넣는다.
        증상 번호를 다른 메뉴가 쓰고 있으면 건너뛴다(관리자가 직접 만든 태그 보호)."""
        count = 0
        for s in symptoms:
            other = SymptomTag.objects.filter(pk=s['symptomId']).exclude(menu=menu).first()
            if other is not None:
                self.stderr.write(f"증상 건너뜀: {s['symptomId']}번은 이미 다른 메뉴의 태그예요 ({other})")
                continue
            SymptomTag.objects.update_or_create(
                pk=s['symptomId'],
                defaults={'menu': menu, 'name': s['name'], 'description': s['description'],
                          'causes': s.get('causes') or [], 'fixes': s.get('fixes') or []},
            )
            count += 1
        return count
