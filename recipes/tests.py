import json
import tempfile
from io import StringIO
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APITestCase

from bakings.models import BakingPage, Menu, Version
from bakings.serializers import BakeSerializer, IngredientSerializer

from .models import Recipe


def load_menus():
    call_command('load_menus', stdout=StringIO())


def load_recipes(**kwargs):
    out = StringIO()
    call_command('load_recipes', stdout=out, **kwargs)
    return out.getvalue()


def write_json(directory, name, data):
    path = Path(directory) / name
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return path


class LoadRecipesCommandTests(TestCase):
    def test_requires_menus_first(self):
        with self.assertRaisesMessage(CommandError, 'load_menus'):
            load_recipes()
        self.assertFalse(Recipe.objects.exists())

    def test_loads_all_sources(self):
        load_menus()
        output = load_recipes()

        self.assertIn('211개', output)
        self.assertEqual(Recipe.objects.filter(source_type=Recipe.SourceType.SEED).count(), 22)
        self.assertEqual(Recipe.objects.filter(source_type=Recipe.SourceType.YOUTUBE).count(), 73)
        # TheMealDB는 오븐을 쓰는 레시피만
        self.assertEqual(Recipe.objects.filter(source_type=Recipe.SourceType.THEMEALDB).count(), 103)
        # NCS 학습모듈 배합표 (OVENOTE-141). 우리 메뉴와 분명히 같은 것만 메뉴가 붙고, 학습모듈 이름이 출처로 남는다
        self.assertEqual(Recipe.objects.filter(source_type=Recipe.SourceType.NCS).count(), 13)
        chiffon = Recipe.objects.get(source_type=Recipe.SourceType.NCS, title='시폰케이크')
        self.assertEqual(chiffon.menu, Menu.objects.get(name='시폰케이크'))
        self.assertIn('LM2102010102', chiffon.source_name)
        self.assertIsNone(Recipe.objects.get(source_type=Recipe.SourceType.NCS, title='밤과자').menu)

        macaron = Recipe.objects.get(source_type=Recipe.SourceType.SEED, title='기본 마카롱')
        self.assertEqual(macaron.menu, Menu.objects.get(name='마카롱'))
        self.assertEqual(macaron.oven_temp, 150)
        self.assertEqual(macaron.rest_type, Version.RestType.DRY)
        self.assertEqual(macaron.source_name, 'OVENOTE 제공')
        self.assertEqual(macaron.source_url, '')

        youtube = Recipe.objects.filter(source_type=Recipe.SourceType.YOUTUBE).first()
        self.assertTrue(youtube.source_url.startswith('https://www.youtube.com/'))
        self.assertNotEqual(youtube.source_name, '')

    def test_rerun_updates_instead_of_duplicating(self):
        load_menus()
        load_recipes()
        Recipe.objects.filter(title='기본 마카롱').update(oven_temp=999)
        load_recipes()
        self.assertEqual(Recipe.objects.count(), 211)
        self.assertEqual(Recipe.objects.get(title='기본 마카롱').oven_temp, 150)

    def test_skipped_recipes_are_removed_from_existing_db(self):
        """파일에서 뺀 레시피는 이미 적재된 DB에서도 지워지고, 그 레시피로 시작한 페이지는 남는다."""
        load_menus()
        url = 'https://www.themealdb.com/meal/1'
        meal = {'title': '레몬 타르트', 'menu': '타르트', 'is_baked': True, 'ingredients': [], 'steps': [],
                'bake': None, 'sourceUrl': url}
        with tempfile.TemporaryDirectory() as tmp:
            empty = write_json(tmp, 'empty.json', [])
            files = {'seed': empty, 'youtube': empty, 'ncs': empty}
            load_recipes(themealdb=write_json(tmp, 'meal.json', [meal]), **files)
            recipe = Recipe.objects.get(source_url=url)
            user = get_user_model().objects.create_user(email='a@a.com', password='pw12345!', nickname='가')
            page = BakingPage.objects.create(user=user, menu=recipe.menu, title='내 타르트', base_recipe=recipe)
            load_recipes(themealdb=write_json(tmp, 'meal.json', [{**meal, 'skipped': True}]), **files)
        self.assertFalse(Recipe.objects.exists())
        page.refresh_from_db()
        self.assertIsNone(page.base_recipe)

    def test_loaded_recipes_fit_version_form(self):
        """재료·굽기를 그대로 ver.1 작성 폼에 옮겨도 버전 검증을 통과해야 한다."""
        load_menus()
        load_recipes()
        for recipe in Recipe.objects.all():
            ingredients = IngredientSerializer(data=recipe.ingredients, many=True)
            self.assertTrue(ingredients.is_valid(), (recipe.title, ingredients.errors))
            self.assertIn(recipe.rest_type, [''] + list(Version.RestType.values))
            if recipe.oven_temp and recipe.bake_minutes:
                bake = BakeSerializer(data={
                    'ovenTemp': recipe.oven_temp, 'bakeMinutes': recipe.bake_minutes,
                    'restMinutes': recipe.rest_minutes, 'restType': recipe.rest_type,
                })
                self.assertTrue(bake.is_valid(), (recipe.title, bake.errors))

    def test_normalizes_rest_type_and_free_text_amounts(self):
        load_menus()
        with tempfile.TemporaryDirectory() as tmp:
            seed = write_json(tmp, 'seed.json', [{
                'menuId': 3, 'title': '버터 쿠키', 'servings': None,
                'ingredients': [
                    {'name': ' 버터 ', 'amount': 100, 'unit': 'g'},
                    {'name': '소금', 'amount': '약간', 'unit': None},
                    {'name': '', 'amount': 1, 'unit': 'g'},
                ],
                'steps': ['섞는다', '  ', '굽는다'],
                'bake': {'ovenTemp': 170, 'bakeMinutes': 12, 'restMinutes': 60, 'restType': '냉장'},
                'source': 'OVENOTE 제공', 'verified': True,
            }])
            youtube = write_json(tmp, 'yt.json', [
                {'skipped': True, 'sourceUrl': 'https://www.youtube.com/watch?v=skip'},
            ])
            themealdb = write_json(tmp, 'meal.json', [
                {'title': '레몬 타르트', 'menu': '타르트', 'is_baked': True, 'ingredients': [], 'steps': [],
                 'bake': None, 'sourceUrl': 'https://www.themealdb.com/meal/1', 'imageUrl': 'https://img/1.jpg'},
                {'title': '푸딩', 'menu': '기타', 'is_baked': True, 'ingredients': [], 'steps': [],
                 'bake': None, 'sourceUrl': 'https://www.themealdb.com/meal/2'},
                {'title': '튀김', 'menu': '기타', 'is_baked': False, 'ingredients': [], 'steps': [],
                 'sourceUrl': 'https://www.themealdb.com/meal/3'},
            ])
            ncs = write_json(tmp, 'ncs.json', [])  # NCS 학습모듈 레시피(OVENOTE-141)는 이 테스트에서 넣지 않는다
            load_recipes(seed=seed, youtube=youtube, themealdb=themealdb, ncs=ncs)

        cookie = Recipe.objects.get(title='버터 쿠키')
        self.assertEqual(cookie.ingredients, [
            {'name': '버터', 'amount': 100, 'unit': 'g'},
            {'name': '소금', 'amount': None, 'unit': '약간'},
        ])
        self.assertEqual(cookie.steps, ['섞는다', '굽는다'])
        self.assertEqual(cookie.rest_type, Version.RestType.REST)  # 냉장 → 휴지
        self.assertEqual(cookie.servings, '')
        self.assertTrue(cookie.verified)

        self.assertEqual(Recipe.objects.count(), 3)
        self.assertEqual(Recipe.objects.get(title='레몬 타르트').menu.name, '타르트')
        self.assertIsNone(Recipe.objects.get(title='푸딩').menu)  # 우리 메뉴에 없는 '기타'

    def test_missing_file(self):
        load_menus()
        with self.assertRaisesMessage(CommandError, '레시피 파일이 없습니다'):
            load_recipes(seed=Path('/nonexistent/recipes.json'))


class RecipeApiTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        load_menus()
        cls.macaron = Menu.objects.get(name='마카롱')
        cls.cookie = Menu.objects.get(name='초코칩쿠키')
        base = {'ingredients': [{'name': '버터', 'amount': 100, 'unit': 'g'}], 'steps': ['섞는다', '굽는다']}
        cls.meal = Recipe.objects.create(
            title='Lemon tart', menu=None, source_type=Recipe.SourceType.THEMEALDB, source_name='TheMealDB',
            source_url='https://www.themealdb.com/meal/1', **base,
        )
        cls.youtube = Recipe.objects.create(
            title='우유 마카롱', menu=cls.macaron, source_type=Recipe.SourceType.YOUTUBE, source_name='한세 HANSE',
            source_url='https://www.youtube.com/watch?v=1', image_url='https://i.ytimg.com/vi/1/hqdefault.jpg',
            oven_temp=150, bake_minutes=14, rest_minutes=30, rest_type='건조', **base,
        )
        cls.seed = Recipe.objects.create(
            title='기본 마카롱', menu=cls.macaron, source_type=Recipe.SourceType.SEED, source_name='OVENOTE 제공',
            servings='꼬끄 약 20쌍', oven_temp=150, bake_minutes=14, **base,
        )
        cls.seed_cookie = Recipe.objects.create(
            title='초코칩 쿠키', menu=cls.cookie, source_type=Recipe.SourceType.SEED, source_name='OVENOTE 제공',
            **base,
        )

    def list(self, **params):
        return self.client.get(reverse('recipes:recipe-list'), params)

    def test_list_is_public_and_paginated_with_team_recipes_first(self):
        res = self.list()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['total'], 4)
        self.assertEqual(res.data['page'], 1)
        ids = [item['recipeId'] for item in res.data['items']]
        self.assertEqual(ids, [self.seed.id, self.seed_cookie.id, self.youtube.id, self.meal.id])

        item = res.data['items'][0]
        self.assertEqual(item, {
            'recipeId': self.seed.id, 'menuId': self.macaron.id, 'menuName': '마카롱', 'title': '기본 마카롱',
            'servings': '꼬끄 약 20쌍', 'ovenTemp': 150, 'bakeMinutes': 14, 'ingredientCount': 1, 'stepCount': 2,
            'sourceType': 'seed', 'sourceName': 'OVENOTE 제공', 'imageUrl': '', 'verified': False,
        })
        meal = res.data['items'][-1]
        self.assertIsNone(meal['menuId'])
        self.assertIsNone(meal['menuName'])

    def test_expired_token_does_not_block(self):
        self.client.credentials(HTTP_AUTHORIZATION='Bearer expired.or.broken')
        self.assertEqual(self.list().status_code, 200)

    def test_filter_by_menu(self):
        res = self.list(menuId=self.macaron.id)
        self.assertEqual([i['recipeId'] for i in res.data['items']], [self.seed.id, self.youtube.id])
        self.assertEqual(self.list(menuId=9999).data['total'], 0)

    def test_search_title_menu_and_channel(self):
        self.assertEqual([i['recipeId'] for i in self.list(q='우유').data['items']], [self.youtube.id])
        self.assertEqual(self.list(q='마카롱').data['total'], 2)  # 메뉴 이름
        self.assertEqual([i['recipeId'] for i in self.list(q='hanse').data['items']], [self.youtube.id])
        self.assertEqual(self.list(q='  ').data['total'], 4)
        self.assertEqual(self.list(q='초코칩', menuId=self.macaron.id).data['total'], 0)

    def test_invalid_query(self):
        self.assertEqual(self.list(menuId='abc').status_code, 400)
        self.assertEqual(self.list(menuId=0).status_code, 400)
        self.assertEqual(self.list(q='가' * 51).status_code, 400)

    def test_page_size(self):
        res = self.list(size=1, page=2)
        self.assertEqual(res.data['size'], 1)
        self.assertEqual([i['recipeId'] for i in res.data['items']], [self.seed_cookie.id])

    def test_browse_sizes_up_to_90(self):
        # 탐색 화면의 30·60·90개씩 보기 (OVENOTE-182). 90을 넘기면 90으로 자른다
        for size in (30, 60, 90):
            self.assertEqual(self.list(size=size).data['size'], size)
        self.assertEqual(self.list(size=500).data['size'], 90)
        self.assertEqual(self.list().data['size'], 20)

    def test_detail(self):
        res = self.client.get(reverse('recipes:recipe-detail', args=[self.youtube.id]))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['ingredients'], [{'name': '버터', 'amount': 100.0, 'unit': 'g'}])
        self.assertEqual(res.data['steps'], ['섞는다', '굽는다'])
        self.assertEqual(res.data['bake'], {'ovenTemp': 150, 'bakeMinutes': 14, 'restMinutes': 30, 'restType': '건조'})
        self.assertEqual(res.data['sourceUrl'], 'https://www.youtube.com/watch?v=1')
        self.assertEqual(res.data['sourceType'], 'youtube')
        self.assertEqual(res.data['imageUrl'], 'https://i.ytimg.com/vi/1/hqdefault.jpg')

    def test_detail_without_bake(self):
        res = self.client.get(reverse('recipes:recipe-detail', args=[self.meal.id]))
        self.assertIsNone(res.data['bake'])

    def test_detail_rest_type_blank_is_null(self):
        res = self.client.get(reverse('recipes:recipe-detail', args=[self.seed.id]))
        self.assertEqual(res.data['bake'], {'ovenTemp': 150, 'bakeMinutes': 14, 'restMinutes': None, 'restType': None})

    def test_detail_not_found(self):
        res = self.client.get(reverse('recipes:recipe-detail', args=[99999]))
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data['code'], 'RECIPE_NOT_FOUND')


class RecommendedRecipesApiTests(APITestCase):
    """GET /recipes/recommended/ — 고르는 규칙은 ai/test_recipe_recommend.py에서, 여기서는 API 모양만 본다 (OVENOTE-110)"""

    @classmethod
    def setUpTestData(cls):
        from django.contrib.auth import get_user_model

        from bakings.models import BakingPage, SymptomTag, VersionSymptom

        cls.me = get_user_model().objects.create_user(email='me@example.com', password='pw', nickname='도연')
        cls.macaron = Menu.objects.create(name='마카롱', category='제과')
        cls.cookie = Menu.objects.create(name='초코칩쿠키', category='제과')
        cls.madeleine = Menu.objects.create(name='마들렌', category='제과')
        cls.recipes = {}
        for title, menu, level, skills in [
            ('마카롱 기본', cls.macaron, 'normal', ['meringue', 'macaronage']),
            ('마카롱 어려운', cls.macaron, 'hard', ['meringue', 'macaronage']),
            ('초코칩 쿠키', cls.cookie, 'easy', ['creaming']),
            ('마들렌', cls.madeleine, 'easy', ['resting']),
            ('쉬운 머핀', None, 'easy', []),
        ]:
            cls.recipes[title] = Recipe.objects.create(
                title=title, menu=menu, difficulty=level, techniques=skills, source_type=Recipe.SourceType.SEED,
                source_name='OVENOTE 제공', image_url='https://example.com/a.jpg',
                ingredients=[{'name': '버터', 'amount': 100, 'unit': 'g'}], steps=['섞는다'],
            )
        cls.no_feet = SymptomTag.objects.create(menu=cls.macaron, name='피에 없음', description='-',
                                                causes=['마카로나주 과다로 반죽이 묽음'])
        cls.BakingPage, cls.VersionSymptom = BakingPage, VersionSymptom

    def url(self, **params):
        return reverse('recipes:recipe-recommended') + ('?' + '&'.join(f'{k}={v}' for k, v in params.items())
                                                       if params else '')

    def fail_macaron(self, base_recipe=None):
        page = self.BakingPage.objects.create(user=self.me, menu=self.macaron, title='마카롱', base_recipe=base_recipe)
        version = Version.objects.create(page=page, version_no=1, oven_temp=150, bake_minutes=14, symptom_text='-')
        self.VersionSymptom.objects.create(version=version, tag=self.no_feet)

    def test_needs_login(self):
        self.assertEqual(self.client.get(self.url()).status_code, 401)

    def test_new_user_gets_easy_recipes_from_different_menus(self):
        self.client.force_authenticate(self.me)
        res = self.client.get(self.url())
        self.assertEqual(res.status_code, 200)
        items = res.data['items']
        self.assertEqual(len(items), 4)
        self.assertEqual(items[0]['difficulty'], 'easy')
        self.assertEqual(items[0]['reason'], '새로 도전해 볼 쉬운 레시피')
        menus = [item['menuId'] for item in items]
        self.assertEqual(len(menus), len(set(menus)))  # 메뉴마다 하나씩
        self.assertEqual(set(items[0]), {
            'recipeId', 'menuId', 'menuName', 'title', 'servings', 'ovenTemp', 'bakeMinutes', 'ingredientCount',
            'stepCount', 'sourceType', 'sourceName', 'imageUrl', 'verified', 'difficulty', 'reason',
        })

    def test_failed_macaron_gets_macaronage_recipe_with_reason_first(self):
        self.fail_macaron()
        self.client.force_authenticate(self.me)
        first = self.client.get(self.url()).data['items'][0]
        self.assertEqual(first['recipeId'], self.recipes['마카롱 기본'].id)
        self.assertEqual(first['menuName'], '마카롱')
        self.assertIn('피에 없음을 줄이는 마카로나주 연습', first['reason'])

    def test_started_recipe_is_excluded(self):
        self.fail_macaron(base_recipe=self.recipes['마카롱 기본'])
        self.client.force_authenticate(self.me)
        ids = [item['recipeId'] for item in self.client.get(self.url(size=8)).data['items']]
        self.assertNotIn(self.recipes['마카롱 기본'].id, ids)
        self.assertIn(self.recipes['마카롱 어려운'].id, ids)

    def test_untagged_recipe_still_has_difficulty(self):
        Recipe.objects.update(difficulty='', techniques=[])
        self.client.force_authenticate(self.me)
        items = self.client.get(self.url(size=8)).data['items']
        self.assertTrue(items)
        self.assertTrue(all(item['difficulty'] in ('easy', 'normal', 'hard') for item in items))

    def test_size(self):
        self.client.force_authenticate(self.me)
        self.assertEqual(len(self.client.get(self.url(size=2)).data['items']), 2)
        for bad in (0, 9, 'x'):
            with self.subTest(bad):
                self.assertEqual(self.client.get(self.url(size=bad)).status_code, 400)

    def test_query_count_does_not_grow_with_recipes(self):
        self.fail_macaron()
        self.client.force_authenticate(self.me)
        # 추천 6 + 취향 설문 1(ai 추천이 읽음) + 카드에 담을 레시피 1
        with self.assertNumQueries(8) as ctx:
            self.client.get(self.url(size=8))
        for i in range(10):
            Recipe.objects.create(title=f'추가 {i}', menu=self.cookie, difficulty='easy', techniques=[],
                                  source_type=Recipe.SourceType.YOUTUBE, source_name='채널')
        # 실제 요청처럼 회원을 새로 읽는다 (앞 요청에서 읽은 취향 설문이 남아 있으면 쿼리가 하나 줄어 보임)
        self.client.force_authenticate(type(self.me).objects.get(pk=self.me.pk))
        with self.assertNumQueries(len(ctx.captured_queries)):
            self.client.get(self.url(size=8))
