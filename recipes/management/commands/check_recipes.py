"""기본 레시피 자동 검수 (OVENOTE-142). 규칙은 recipes/checks.py.

    python manage.py check_recipes --dry-run   # 저장하지 않고 걸린 레시피만 보기
    python manage.py check_recipes             # 통과한 레시피를 verified=True 로 저장
load_recipes 도 끝에 같은 일을 한다.
"""
from collections import Counter

from django.core.management.base import BaseCommand

from recipes.checks import REASONS, check_recipes, mark_verified, same_title_groups
from recipes.models import Recipe


class Command(BaseCommand):
    help = '기본 레시피를 규칙으로 검수한다. 통과하면 verified=True. --dry-run이면 보고만 한다.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='저장하지 않고 보고만')

    def handle(self, *args, dry_run, **options):
        recipes = list(Recipe.objects.select_related('menu'))
        problems = check_recipes(recipes)
        flagged = [r for r in recipes if problems[r.id]]
        labels = dict(Recipe.SourceType.choices)

        self.stdout.write(f'레시피 {len(recipes)}개 중 통과 {len(recipes) - len(flagged)}개, 확인 필요 {len(flagged)}개')
        by_source = Counter((r.source_type, bool(problems[r.id])) for r in recipes)
        for key, label in labels.items():
            ok, bad = by_source[(key, False)], by_source[(key, True)]
            if ok or bad:
                self.stdout.write(f'  {label}: 통과 {ok}, 확인 필요 {bad}')

        for code, reason in REASONS.items():
            hits = [r for r in flagged if code in problems[r.id]]
            if not hits:
                continue
            self.stdout.write(f'\n[{reason}] {len(hits)}개')
            for r in hits:
                menu = r.menu.name if r.menu else '기타'
                kept = ' (팀 확인됨: verified 유지)' if r.verified else ''
                self.stdout.write(f'  - #{r.id} {r.title} ({menu} · {labels[r.source_type]}){kept}')

        twins = same_title_groups(recipes)
        if twins:
            self.stdout.write(f'\n[참고: 제목은 같지만 재료가 다른 레시피] {len(twins)}묶음 (실패 아님, 화면에서 출처로 구분 필요)')
            for group in twins:
                names = ', '.join(f'#{r.id} {r.source_name}' for r in group)
                self.stdout.write(f'  - {group[0].title}: {names}')

        if dry_run:
            self.stdout.write('\n(--dry-run: 저장하지 않음)')
            return
        changed = mark_verified(recipes, problems)
        self.stdout.write(self.style.SUCCESS(f'\n저장 완료: verified 새로 표시 {changed}개'))
