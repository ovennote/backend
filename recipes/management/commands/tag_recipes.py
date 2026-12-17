"""레시피에 난이도·핵심 기술을 붙인다 (OVENOTE-113). AI 없이 recipes/tagging.py 규칙으로만.

    python manage.py tag_recipes --dry-run   # 저장하지 않고 몇 개가 어떻게 나뉘는지만 보기
    python manage.py tag_recipes             # 저장
load_recipes도 끝에 같은 일을 하므로, 규칙(tagging.py)을 고쳤을 때 다시 맞추는 용도다.
"""
from collections import Counter

from django.core.management.base import BaseCommand

from recipes.models import Recipe
from recipes.tagging import TECHNIQUES, tag_recipe, tag_recipes


class Command(BaseCommand):
    help = '레시피에 난이도·핵심 기술을 붙인다 (규칙만, AI 안 씀). --dry-run이면 저장하지 않고 분포만 보여 준다.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='저장하지 않고 분포만 보기')

    def handle(self, *args, dry_run, **options):
        recipes = list(Recipe.objects.select_related('menu'))
        levels, skills = Counter(), Counter()
        for recipe in recipes:
            difficulty, techniques = tag_recipe(recipe)
            levels[difficulty] += 1
            skills.update(techniques)

        labels = dict(Recipe.Difficulty.choices)
        self.stdout.write(f'레시피 {len(recipes)}개')
        self.stdout.write('난이도: ' + ', '.join(f'{labels[k]} {levels[k]}' for k in labels))
        self.stdout.write('핵심 기술: ' + ', '.join(f'{TECHNIQUES[k][0]} {skills[k]}' for k in TECHNIQUES))

        if dry_run:
            self.stdout.write('(--dry-run: 저장하지 않음)')
            return
        changed = tag_recipes(recipes)
        self.stdout.write(self.style.SUCCESS(f'저장 완료: {changed}개 바뀜'))
