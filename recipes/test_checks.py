"""기본 레시피 자동 검수 테스트 (OVENOTE-142)."""
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from bakings.models import Menu

from .checks import (
    DUPLICATE, FEW_INGREDIENTS, NO_OVEN_TEMP, NO_STEPS, ODD_TEMP, check_recipes, mark_verified, same_title_groups,
)
from .models import Recipe

GOOD_INGREDIENTS = [{'name': '박력분', 'amount': 100, 'unit': 'g'}, {'name': '버터', 'amount': 80, 'unit': 'g'},
                    {'name': '설탕', 'amount': 60, 'unit': 'g'}, {'name': '소금', 'amount': None, 'unit': '약간'}]


class CheckRecipesTests(TestCase):
    def setUp(self):
        self.menu = Menu.objects.create(name='휘낭시에', category='제과')

    def recipe(self, title='휘낭시에', source=Recipe.SourceType.YOUTUBE, **fields):
        data = {'menu': self.menu, 'ingredients': GOOD_INGREDIENTS, 'steps': ['섞는다', '굽는다'], 'oven_temp': 180,
                'source_name': '채널', **fields}
        return Recipe.objects.create(title=title, source_type=source, **data)

    def problems(self, recipe):
        return check_recipes(Recipe.objects.all())[recipe.id]

    def test_good_recipe_passes(self):
        self.assertEqual(self.problems(self.recipe()), [])

    def test_each_rule(self):
        few = self.recipe('a', ingredients=GOOD_INGREDIENTS[2:])  # 양 있는 재료 1개
        no_temp = self.recipe('b', oven_temp=None)
        hot = self.recipe('c', oven_temp=300)
        cold = self.recipe('d', oven_temp=90)
        no_steps = self.recipe('e', steps=['  '])
        result = check_recipes(Recipe.objects.all())
        self.assertEqual(result[few.id], [FEW_INGREDIENTS])
        self.assertEqual(result[no_temp.id], [NO_OVEN_TEMP])
        self.assertEqual(result[hot.id], [ODD_TEMP])
        self.assertEqual(result[cold.id], [ODD_TEMP])
        self.assertEqual(result[no_steps.id], [NO_STEPS])

    def test_true_duplicate_keeps_most_trusted_source(self):
        youtube = self.recipe('휘낭시에')
        seed = self.recipe('휘 낭시에', source=Recipe.SourceType.SEED)  # 띄어쓰기만 다른 같은 제목, 같은 재료
        result = check_recipes(Recipe.objects.all())
        self.assertEqual(result[seed.id], [])
        self.assertEqual(result[youtube.id], [DUPLICATE])

    def test_same_title_with_different_ingredients_is_not_a_problem(self):
        first = self.recipe('휘낭시에')
        other = self.recipe('휘낭시에', ingredients=GOOD_INGREDIENTS + [{'name': '꿀', 'amount': 10, 'unit': 'g'}])
        result = check_recipes(Recipe.objects.all())
        self.assertEqual((result[first.id], result[other.id]), ([], []))
        self.assertEqual([[r.id for r in g] for g in same_title_groups(Recipe.objects.all())], [[first.id, other.id]])

    def test_mark_verified_only_raises(self):
        self.recipe('좋음')
        self.recipe('팀 확인', steps=[], verified=True)  # 자동 검수엔 걸리지만 팀이 확인함
        self.recipe('나쁨', steps=[])
        recipes = list(Recipe.objects.all())
        self.assertEqual(mark_verified(recipes, check_recipes(recipes)), 1)
        flags = dict(Recipe.objects.values_list('title', 'verified'))
        self.assertEqual(flags, {'좋음': True, '팀 확인': True, '나쁨': False})

    def run_command(self, *args):
        out = StringIO()
        call_command('check_recipes', *args, stdout=out)
        return out.getvalue()

    def test_command_dry_run_reports_and_saves_nothing(self):
        self.recipe('좋음')
        self.recipe('과정 없는 휘낭시에', steps=[])
        out = self.run_command('--dry-run')
        self.assertIn('레시피 2개 중 통과 1개, 확인 필요 1개', out)
        self.assertIn('[과정 없음] 1개', out)
        self.assertIn('과정 없는 휘낭시에', out)
        self.assertFalse(Recipe.objects.filter(verified=True).exists())

    def test_command_saves_verified(self):
        self.recipe('좋음')
        self.assertIn('verified 새로 표시 1개', self.run_command())
        self.assertIn('verified 새로 표시 0개', self.run_command())


class LoadRecipesReviewTests(TestCase):
    def test_load_recipes_marks_passing_recipes_verified(self):
        call_command('load_menus', stdout=StringIO())
        call_command('load_recipes', stdout=StringIO())
        self.assertTrue(Recipe.objects.get(source_type=Recipe.SourceType.SEED, title='기본 마카롱').verified)
        self.assertEqual(Recipe.objects.filter(source_type=Recipe.SourceType.NCS, verified=True).count(), 13)
        unverified = Recipe.objects.filter(verified=False)
        self.assertTrue(unverified.exists())  # 과정 없는 YouTube 레시피 등은 남는다
        problems = check_recipes(Recipe.objects.all())
        self.assertTrue(all(problems[r.id] for r in unverified))
