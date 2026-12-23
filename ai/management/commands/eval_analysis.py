"""python manage.py eval_analysis [--ids 1,5] [--limit 100] [--experience first] [--dry]

정답을 미리 정해 둔 기록(ai/eval/cases.json)으로 실제 GMS 분석을 돌리고 채점한다. 크레딧을 쓴다(1개에 약 7).
메모리 안의 임시 DB에서 돌아서 내 DB에는 아무것도 저장되지 않는다. 결과는 ai/eval/results/에 남는다(깃에는 안 올린다).
--experience를 주면 취향 설문에 그렇게 답한 회원으로 돌린다(설명 방식만 달라지고 원인 정답률은 그대로인지 확인용).
자동 채점은 낱말로 보는 것이라, 마지막 판단은 사람이 원인 문장을 읽고 한다.
"""
import json
import re
from datetime import datetime
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connection
from django.db.models import Sum
from django.test import override_settings

from accounts.models import BakingProfile, User
from ai.models import LlmUsage
from ai.services.analysis import analyze_version, canonical_variable
from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionSymptom

EVAL_DIR = Path(__file__).resolve().parents[2] / 'eval'
NEXT_COST = 10  # 다음 1개가 쓸 수 있는 크레딧을 넉넉히 잡은 값


def grade(case: dict, result: dict) -> dict:
    """채점표. 되묻기가 정답인 케이스(expected_keywords가 빈 목록)는 cause만 본다."""
    if not case['expected_keywords']:
        return {'cause': result['type'] == 'question'}
    cause = result.get('cause') or ''
    items = result.get('improvement_items') or []
    allowed = set(case['expected_variable'])
    text = ' '.join([cause] + [i['change'] for i in items])
    return {
        'cause': any(k in cause for k in case['expected_keywords']),
        'cause_variable': canonical_variable(result.get('cause_variable', '')) in allowed,
        'has_improvement': bool(items),
        'improvement_variable': bool(items) and all(
            not i['variable'] or canonical_variable(i['variable']) in allowed for i in items),
        'polite': bool(re.search(r'(요|니다)[.!]?$', cause.strip())),
        'clean_text': not re.search(r'[\ue000-\uf8ff\ufffd]', text),
    }


def build(case: dict, user) -> Version:
    menu = Menu.objects.get(name=case['menu'])
    page = BakingPage.objects.create(user=user, menu=menu, title=f"시험 {case['id']}")
    base = {k: case[k] for k in ('ingredients', 'steps', 'oven_temp', 'bake_minutes', 'rest_minutes', 'rest_type',
                                 'temperature', 'humidity', 'rating', 'symptom_text', 'additional_info') if k in case}
    if 'previous' in case:
        Version.objects.create(page=page, version_no=1, **{**base, 'additional_info': '', **case['previous']})
    version = Version.objects.create(page=page, version_no=2 if 'previous' in case else 1, **base)
    for name in case['symptoms']:
        VersionSymptom.objects.create(version=version, tag=SymptomTag.objects.get(menu=menu, name=name))
    return version


class Command(BaseCommand):
    help = '정답을 정해 둔 기록으로 실제 GMS 분석을 돌려 채점한다 (크레딧 사용, 내 DB에는 저장 안 함).'

    def add_arguments(self, parser):
        parser.add_argument('--ids', default='', help='돌릴 번호. 예: 1,5,12 (비우면 전부)')
        parser.add_argument('--limit', type=float, default=100, help='이만큼 크레딧을 쓰기 전에 멈춘다')
        parser.add_argument('--experience', default='', choices=['', *BakingProfile.Experience.values],
                            help='시험 회원의 베이킹 경험. 비우면 설문에 답하지 않은 회원')
        parser.add_argument('--dry', action='store_true', help='기록만 만들어 보고 GMS는 부르지 않는다')

    def handle(self, *args, ids='', limit=100, experience='', dry=False, **options):
        cases = json.loads((EVAL_DIR / 'cases.json').read_text(encoding='utf-8'))
        if ids:
            wanted = {int(i) for i in ids.split(',')}
            cases = [c for c in cases if c['id'] in wanted]
        old_name = connection.settings_dict['NAME']
        connection.creation.create_test_db(verbosity=0, autoclobber=True)
        try:
            with override_settings(SIMILAR_INDEX_ENABLED=False):  # 저장할 때 임베딩(GMS)을 부르지 않게
                for name in ('load_menus', 'load_recipes'):
                    call_command(name, stdout=self.stderr)
                self._run(cases, limit, dry, experience)
        finally:
            connection.creation.destroy_test_db(old_name, verbosity=0)

    def _run(self, cases, limit, dry, experience=''):
        user = User.objects.create_user(email='eval@test.invalid', password=None, nickname='분석시험')
        if experience:
            BakingProfile.objects.create(user=user, experience=experience)
        rows, spent = [], 0
        for case in cases:
            version = build(case, user)
            if dry:
                continue
            if spent + NEXT_COST > limit:
                self.stdout.write(f"크레딧 한도 때문에 {case['id']}번 앞에서 멈춤")
                break
            try:
                result = analyze_version(version)
            except Exception as e:  # 1개가 실패해도 나머지는 계속 시험한다
                result = {'type': 'error', 'cause': repr(e)}
            total = float(LlmUsage.objects.aggregate(s=Sum('credits'))['s'] or 0)
            marks = grade(case, result)
            rows.append({'case': case, 'result': result, 'marks': marks, 'credits': round(total - spent, 3)})
            spent = total
            self.stdout.write(
                f"{case['id']:>3} {'O' if marks['cause'] else 'X'} {case['menu']} {case['symptoms']} 정답: {case['answer']}\n"
                f"      원인: {result.get('cause') or result.get('question')} [{result.get('cause_variable', '')}]\n"
                f"      제안: {result.get('improvements')} / 뺀 것: {result.get('dropped_improvements')}\n"
                f"      틀린 항목: {[k for k, ok in marks.items() if not ok]}")
        if dry:
            self.stdout.write(f'기록 {len(cases)}개를 문제없이 만들었어요 (GMS 안 부름).')
            return
        out = EVAL_DIR / 'results' / f"{datetime.now():%Y%m%d-%H%M%S}{f'-{experience}' if experience else ''}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(rows, ensure_ascii=False, indent=1, default=str), encoding='utf-8')
        right = sum(r['marks']['cause'] for r in rows)
        self.stdout.write(f'원인 정답 {right}/{len(rows)}, 크레딧 {spent:.1f}, 결과: {out}')
