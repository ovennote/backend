"""레시피 난이도·핵심 기술 붙이기 테스트 (OVENOTE-113). AI는 쓰지 않는다."""
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from bakings.models import Menu, SymptomTag

from .models import Recipe
from .tagging import symptom_techniques, tag_recipe


class TagRecipeRuleTests(TestCase):
    def setUp(self):
        self.macaron = Menu.objects.create(name='마카롱', category='제과')
        self.bread = Menu.objects.create(name='식빵', category='제빵')
        self.cookie = Menu.objects.create(name='초코칩쿠키', category='제과')

    def recipe(self, menu=None, steps=(), title='레시피', ingredients=()):
        return Recipe.objects.create(menu=menu, title=title, steps=list(steps), ingredients=list(ingredients),
                                     source_type=Recipe.SourceType.SEED, source_name='OVENOTE 제공')

    def test_menu_sets_base_difficulty_and_techniques(self):
        steps = ['흰자에 설탕을 나눠 넣어 머랭을 만든다', '가루를 넣고 마카로나주한다', '굽는다']
        self.assertEqual(tag_recipe(self.recipe(self.macaron, steps)), ('hard', ['meringue', 'macaronage']))
        # 식빵: 글에 낱말이 없어도 메뉴에 필요한 치대기·발효가 붙는다
        self.assertEqual(tag_recipe(self.recipe(self.bread, ['재료를 섞는다'] * 6)), ('normal', ['kneading', 'fermentation']))

    def test_words_in_steps_add_techniques(self):
        steps = ['버터와 설탕을 크림화한다', '반죽을 30분 냉장 휴지한다', '굽는다']
        self.assertEqual(tag_recipe(self.recipe(self.cookie, steps)), ('easy', ['creaming', 'resting']))

    def test_long_recipe_is_one_level_harder(self):
        self.assertEqual(tag_recipe(self.recipe(self.cookie, ['섞는다'] * 20))[0], 'normal')
        self.assertEqual(tag_recipe(self.recipe(self.macaron, ['섞는다'] * 20))[0], 'hard')  # 어려움보다 어려워지지 않음

    def test_short_recipe_without_techniques_is_easier(self):
        # 메뉴가 없는 레시피(TheMealDB 등)는 '보통'에서 출발
        self.assertEqual(tag_recipe(self.recipe(None, ['섞는다', '굽는다'])), ('easy', []))
        self.assertEqual(tag_recipe(self.recipe(None, ['섞는다'] * 8))[0], 'normal')

    def test_negative_or_ambiguous_words_do_not_match(self):
        steps = ['글루텐이 생기지 않게 가볍게 섞는다', '반죽을 반으로 접기']
        self.assertEqual(tag_recipe(self.recipe(None, steps))[1], [])  # 치대기·버터 접기 아님

    def test_symptom_techniques_from_causes(self):
        tag = SymptomTag.objects.create(menu=self.macaron, name='피에 없음', description='프릴이 안 생김',
                                        causes=['마카로나주 과다로 반죽이 묽음'], fixes=['건조를 충분히'])
        self.assertEqual(symptom_techniques(tag), ['macaronage'])
        plain = SymptomTag.objects.create(menu=self.macaron, name='기울어짐', description='-', causes=['팬이 기울어짐'])
        self.assertEqual(symptom_techniques(plain), [])


class TagRecipesCommandTests(TestCase):
    def setUp(self):
        menu = Menu.objects.create(name='마카롱', category='제과')
        self.recipe = Recipe.objects.create(menu=menu, title='마카롱', steps=['머랭을 만든다'],
                                            source_type=Recipe.SourceType.SEED, source_name='OVENOTE 제공')

    def run_command(self, *args):
        out = StringIO()
        call_command('tag_recipes', *args, stdout=out)
        return out.getvalue()

    def test_dry_run_prints_counts_and_saves_nothing(self):
        out = self.run_command('--dry-run')
        self.assertIn('레시피 1개', out)
        self.assertIn('어려움 1', out)
        self.assertIn('머랭 1', out)
        self.recipe.refresh_from_db()
        self.assertEqual((self.recipe.difficulty, self.recipe.techniques), ('', []))

    def test_saves_and_second_run_changes_nothing(self):
        self.assertIn('1개 바뀜', self.run_command())
        self.recipe.refresh_from_db()
        self.assertEqual((self.recipe.difficulty, self.recipe.techniques), ('hard', ['meringue', 'macaronage']))
        self.assertIn('0개 바뀜', self.run_command())

    def test_migration_is_up_to_date(self):
        call_command('makemigrations', 'recipes', '--check', '--dry-run', stdout=StringIO())  # 빠진 DB 변경이 있으면 실패


class LoadRecipesTagsTests(TestCase):
    def test_load_recipes_also_tags(self):
        call_command('load_menus', stdout=StringIO())
        call_command('load_recipes', stdout=StringIO())
        seeded = Recipe.objects.get(source_type=Recipe.SourceType.SEED, menu__name='마카롱')
        self.assertEqual(seeded.difficulty, 'hard')
        self.assertIn('meringue', seeded.techniques)
        self.assertFalse(Recipe.objects.filter(difficulty='').exists())
