"""시연 데이터 명령(load_demo) 테스트 — GMS를 부르지 않고, 여러 번 실행해도 같은 결과인지"""
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from accounts.models import User
from ai.models import AIAnalysis
from ai.runner import content_hash
from bakings.models import BakingPage, Version


class LoadDemoTests(TestCase):
    def setUp(self):
        call_command('load_menus', stdout=StringIO())

    def _run(self, *args):
        call_command('load_demo', *args, stdout=StringIO())

    def test_macaron_series_and_rerun(self):
        self._run()
        self._run()  # 두 번 실행해도 중복 없이 다시 만든다
        self.assertEqual(User.objects.filter(email__endswith='@demo.ovenote').count(), 4)
        page = BakingPage.objects.get(user__email='main@demo.ovenote', menu__name='마카롱')
        versions = list(page.versions.order_by('version_no'))
        self.assertEqual([v.rating for v in versions], [1, 3, 5])
        self.assertEqual({t.name for t in versions[0].symptoms.all()}, {'피에 없음', '윗면 갈라짐'})
        # 저장된 분석이 지금 글과 같은 해시라서 '글이 바뀌었어요(stale)'로 보이지 않는다
        for analysis in AIAnalysis.objects.filter(version__page=page):
            self.assertEqual(analysis.content_hash, content_hash(analysis.version))
        self.assertTrue(page.comparison.version_ids)

    def test_delete(self):
        self._run()
        self._run('--delete')
        self.assertFalse(User.objects.filter(email__endswith='@demo.ovenote').exists())
        self.assertFalse(Version.objects.exists())

    def test_if_missing_keeps_existing_data(self):
        self._run()
        page = BakingPage.objects.get(user__email='main@demo.ovenote', menu__name='마카롱')
        self._run('--if-missing')  # 이미 있으면 지우고 다시 만들지 않는다
        self.assertTrue(BakingPage.objects.filter(pk=page.pk).exists())

    def test_if_missing_loads_when_empty(self):
        self._run('--if-missing')
        self.assertEqual(User.objects.filter(email__endswith='@demo.ovenote').count(), 4)
