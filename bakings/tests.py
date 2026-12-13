import json
import tempfile
from io import StringIO
from pathlib import Path

from django.core.management import CommandError, call_command
from django.db import IntegrityError
from django.test import TestCase

from .models import Menu, SymptomTag


def load(**kwargs):
    call_command('load_menus', stdout=StringIO(), **kwargs)


class LoadMenusCommandTests(TestCase):
    def test_loads_team_seed(self):
        load()
        self.assertEqual(Menu.objects.count(), 22)
        self.assertEqual(SymptomTag.objects.count(), 86)

        macaron = Menu.objects.get(pk=1)
        self.assertEqual(macaron.name, '마카롱')
        self.assertEqual(macaron.category, Menu.Category.PASTRY)
        self.assertIn('꼬끄', macaron.aliases)
        self.assertEqual(macaron.image_url, '')  # 시드의 null → 빈 문자열

        pied = SymptomTag.objects.get(pk=1)
        self.assertEqual(pied.menu, macaron)
        self.assertEqual(pied.name, '피에 없음')
        self.assertTrue(pied.causes and pied.fixes)

    def test_idempotent(self):
        load()
        load()
        self.assertEqual(Menu.objects.count(), 22)
        self.assertEqual(SymptomTag.objects.count(), 86)

    def test_updates_changed_seed(self):
        load()
        seed = [{
            'menuId': 1, 'name': '마카롱', 'category': '제과', 'aliases': [], 'imageUrl': None,
            'symptoms': [{'symptomId': 1, 'name': '피에 없음', 'description': '수정된 설명',
                          'causes': ['a'], 'fixes': ['b']}],
        }]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'menus.json'
            path.write_text(json.dumps(seed, ensure_ascii=False), encoding='utf-8')
            load(path=path)
        self.assertEqual(SymptomTag.objects.get(pk=1).description, '수정된 설명')

    def test_new_rows_after_seed_do_not_collide(self):
        load()
        menu = Menu.objects.create(name='새 메뉴', category=Menu.Category.BREAD)
        self.assertGreater(menu.pk, 22)

    def test_missing_file(self):
        with self.assertRaises(CommandError):
            load(path=Path('/nonexistent/menus.json'))


class SymptomTagModelTests(TestCase):
    def test_name_unique_per_menu(self):
        menu = Menu.objects.create(name='쿠키', category=Menu.Category.PASTRY)
        SymptomTag.objects.create(menu=menu, name='퍼짐', description='d')
        with self.assertRaises(IntegrityError):
            SymptomTag.objects.create(menu=menu, name='퍼짐', description='d')

    def test_same_name_allowed_on_other_menu(self):
        a = Menu.objects.create(name='쿠키', category=Menu.Category.PASTRY)
        b = Menu.objects.create(name='스콘', category=Menu.Category.PASTRY)
        SymptomTag.objects.create(menu=a, name='탐', description='d')
        SymptomTag.objects.create(menu=b, name='탐', description='d')
        self.assertEqual(SymptomTag.objects.filter(name='탐').count(), 2)

    def test_menu_delete_cascades(self):
        menu = Menu.objects.create(name='쿠키', category=Menu.Category.PASTRY)
        SymptomTag.objects.create(menu=menu, name='퍼짐', description='d')
        menu.delete()
        self.assertFalse(SymptomTag.objects.exists())


# ---- 메뉴 목록 · 베이킹 페이지 API (OVENOTE-16) ----

from django.contrib.auth import get_user_model  # noqa: E402
from django.db.models import ProtectedError  # noqa: E402
from django.urls import reverse  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from .models import BakingPage  # noqa: E402

User = get_user_model()


class MenuListApiTests(TestCase):
    def setUp(self):
        Menu.objects.create(name='마카롱', category='제과', image_url='https://example.com/m.png')
        Menu.objects.create(name='식빵', category='제빵')

    def test_public_list(self):
        client = APIClient()
        # 만료·위조 토큰이 남아 있어도 공개 API는 막히지 않는다
        client.credentials(HTTP_AUTHORIZATION='Bearer broken')
        res = client.get(reverse('bakings:menu-list'))
        self.assertEqual(res.status_code, 200)
        self.assertEqual([m['name'] for m in res.data], ['마카롱', '식빵'])
        self.assertEqual(set(res.data[0]), {'menuId', 'name', 'category', 'imageUrl'})
        self.assertEqual(res.data[1]['imageUrl'], '')


class PageApiTests(TestCase):
    def setUp(self):
        self.menu = Menu.objects.create(name='마카롱', category='제과')
        self.other_menu = Menu.objects.create(name='식빵', category='제빵')
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='b@example.com', password='pw', nickname='유정')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def detail_url(self, page):
        return reverse('bakings:page-detail', args=[page.pk if hasattr(page, 'pk') else page])

    def make_page(self, user=None, **kwargs):
        return BakingPage.objects.create(user=user or self.user, menu=self.menu, title=kwargs.pop('title', '도전기'), **kwargs)

    # -- 생성
    def test_create(self):
        res = self.client.post(reverse('bakings:page-create'), {
            'menuId': self.menu.pk, 'title': '  나의 마카롱 도전기 ', 'goal': '피에 살리기',
        }, format='json')
        self.assertEqual(res.status_code, 201)
        page = BakingPage.objects.get()
        self.assertEqual(page.user, self.user)
        self.assertEqual(page.title, '나의 마카롱 도전기')
        self.assertEqual(page.status, 'ing')
        self.assertEqual(res.data['pageId'], page.pk)
        self.assertEqual(res.data['menu'], {'menuId': self.menu.pk, 'name': '마카롱'})
        self.assertEqual(res.data['author']['nickname'], '도연')
        self.assertEqual(res.data['coverImageUrl'], '')
        self.assertEqual(res.data['versions'], [])
        self.assertIsNone(res.data['forkedFrom'])
        self.assertIsNone(res.data['comparison'])
        self.assertFalse(res.data['overcomeBadge'])

    def test_create_validation(self):
        url = reverse('bakings:page-create')
        cases = [
            ({'title': '제목'}, 'menuId'),
            ({'menuId': 999, 'title': '제목'}, 'menuId'),
            ({'menuId': self.menu.pk, 'title': '   '}, 'title'),
            ({'menuId': self.menu.pk, 'title': 'x' * 101}, 'title'),
            ({'menuId': self.menu.pk, 'title': '제목', 'coverImageUrl': 'not-a-url'}, 'coverImageUrl'),
            ({'menuId': self.menu.pk, 'title': '제목', 'status': 'paused'}, 'status'),
        ]
        for body, field in cases:
            with self.subTest(body=body):
                res = self.client.post(url, body, format='json')
                self.assertEqual(res.status_code, 400)
                self.assertIn(field, res.data)
        self.assertFalse(BakingPage.objects.exists())

    def test_create_requires_login(self):
        res = APIClient().post(reverse('bakings:page-create'), {'menuId': self.menu.pk, 'title': 't'}, format='json')
        self.assertEqual(res.status_code, 401)

    # -- 조회
    def test_owner_can_view(self):
        page = self.make_page(cover_image_url='https://example.com/c.png')
        res = self.client.get(self.detail_url(page))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['coverImageUrl'], 'https://example.com/c.png')

    def test_others_get_404(self):
        # 공개 버전이 없는 남의 페이지는 존재 자체를 숨긴다
        page = self.make_page(user=self.other)
        self.assertEqual(self.client.get(self.detail_url(page)).status_code, 404)
        res = APIClient().get(self.detail_url(page))
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data['code'], 'PAGE_NOT_FOUND')
        self.assertEqual(self.client.get(self.detail_url(9999)).status_code, 404)

    # -- 수정
    def test_patch(self):
        page = self.make_page()
        res = self.client.patch(self.detail_url(page), {
            'title': '수정된 제목', 'status': 'done', 'coverImageUrl': 'https://example.com/n.png',
        }, format='json')
        self.assertEqual(res.status_code, 200)
        page.refresh_from_db()
        self.assertEqual((page.title, page.status, page.cover_image_url),
                         ('수정된 제목', 'done', 'https://example.com/n.png'))
        self.assertEqual(res.data['status'], 'done')

    def test_patch_cannot_change_menu(self):
        page = self.make_page()
        res = self.client.patch(self.detail_url(page), {'menuId': self.other_menu.pk}, format='json')
        self.assertEqual(res.status_code, 200)
        page.refresh_from_db()
        self.assertEqual(page.menu, self.menu)

    def test_patch_blank_title_rejected(self):
        page = self.make_page()
        res = self.client.patch(self.detail_url(page), {'title': ' '}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_patch_others_page(self):
        page = self.make_page(user=self.other)
        res = self.client.patch(self.detail_url(page), {'title': '해킹'}, format='json')
        self.assertEqual(res.status_code, 404)
        page.refresh_from_db()
        self.assertEqual(page.title, '도전기')

    def test_patch_requires_login(self):
        page = self.make_page()
        self.assertEqual(APIClient().patch(self.detail_url(page), {'title': 'x'}, format='json').status_code, 401)

    # -- 삭제
    def test_delete(self):
        page = self.make_page()
        self.assertEqual(self.client.delete(self.detail_url(page)).status_code, 204)
        self.assertFalse(BakingPage.objects.exists())

    def test_delete_others_page(self):
        page = self.make_page(user=self.other)
        self.assertEqual(self.client.delete(self.detail_url(page)).status_code, 404)
        self.assertTrue(BakingPage.objects.filter(pk=page.pk).exists())

    def test_menu_with_pages_cannot_be_deleted(self):
        self.make_page()
        with self.assertRaises(ProtectedError):
            self.menu.delete()

    def test_user_delete_removes_pages(self):
        self.make_page()
        self.user.delete()
        self.assertFalse(BakingPage.objects.exists())

    # -- 내 페이지 목록
    def test_my_pages_paginated_newest_first(self):
        for i in range(3):
            self.make_page(title=f'페이지{i}')
        self.make_page(user=self.other, title='남의 페이지')

        res = self.client.get(reverse('bakings:my-page-list'), {'page': 1, 'size': 2})
        self.assertEqual(res.status_code, 200)
        self.assertEqual((res.data['page'], res.data['size'], res.data['total']), (1, 2, 3))
        self.assertEqual([p['title'] for p in res.data['items']], ['페이지2', '페이지1'])
        self.assertEqual(set(res.data['items'][0]), {
            'pageId', 'title', 'menu', 'coverImageUrl', 'goal', 'status',
            'versionCount', 'overcomeBadge', 'createdAt', 'updatedAt',
        })

        res = self.client.get(reverse('bakings:my-page-list'), {'page': 2, 'size': 2})
        self.assertEqual([p['title'] for p in res.data['items']], ['페이지0'])

    def test_my_pages_default_size_and_cap(self):
        res = self.client.get(reverse('bakings:my-page-list'))
        self.assertEqual(res.data, {'items': [], 'page': 1, 'size': 20, 'total': 0})
        res = self.client.get(reverse('bakings:my-page-list'), {'size': 1000})
        self.assertEqual(res.data['size'], 50)

    def test_my_pages_status_filter(self):
        self.make_page(title='진행')
        self.make_page(title='끝', status='done')
        url = reverse('bakings:my-page-list')
        self.assertEqual([p['title'] for p in self.client.get(url, {'status': 'done'}).data['items']], ['끝'])
        self.assertEqual([p['title'] for p in self.client.get(url, {'status': 'ing'}).data['items']], ['진행'])
        self.assertEqual(self.client.get(url).data['total'], 2)
        self.assertEqual(self.client.get(url, {'status': 'paused'}).status_code, 400)

    def test_my_pages_requires_login(self):
        self.assertEqual(APIClient().get(reverse('bakings:my-page-list')).status_code, 401)
