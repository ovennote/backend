import shutil
import tempfile
from datetime import datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ai.models import AIAnalysis
from bakings.models import BakingPage, Menu, Version, VersionPhoto

from .aggregates import ingredient_changes, month_starts

User = get_user_model()
KST = ZoneInfo('Asia/Seoul')
URL = reverse('dashboard:dashboard')


def g(name, amount, unit='g'):
    return {'name': name, 'amount': amount, 'unit': unit}


class MonthStartsTests(SimpleTestCase):
    def test_middle_of_year(self):
        this, last = month_starts(datetime(2026, 12, 13, 15, 30, tzinfo=KST))
        self.assertEqual(this, datetime(2026, 12, 1, tzinfo=KST))
        self.assertEqual(last, datetime(2026, 11, 1, tzinfo=KST))

    def test_january_rolls_back_year(self):
        this, last = month_starts(datetime(2027, 1, 5, 9, tzinfo=KST))
        self.assertEqual(this, datetime(2027, 1, 1, tzinfo=KST))
        self.assertEqual(last, datetime(2026, 12, 1, tzinfo=KST))


class IngredientChangesTests(SimpleTestCase):
    def test_delta_against_previous_version(self):
        result = ingredient_changes([
            (1, [g('버터', 100), g('설탕', 80)]),
            (2, [g('버터', 90), g('설탕', 80)]),
            (3, [g('버터', 80), g('설탕', 70)]),
        ])
        self.assertEqual(result['versionNos'], [1, 2, 3])
        butter = result['rows'][0]
        self.assertEqual(butter['name'], '버터')
        self.assertEqual([v['amount'] for v in butter['values']], [100, 90, 80])
        self.assertEqual([v['delta'] for v in butter['values']], [None, -10, -10])
        self.assertEqual(result['rows'][1]['values'][1]['delta'], 0)

    def test_missing_ingredient_is_null_and_breaks_delta(self):
        result = ingredient_changes([
            (1, [g('버터', 100)]),
            (2, [g('버터', 90), g('초코칩', 50)]),
            (3, [g('초코칩', 60)]),
        ])
        rows = {r['name']: r['values'] for r in result['rows']}
        self.assertIsNone(rows['버터'][2])
        self.assertIsNone(rows['초코칩'][0])
        self.assertIsNone(rows['초코칩'][1]['delta'])  # 앞 버전에 없었다
        self.assertEqual(rows['초코칩'][2]['delta'], 10)

    def test_unit_mismatch_has_no_delta(self):
        result = ingredient_changes([(1, [g('우유', 200, 'ml')]), (2, [g('우유', 210, 'g')])])
        self.assertIsNone(result['rows'][0]['values'][1]['delta'])

    def test_name_matching_ignores_case_and_spaces_first_name_wins(self):
        result = ingredient_changes([
            (1, [g('Butter', 100), g('butter', 5)]),
            (2, [g('  BUTTER ', 95)]),
        ])
        self.assertEqual(len(result['rows']), 1)
        row = result['rows'][0]
        self.assertEqual(row['name'], 'Butter')
        self.assertEqual(row['values'][0]['amount'], 100)  # 같은 버전의 중복은 첫 번째만
        self.assertEqual(row['values'][1]['delta'], -5)

    def test_blank_names_and_non_numeric_amounts(self):
        result = ingredient_changes([
            (1, [g('', 10), g('소금', '약간', ''), g('설탕', 0.1)]),
            (2, [g('소금', 2, ''), g('설탕', 0.3)]),
        ])
        rows = {r['name']: r['values'] for r in result['rows']}
        self.assertEqual(set(rows), {'소금', '설탕'})
        self.assertIsNone(rows['소금'][0]['amount'])
        self.assertIsNone(rows['소금'][1]['delta'])
        self.assertEqual(rows['설탕'][1]['delta'], 0.2)  # 0.30000000000000004 아님

    def test_empty(self):
        self.assertEqual(ingredient_changes([]), {'versionNos': [], 'rows': []})
        self.assertEqual(ingredient_changes([(1, None)]), {'versionNos': [1], 'rows': []})


class DashboardFixture:
    """대시보드 테스트 공통 데이터·도우미"""

    def setUp(self):
        cache.clear()
        self.cookie = Menu.objects.create(name='초코칩 쿠키', category='제과')
        self.macaron = Menu.objects.create(name='마카롱', category='제과')
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='b@example.com', password='pw', nickname='유정')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def page(self, user=None, menu=None, title='쿠키 연구', **kwargs):
        return BakingPage.objects.create(user=user or self.user, menu=menu or self.cookie, title=title, **kwargs)

    def version(self, page, no, rating=None, ingredients=None, at=None, is_public=True):
        v = Version.objects.create(
            page=page, version_no=no, ingredients=ingredients or [], oven_temp=180, bake_minutes=12,
            symptom_text='퍼짐', rating=rating, is_public=is_public,
        )
        if at:
            Version.objects.filter(pk=v.pk).update(created_at=at)
        return v


class DashboardApiTests(DashboardFixture, TestCase):
    def test_requires_login(self):
        res = APIClient().get(URL)
        self.assertEqual(res.status_code, 401)

    def test_empty_state(self):
        res = self.client.get(URL)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['stats'], {
            'pageCount': 0, 'versionCount': 0, 'overcomeCount': 0, 'versionsThisMonth': 0, 'versionsLastMonth': 0,
        })
        self.assertEqual(res.data['pages'], [])
        self.assertIsNone(res.data['focus'])
        self.assertIsNone(res.data['recentVersion'])

    @mock.patch('dashboard.views.timezone.localtime')
    def test_stats_count_only_my_data_including_private(self, localtime):
        now = datetime(2026, 12, 13, 12, tzinfo=KST)
        localtime.return_value = now
        cookie = self.page()
        macaron = self.page(menu=self.macaron, title='마카롱 연구')
        self.version(cookie, 1, rating=3, at=datetime(2026, 11, 2, tzinfo=KST))
        self.version(cookie, 2, rating=5, at=datetime(2026, 12, 1, 0, 5, tzinfo=KST), is_public=False)
        self.version(macaron, 1, rating=4, at=datetime(2026, 10, 31, 23, tzinfo=KST))
        self.version(macaron, 2, at=datetime(2026, 11, 30, 23, 59, tzinfo=KST))
        theirs = self.page(user=self.other)
        self.version(theirs, 1, rating=5, at=datetime(2026, 12, 10, tzinfo=KST))

        stats = self.client.get(URL).data['stats']
        self.assertEqual(stats, {
            'pageCount': 2, 'versionCount': 4, 'overcomeCount': 1, 'versionsThisMonth': 1, 'versionsLastMonth': 2,
        })

    def test_pages_ordered_by_last_bake_with_flags(self):
        old = self.page(title='오래된 페이지')
        self.version(old, 1, rating=5, at=timezone.now() - timedelta(days=10))
        fresh = self.page(menu=self.macaron, title='최근 페이지', status='done')
        self.version(fresh, 1, rating=2, at=timezone.now() - timedelta(days=1))
        empty = self.page(title='빈 페이지')
        BakingPage.objects.filter(pk=empty.pk).update(created_at=timezone.now() - timedelta(days=5))

        pages = self.client.get(URL).data['pages']
        self.assertEqual([p['pageId'] for p in pages], [fresh.pk, empty.pk, old.pk])
        first = pages[0]
        self.assertEqual(first['menu'], {'menuId': self.macaron.pk, 'name': '마카롱'})
        self.assertEqual(first['status'], 'done')
        self.assertEqual(first['versionCount'], 1)
        self.assertFalse(first['overcome'])
        self.assertTrue(pages[2]['overcome'])
        self.assertEqual(pages[1]['versionCount'], 0)

    def test_default_focus_is_most_recent_page(self):
        older = self.page(title='예전')
        self.version(older, 1, at=timezone.now() - timedelta(days=3))
        recent = self.page(title='초코칩 쿠키', goal='쫀득한 식감')
        self.version(recent, 1, rating=2, ingredients=[g('버터', 100)], at=timezone.now() - timedelta(days=2))
        self.version(recent, 2, ingredients=[g('버터', 90)], is_public=False)

        focus = self.client.get(URL).data['focus']
        self.assertEqual(focus['pageId'], recent.pk)
        self.assertEqual(focus['goal'], '쫀득한 식감')
        self.assertEqual(focus['menu']['name'], '초코칩 쿠키')
        self.assertEqual([(r['versionNo'], r['rating']) for r in focus['ratings']], [(1, 2), (2, None)])
        self.assertEqual(focus['ingredientChanges']['versionNos'], [1, 2])
        self.assertEqual(focus['ingredientChanges']['rows'][0]['values'][1]['delta'], -10)

    def test_focus_by_page_id(self):
        target = self.page(title='고른 페이지')
        self.version(target, 1, at=timezone.now() - timedelta(days=9))
        self.version(self.page(title='최근'), 1)

        res = self.client.get(URL, {'pageId': target.pk})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['focus']['pageId'], target.pk)

    def test_focus_on_someone_elses_page_is_hidden(self):
        theirs = self.page(user=self.other)
        res = self.client.get(URL, {'pageId': theirs.pk})
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data['code'], 'PAGE_NOT_FOUND')
        self.assertEqual(self.client.get(URL, {'pageId': 999999}).status_code, 404)

    def test_invalid_page_id(self):
        for bad in ('abc', '0', '-1'):
            self.assertEqual(self.client.get(URL, {'pageId': bad}).status_code, 400, bad)

    def test_query_count_does_not_grow_with_pages(self):
        for i in range(5):
            p = self.page(title=f'p{i}')
            self.version(p, 1, rating=5)
        # 페이지(집계 포함) · 이번 달 · 지난달 · focus 버전 · 최근 버전 · 그 앞 버전 · 최근 버전 사진
        # · 저장한 대화 3개 · 저장한 대화 수 (OVENOTE-161)
        with self.assertNumQueries(9):
            self.client.get(URL)


class RecentVersionTests(DashboardFixture, TestCase):
    """메인 홈 '최근 남긴 기록' (OVENOTE-154)"""

    def setUp(self):
        super().setUp()
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)

    def test_latest_version_with_changes_against_private_previous(self):
        page = self.page(title='조금 덜 달게', menu=self.cookie)
        self.version(page, 1, ingredients=[g('설탕', 80)], at=timezone.now() - timedelta(days=3))
        self.version(page, 2, ingredients=[g('설탕', 75)], is_public=False, at=timezone.now() - timedelta(days=2))
        latest = self.version(page, 3, ingredients=[g('설탕', 70)])
        Version.objects.filter(pk=latest.pk).update(symptom_text='단맛이 더 편안해졌어요')
        older_page = self.page(title='예전 페이지')
        self.version(older_page, 1, at=timezone.now() - timedelta(days=1))

        recent = self.client.get(URL).data['recentVersion']
        self.assertEqual(recent['versionId'], latest.pk)
        self.assertEqual((recent['versionNo'], recent['pageId'], recent['pageTitle']), (3, page.pk, '조금 덜 달게'))
        self.assertEqual(recent['menu'], {'menuId': self.cookie.pk, 'name': '초코칩 쿠키'})
        self.assertEqual(recent['resultText'], '단맛이 더 편안해졌어요')
        # 비공개 ver.2(75g)와 비교한다
        self.assertEqual(recent['changes'], [
            {'field': 'ingredient', 'label': '설탕', 'before': 75, 'after': 70, 'unit': 'g'},
        ])
        self.assertIsNone(recent['thumbnailUrl'])
        self.assertTrue(recent['isPublic'])
        self.assertFalse(recent['hasAnalysis'])

    def test_private_latest_is_shown_and_first_version_has_no_changes(self):
        mine = self.version(self.page(), 1, is_public=False)
        self.version(self.page(user=self.other), 1)  # 남의 글은 더 최근이어도 안 나온다
        recent = self.client.get(URL).data['recentVersion']
        self.assertEqual(recent['versionId'], mine.pk)
        self.assertFalse(recent['isPublic'])
        self.assertEqual(recent['changes'], [])

    def test_first_photo_and_analysis_flag(self):
        version = self.version(self.page(), 1)
        for order in (1, 0):
            photo = VersionPhoto(version=version, uploader=self.user, order=order)
            photo.image.save(f'p{order}.jpg', ContentFile(b'jpg'), save=True)
        first = version.photos.get(order=0)
        AIAnalysis.objects.create(version=version, cause='원인', content_hash='x')

        recent = self.client.get(URL).data['recentVersion']
        self.assertEqual(recent['thumbnailUrl'], f'http://testserver{first.image.url}')
        self.assertTrue(recent['hasAnalysis'])
