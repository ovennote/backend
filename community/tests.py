from datetime import timedelta
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from bakings.models import BakingPage, Menu, Version

from .models import Bookmark
from .recipe_book import pick_highlight, version_changes

User = get_user_model()
BOOK_URL = reverse('community:recipe-book')


def g(name, amount, unit='g'):
    return {'name': name, 'amount': amount, 'unit': unit}


def v(no, rating=None, temp=180, bake=12, rest=None, rest_type='', ingredients=None, outcome='fail'):
    return SimpleNamespace(
        version_no=no, rating=rating, outcome=outcome, oven_temp=temp, bake_minutes=bake, rest_minutes=rest,
        rest_type=rest_type, ingredients=ingredients or [],
    )


def bookmark_url(page_id):
    return reverse('community:page-bookmark', args=[page_id])


class PickHighlightTests(SimpleTestCase):
    def test_no_versions(self):
        self.assertEqual(pick_highlight([]), (None, None))

    def test_latest_five_star_wins_over_newer_versions(self):
        versions = [v(1, 3), v(2, 5), v(3, 5), v(4, 2)]
        current, previous = pick_highlight(versions)
        self.assertEqual((current.version_no, previous.version_no), (3, 2))

    def test_falls_back_to_latest_version(self):
        versions = [v(1, 3), v(2)]
        current, previous = pick_highlight(versions)
        self.assertEqual((current.version_no, previous.version_no), (2, 1))

    def test_first_version_has_no_previous(self):
        current, previous = pick_highlight([v(1, 5), v(2, 4)])
        self.assertEqual(current.version_no, 1)
        self.assertIsNone(previous)


class VersionChangesTests(SimpleTestCase):
    def test_no_previous(self):
        self.assertEqual(version_changes(None, v(1)), [])

    def test_bake_conditions_then_ingredients(self):
        before = v(1, temp=180, bake=20, rest=30, rest_type='건조',
                   ingredients=[g('버터', 100), g('설탕', 80), g('달걀', 1, '개')])
        after = v(2, temp=200, bake=18, rest=60, rest_type='건조',
                  ingredients=[g('버터', 90), g('설탕', 80), g('달걀', 50, 'g'), g('소금', 1)])
        self.assertEqual(version_changes(before, after), [
            {'field': 'ovenTemp', 'label': '온도', 'before': 180, 'after': 200, 'unit': '°C'},
            {'field': 'bakeMinutes', 'label': '굽기', 'before': 20, 'after': 18, 'unit': '분'},
            {'field': 'restMinutes', 'label': '건조', 'before': 30, 'after': 60, 'unit': '분'},
            # 설탕은 그대로, 달걀은 단위가 바뀌어 비교 불가, 소금은 새로 추가돼 빠진다
            {'field': 'ingredient', 'label': '버터', 'before': 100, 'after': 90, 'unit': 'g'},
        ])

    def test_rest_added_uses_new_type_or_default_label(self):
        self.assertEqual(
            version_changes(v(1), v(2, rest=40, rest_type='발효'))[0],
            {'field': 'restMinutes', 'label': '발효', 'before': None, 'after': 40, 'unit': '분'},
        )
        self.assertEqual(version_changes(v(1, rest=10), v(2))[0]['label'], '휴지')

    def test_nothing_changed(self):
        self.assertEqual(version_changes(v(1, ingredients=[g('버터', 100)]), v(2, ingredients=[g('버터', 100)])), [])


class RecipeBookFixtureMixin:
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

    def version(self, page, no, rating=None, at=None, is_public=True, **fields):
        data = {'oven_temp': 180, 'bake_minutes': 12, 'symptom_text': '퍼짐', **fields}
        version = Version.objects.create(page=page, version_no=no, rating=rating, is_public=is_public, **data)
        if at:
            Version.objects.filter(pk=version.pk).update(created_at=at)
        return version


class RecipeBookViewTests(RecipeBookFixtureMixin, TestCase):
    def test_requires_login(self):
        self.assertEqual(APIClient().get(BOOK_URL).status_code, 401)

    def test_empty(self):
        res = self.client.get(BOOK_URL)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, {
            'completedCount': 0, 'bookmarkCount': 0, 'items': [], 'page': 1, 'size': 20, 'total': 0,
        })

    def test_invalid_tab(self):
        self.assertEqual(self.client.get(BOOK_URL, {'tab': 'drafts'}).status_code, 400)

    def test_completed_includes_overcome_or_done_pages_in_recent_bake_order(self):
        now = timezone.now()
        overcome = self.page(title='극복한 쿠키')
        self.version(overcome, 1, rating=3, at=now - timedelta(days=5))
        self.version(overcome, 2, rating=5, at=now - timedelta(days=4), is_public=False)
        done = self.page(menu=self.macaron, title='완료한 마카롱', status='done')
        self.version(done, 1, rating=4, at=now - timedelta(days=1))
        in_progress = self.page(title='진행 중')
        self.version(in_progress, 1, rating=4)
        self.version(self.page(user=self.other, title='남의 극복'), 1, rating=5)

        res = self.client.get(BOOK_URL)
        self.assertEqual(res.data['completedCount'], 2)
        self.assertEqual([i['pageId'] for i in res.data['items']], [done.pk, overcome.pk])
        cookie = res.data['items'][1]
        # 내 페이지라 비공개 5점 버전까지 센다
        self.assertEqual(cookie['versionCount'], 2)
        self.assertEqual(cookie['latestVersionNo'], 2)
        self.assertTrue(cookie['overcomeBadge'])
        self.assertEqual(cookie['highlight']['versionNo'], 2)
        self.assertIsNone(cookie['bookmarkedAt'])
        self.assertEqual(cookie['author']['nickname'], '도연')
        self.assertFalse(res.data['items'][0]['overcomeBadge'])

    def test_highlight_shows_changes_from_previous_version(self):
        page = self.page(menu=self.macaron, title='바닐라 마카롱')
        self.version(page, 1, rating=2, rest_minutes=30, rest_type='건조', ingredients=[g('아몬드 가루', 100)])
        best = self.version(page, 2, rating=5, rest_minutes=60, rest_type='건조', symptom_text='매끈한 꼬끄를 완성했어요.',
                            ingredients=[g('아몬드 가루', 95)])
        self.version(page, 3, rating=4, rest_minutes=50, rest_type='건조')

        highlight = self.client.get(BOOK_URL).data['items'][0]['highlight']
        self.assertEqual(highlight['versionId'], best.pk)
        self.assertEqual(highlight['rating'], 5)
        self.assertEqual(highlight['resultText'], '매끈한 꼬끄를 완성했어요.')
        self.assertIn('/static/menus/', highlight['thumbnailUrl'])  # 사진 없음 → 메뉴 기본 이미지
        self.assertEqual(highlight['changes'], [
            {'field': 'restMinutes', 'label': '건조', 'before': 30, 'after': 60, 'unit': '분'},
            {'field': 'ingredient', 'label': '아몬드 가루', 'before': 100, 'after': 95, 'unit': 'g'},
        ])

    def test_done_page_without_versions_has_no_highlight(self):
        self.page(status='done')
        item = self.client.get(BOOK_URL).data['items'][0]
        self.assertEqual(item['versionCount'], 0)
        self.assertIsNone(item['latestVersionNo'])
        self.assertIsNone(item['highlight'])

    def test_bookmarks_tab_shows_only_public_versions_of_visible_pages(self):
        now = timezone.now()
        theirs = self.page(user=self.other, menu=self.macaron, title='유정의 마카롱')
        self.version(theirs, 1, rating=3)
        self.version(theirs, 2, rating=5, is_public=False)  # 남에게 숨긴 5점 버전
        self.version(theirs, 3, rating=4)
        hidden = self.page(user=self.other, title='비공개가 된 페이지')
        self.version(hidden, 1, is_public=False)
        older = self.page(user=self.other, title='먼저 저장한 페이지')
        self.version(older, 1)
        Bookmark.objects.create(user=self.user, page=older)
        Bookmark.objects.filter(page=older).update(created_at=now - timedelta(days=2))
        Bookmark.objects.create(user=self.user, page=theirs)
        Bookmark.objects.create(user=self.user, page=hidden)
        Bookmark.objects.create(user=self.other, page=self.page(title='내 페이지'))  # 남이 저장한 내 페이지

        res = self.client.get(BOOK_URL, {'tab': 'bookmarks'})
        self.assertEqual(res.data['bookmarkCount'], 2)
        self.assertEqual(res.data['total'], 2)
        self.assertEqual([i['pageId'] for i in res.data['items']], [theirs.pk, older.pk])
        item = res.data['items'][0]
        self.assertEqual(item['versionCount'], 2)
        self.assertEqual(item['latestVersionNo'], 3)
        self.assertFalse(item['overcomeBadge'])
        self.assertEqual(item['highlight']['versionNo'], 3)
        # 바로 앞 '보이는' 버전(ver.1)과 비교
        self.assertEqual(item['highlight']['changes'], [])
        self.assertEqual(item['author']['nickname'], '유정')
        self.assertIsNotNone(item['bookmarkedAt'])

    def test_pagination(self):
        for i in range(3):
            self.version(self.page(title=f'쿠키 {i}'), 1, rating=5)
        res = self.client.get(BOOK_URL, {'size': 2, 'page': 2})
        self.assertEqual((res.data['total'], res.data['page'], res.data['size']), (3, 2, 2))
        self.assertEqual(len(res.data['items']), 1)

    def test_query_count_does_not_grow_with_items(self):
        for i in range(5):
            page = self.page(title=f'쿠키 {i}')
            self.version(page, 1, rating=3)
            self.version(page, 2, rating=5)
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get(BOOK_URL)
        self.assertEqual(len(res.data['items']), 5)
        # 페이지 개수 + 목록 + 버전 + 사진 + 완성·북마크 개수
        self.assertEqual(len(ctx), 6)


class PageBookmarkViewTests(RecipeBookFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.theirs = self.page(user=self.other, title='유정의 쿠키')
        self.version(self.theirs, 1)
        self.url = bookmark_url(self.theirs.pk)

    def test_requires_login(self):
        self.assertEqual(APIClient().post(self.url).status_code, 401)

    def test_bookmark_and_unbookmark_are_idempotent(self):
        third = User.objects.create_user(email='c@example.com', password='pw', nickname='세번째')
        Bookmark.objects.create(user=third, page=self.theirs)

        for _ in range(2):
            res = self.client.post(self.url)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.data, {'isBookmarked': True, 'bookmarkCount': 2})
        self.assertEqual(Bookmark.objects.filter(user=self.user).count(), 1)

        for _ in range(2):
            res = self.client.delete(self.url)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.data, {'isBookmarked': False, 'bookmarkCount': 1})

    def test_own_page_is_rejected(self):
        mine = self.page()
        res = self.client.post(bookmark_url(mine.pk))
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data['code'], 'OWN_PAGE_BOOKMARK')

    def test_hidden_or_missing_page_is_404(self):
        hidden = self.page(user=self.other, title='비공개')
        self.version(hidden, 1, is_public=False)
        for page_id in (hidden.pk, 99999):
            res = self.client.post(bookmark_url(page_id))
            self.assertEqual(res.status_code, 404)
            self.assertEqual(res.data['code'], 'PAGE_NOT_FOUND')

    def test_page_detail_reports_bookmark_state(self):
        detail = reverse('bakings:page-detail', args=[self.theirs.pk])
        res = self.client.get(detail)
        self.assertEqual((res.data['isBookmarked'], res.data['bookmarkCount']), (False, 0))

        self.client.post(self.url)
        res = self.client.get(detail)
        self.assertEqual((res.data['isBookmarked'], res.data['bookmarkCount']), (True, 1))

        anonymous = APIClient().get(detail)
        self.assertEqual((anonymous.data['isBookmarked'], anonymous.data['bookmarkCount']), (False, 1))

    def test_deleting_page_removes_bookmarks(self):
        self.client.post(self.url)
        self.theirs.delete()
        self.assertFalse(Bookmark.objects.exists())


ANALYSES_URL = reverse('community:recipe-book-analyses')


class RecipeBookAnalysesViewTests(RecipeBookFixtureMixin, TestCase):
    """레시피북 'AI 분석 이력' 탭 (OVENOTE-36)"""

    def analyze(self, version, at=None, **fields):
        from ai.models import AIAnalysis
        from ai.runner import content_hash

        data = {'cause': '건조 부족', 'improvements': ['건조 30분 → 45분'], 'content_hash': content_hash(version), **fields}
        analysis = AIAnalysis.objects.create(version=version, **data)
        if at:
            AIAnalysis.objects.filter(pk=analysis.pk).update(created_at=at)
        return analysis

    def test_requires_login(self):
        self.assertEqual(APIClient().get(ANALYSES_URL).status_code, 401)

    def test_empty(self):
        res = self.client.get(ANALYSES_URL)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, {'items': [], 'page': 1, 'size': 20, 'total': 0})

    def test_lists_only_my_analyses_in_recent_order(self):
        now = timezone.now()
        cookie = self.page(title='초코칩 쿠키 연구')
        v1 = self.version(cookie, 1)
        v2 = self.version(cookie, 2, is_public=False)
        macaron = self.page(menu=self.macaron, title='마카롱 연구')
        m1 = self.version(macaron, 1)
        old = self.analyze(v1, at=now - timedelta(days=3))
        private = self.analyze(v2, at=now - timedelta(days=1), is_guess=True)
        latest = self.analyze(m1, at=now)
        self.analyze(self.version(self.page(user=self.other), 1))

        res = self.client.get(ANALYSES_URL)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['total'], 3)
        self.assertEqual([i['analysisId'] for i in res.data['items']], [latest.id, private.id, old.id])
        item = res.data['items'][1]
        self.assertEqual(item['versionId'], v2.id)
        self.assertEqual(item['versionNo'], 2)
        self.assertEqual(item['pageId'], cookie.id)
        self.assertEqual(item['pageTitle'], '초코칩 쿠키 연구')
        self.assertEqual(item['menu'], {'menuId': self.cookie.id, 'name': '초코칩 쿠키'})
        self.assertIn('/static/menus/', item['thumbnailUrl'])  # 사진 없음 → 메뉴 기본 이미지
        self.assertEqual(item['cause'], '건조 부족')
        self.assertEqual(item['improvements'], ['건조 30분 → 45분'])
        self.assertTrue(item['isGuess'])
        self.assertFalse(item['analysisStale'])

    def test_stale_when_version_changed_after_analysis(self):
        version = self.version(self.page(), 1)
        self.analyze(version)
        Version.objects.filter(pk=version.pk).update(symptom_text='바닥이 탐')
        self.assertTrue(self.client.get(ANALYSES_URL).data['items'][0]['analysisStale'])

    def test_size_for_recent_notes(self):
        page = self.page()
        for no in range(1, 4):
            self.analyze(self.version(page, no))
        res = self.client.get(ANALYSES_URL, {'size': 2})
        self.assertEqual((len(res.data['items']), res.data['size'], res.data['total']), (2, 2, 3))

    def test_query_count_does_not_grow_with_items(self):
        page = self.page()
        self.analyze(self.version(page, 1))
        with CaptureQueriesContext(connection) as one:
            self.client.get(ANALYSES_URL)
        for no in range(2, 6):
            self.analyze(self.version(page, no))
        with CaptureQueriesContext(connection) as many:
            self.client.get(ANALYSES_URL)
        self.assertEqual(len(one), len(many))
