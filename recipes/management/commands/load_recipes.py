import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from bakings.models import Menu, Version
from recipes.models import Recipe
from recipes.checks import check_recipes, mark_verified
from recipes.tagging import tag_recipes

DATA_DIR = Path(settings.BASE_DIR) / 'data'
DEFAULT_SEED = DATA_DIR / 'seed' / 'recipes_ko.json'
DEFAULT_YOUTUBE = DATA_DIR / 'processed' / 'recipes_youtube_ko.json'
DEFAULT_THEMEALDB = DATA_DIR / 'processed' / 'recipes_themealdb_ko.json'
DEFAULT_NCS = DATA_DIR / 'processed' / 'recipes_ncs_ko.json'

REST_TYPES = set(Version.RestType.values)
# 수집 데이터에는 '냉장'이 섞여 있다. 버전의 휴지 종류(휴지·발효·건조) 중 반죽을 차게 쉬게 하는 '휴지'로 맞춘다
REST_TYPE_ALIASES = {'냉장': Version.RestType.REST}
UNIT_MAX = 10


def normalize_ingredients(items):
    """버전 작성 폼에 그대로 옮길 수 있게 {name, amount: 숫자|null, unit: 문자열}로 맞춘다.

    '약간'처럼 숫자가 아닌 양은 amount를 비우고 unit 쪽에 남긴다(버전 재료 검증과 같은 규칙).
    """
    result = []
    for item in items or []:
        name = str(item.get('name') or '').strip()
        if not name:
            continue
        amount = item.get('amount')
        unit = str(item.get('unit') or '').strip()
        if not isinstance(amount, (int, float)) or isinstance(amount, bool):
            unit = f'{amount or ""} {unit}'.strip()
            amount = None
        result.append({'name': name[:50], 'amount': amount, 'unit': unit[:UNIT_MAX]})
    return result


def bake_fields(bake):
    bake = bake or {}
    rest_type = REST_TYPE_ALIASES.get(bake.get('restType'), bake.get('restType'))
    return {
        'oven_temp': bake.get('ovenTemp'),
        'bake_minutes': bake.get('bakeMinutes'),
        'rest_minutes': bake.get('restMinutes'),
        'rest_type': rest_type if rest_type in REST_TYPES else '',
    }


def read_json(path):
    if not path.exists():
        raise CommandError(f'레시피 파일이 없습니다: {path}')
    return json.loads(path.read_text(encoding='utf-8'))


class Command(BaseCommand):
    help = ('기본 레시피(팀 시드 · YouTube · TheMealDB · NCS 학습모듈)를 DB에 적재한다. load_menus 다음에 실행. '
            '여러 번 실행해도 안전(upsert).')

    def add_arguments(self, parser):
        parser.add_argument('--seed', type=Path, default=DEFAULT_SEED, help='팀 시드 recipes_ko.json')
        parser.add_argument('--youtube', type=Path, default=DEFAULT_YOUTUBE, help='YouTube 추출 레시피')
        parser.add_argument('--themealdb', type=Path, default=DEFAULT_THEMEALDB, help='TheMealDB 번역 레시피')
        parser.add_argument('--ncs', type=Path, default=DEFAULT_NCS, help='NCS 학습모듈 배합표 레시피')

    @transaction.atomic
    def handle(self, *args, seed, youtube, themealdb, ncs, **options):
        menus = {m.id: m for m in Menu.objects.all()}
        if not menus:
            raise CommandError('메뉴가 비어 있습니다. 먼저 `python manage.py load_menus`를 실행해 주세요.')
        # TheMealDB·YouTube 가공 파일의 '기타'는 '우리 메뉴에 없음'이라는 뜻이라 메뉴 없이 둔다.
        # 분류표(OVENOTE-172)에 생긴 '기타' 메뉴에 붙이면 다른 메뉴 페이지에서 고를 수 없게 된다
        menu_by_name = {m.name: m for m in menus.values() if m.category != Menu.Category.OTHER}

        counts = {}
        skipped_urls = []  # 파일에 "skipped": true 로 적힌, 서비스에서 뺀 레시피의 원문 링크

        def upsert(lookup, fields):
            source_type = lookup['source_type']
            recipe = Recipe.objects.filter(**lookup).first()
            if recipe is None:
                Recipe.objects.create(**lookup, **fields)
            else:
                for key, value in fields.items():
                    setattr(recipe, key, value)
                recipe.save()
            counts[source_type] = counts.get(source_type, 0) + 1

        def common(r):
            return {
                'servings': str(r.get('servings') or '')[:50],
                'ingredients': normalize_ingredients(r.get('ingredients')),
                'steps': [str(s).strip() for s in r.get('steps') or [] if str(s).strip()],
                'image_url': r.get('imageUrl') or '',
                'verified': bool(r.get('verified')),
                **bake_fields(r.get('bake')),
            }

        # 팀 시드는 링크가 없어 (메뉴, 제목)으로 같은 레시피를 찾는다
        for r in read_json(seed):
            menu = menus.get(r['menuId'])
            upsert(
                {'source_type': Recipe.SourceType.SEED, 'menu': menu, 'title': r['title'][:100]},
                {**common(r), 'source_name': r.get('source') or 'OVENOTE 제공', 'source_url': ''},
            )

        # 외부 레시피는 원문 링크가 고유하다
        for r in read_json(youtube):
            if r.get('skipped'):
                skipped_urls.append(r['sourceUrl'])
                continue
            upsert(
                {'source_type': Recipe.SourceType.YOUTUBE, 'source_url': r['sourceUrl']},
                {**common(r), 'menu': menus.get(r.get('menuId')), 'title': r['title'][:100],
                 'source_name': (r.get('channel') or 'YouTube')[:100]},
            )

        for r in read_json(themealdb):
            if r.get('skipped'):
                skipped_urls.append(r['sourceUrl'])
                continue
            # 오븐을 쓰지 않는 레시피(튀김·냉장 디저트 등)는 서비스 범위 밖
            if not r.get('is_baked'):
                continue
            upsert(
                {'source_type': Recipe.SourceType.THEMEALDB, 'source_url': r['sourceUrl']},
                {**common(r), 'menu': menu_by_name.get(r.get('menu')), 'title': r['title'][:100],
                 'source_name': 'TheMealDB'},
            )

        # NCS 학습모듈은 링크가 학습모듈 사이트 하나라 (출처, 제목)으로 같은 레시피를 찾는다
        for r in read_json(ncs):
            upsert(
                {'source_type': Recipe.SourceType.NCS, 'title': r['title'][:100]},
                {**common(r), 'menu': menu_by_name.get(r.get('menu')),
                 'source_name': (r.get('sourceName') or 'NCS 학습모듈')[:100], 'source_url': r.get('sourceUrl') or ''},
            )

        # 전에 적재해 둔 DB(배포 서버)에서도 뺀 레시피를 지운다. 이 레시피로 시작한 베이킹 페이지는 남고 연결만 비워진다
        Recipe.objects.filter(source_url__in=skipped_urls).delete()

        tag_recipes(Recipe.objects.select_related('menu'))  # 난이도·핵심 기술도 같이 채운다 (OVENOTE-113)
        # 자동 검수: 통과하면 verified=True (파일에 verified=true 로 적힌 팀 확인 레시피는 그대로) (OVENOTE-142)
        recipes = list(Recipe.objects.all())
        mark_verified(recipes, check_recipes(recipes))

        summary = ', '.join(f'{Recipe.SourceType(k).label} {v}개' for k, v in counts.items())
        self.stdout.write(self.style.SUCCESS(f'기본 레시피 {sum(counts.values())}개 적재 완료 ({summary})'))
