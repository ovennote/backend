"""GET /api/v1/users/me/versions/ — 나의 연구실 '최근 베이킹 기록' (OVENOTE-196)"""
import shutil
import tempfile
from datetime import timedelta

from django.core.files.base import ContentFile
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ai.models import AIAnalysis
from bakings.models import Version, VersionPhoto

from .tests import DashboardFixture, g

URL = reverse('dashboard:my-version-list')


class MyVersionListTests(DashboardFixture, TestCase):
    def setUp(self):
        super().setUp()
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)

    def ago(self, days):
        return timezone.now() - timedelta(days=days)

    def test_requires_login(self):
        self.assertEqual(APIClient().get(URL).status_code, 401)

    def test_empty(self):
        res = self.client.get(URL)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, {'items': [], 'page': 1, 'size': 20, 'total': 0})

    def test_my_versions_newest_first_including_private_only_mine(self):
        cookie = self.page(title='나의 초코칩 쿠키')
        scone = self.page(title='겉바속촉 스콘', menu=self.macaron)
        v1 = self.version(cookie, 1, at=self.ago(5))
        s1 = self.version(scone, 1, at=self.ago(3), is_public=False)
        v2 = self.version(cookie, 2, at=self.ago(1))
        self.version(self.page(user=self.other), 1)  # 남의 글은 더 최근이어도 안 나온다

        res = self.client.get(URL)
        self.assertEqual([i['versionId'] for i in res.data['items']], [v2.pk, s1.pk, v1.pk])
        self.assertEqual(res.data['total'], 3)
        first = res.data['items'][0]
        self.assertEqual((first['versionNo'], first['pageId'], first['pageTitle']), (2, cookie.pk, '나의 초코칩 쿠키'))
        self.assertEqual(first['menu'], {'menuId': self.cookie.pk, 'name': '초코칩 쿠키'})
        self.assertFalse(res.data['items'][1]['isPublic'])

    def test_changes_against_previous_version_of_same_page_including_private(self):
        page = self.page()
        self.version(page, 1, ingredients=[g('설탕', 80)], at=self.ago(3))
        self.version(page, 2, ingredients=[g('설탕', 75)], is_public=False, at=self.ago(2))
        latest = self.version(page, 3, ingredients=[g('설탕', 70)], at=self.ago(1))
        Version.objects.filter(pk=latest.pk).update(oven_temp=170)

        items = self.client.get(URL).data['items']
        self.assertEqual(items[0]['changes'], [
            {'field': 'ovenTemp', 'label': '온도', 'before': 180, 'after': 170, 'unit': '°C'},
            {'field': 'ingredient', 'label': '설탕', 'before': 75, 'after': 70, 'unit': 'g'},
        ])
        self.assertEqual(items[1]['changes'], [
            {'field': 'ingredient', 'label': '설탕', 'before': 80, 'after': 75, 'unit': 'g'},
        ])
        self.assertEqual(items[2]['changes'], [])  # ver.1은 비교할 앞 버전이 없다

    def test_previous_is_by_version_number_not_by_list_order(self):
        """다른 페이지 버전이 사이에 끼어도 같은 페이지 앞 번호와 비교한다"""
        page = self.page()
        self.version(page, 1, ingredients=[g('버터', 100)], at=self.ago(4))
        self.version(self.page(title='다른 페이지'), 1, ingredients=[g('버터', 10)], at=self.ago(3))
        self.version(page, 2, ingredients=[g('버터', 90)], at=self.ago(2))
        items = self.client.get(URL).data['items']
        self.assertEqual(items[0]['changes'][0]['before'], 100)

    def test_first_photo_or_menu_image_and_analysis_flag(self):
        with_photo = self.version(self.page(), 1, at=self.ago(2))
        for order in (1, 0):
            photo = VersionPhoto(version=with_photo, uploader=self.user, order=order)
            photo.image.save(f'p{order}.jpg', ContentFile(b'jpg'), save=True)
        AIAnalysis.objects.create(version=with_photo, cause='원인', content_hash='x')
        self.version(self.page(title='사진 없음'), 1, at=self.ago(1))

        no_photo, photo_item = self.client.get(URL).data['items']
        self.assertIn('/static/menus/', no_photo['thumbnailUrl'])
        self.assertFalse(no_photo['hasAnalysis'])
        first = with_photo.photos.get(order=0)
        self.assertEqual(photo_item['thumbnailUrl'], f'http://testserver{first.image.url}')
        self.assertTrue(photo_item['hasAnalysis'])

    def test_size_and_page(self):
        page = self.page()
        versions = [self.version(page, n, at=self.ago(10 - n)) for n in range(1, 6)]
        res = self.client.get(URL, {'size': 3})
        self.assertEqual(len(res.data['items']), 3)
        self.assertEqual((res.data['size'], res.data['total']), (3, 5))
        second = self.client.get(URL, {'size': 3, 'page': 2}).data['items']
        self.assertEqual([i['versionId'] for i in second], [versions[1].pk, versions[0].pk])
        self.assertEqual(self.client.get(URL, {'size': 3, 'page': 3}).status_code, 404)

    def test_query_count_does_not_grow_with_rows(self):
        def count(n):
            Version.objects.all().delete()
            for i in range(n):
                page = self.page(title=f'페이지 {i}')
                self.version(page, 1, at=self.ago(i + 2))
                self.version(page, 2, at=self.ago(i + 1))
            with CaptureQueriesContext(connection) as ctx:
                self.assertEqual(self.client.get(URL).status_code, 200)
            return len(ctx.captured_queries)

        self.assertEqual(count(2), count(6))
