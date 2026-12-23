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
        # 팀 시드 22개 + 분류표의 새 메뉴 19개 (OVENOTE-172). 증상 태그 166 + 보강 82 + 메뉴별 '기타' 41 (OVENOTE-177)
        self.assertEqual(Menu.objects.count(), 41)
        self.assertEqual(SymptomTag.objects.count(), 289)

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
        self.assertEqual(Menu.objects.count(), 41)
        self.assertEqual(SymptomTag.objects.count(), 289)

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
        self.assertGreater(menu.pk, 41)

    def test_taxonomy_places_every_menu(self):
        """분류표 (OVENOTE-172): 대분류 › 중분류 › 메뉴 순서와 새 메뉴"""
        load()
        self.assertFalse(Menu.objects.filter(group='').exists())
        self.assertEqual(
            {c: Menu.objects.filter(category=c).count() for c in Menu.Category.values},
            {'제과': 24, '제빵': 16, '기타': 1},
        )
        macaron = Menu.objects.get(name='마카롱')
        self.assertEqual((macaron.category, macaron.group), ('제과', '쿠키·구움과자'))
        butter = Menu.objects.get(name='버터쿠키')
        self.assertEqual((butter.pk, butter.group, butter.symptoms.count()), (23, '쿠키·구움과자', 7))  # 4 + 보강 2 + 기타 (OVENOTE-177)
        # 새 메뉴도 증상 태그가 있어야 글을 저장할 수 있다
        self.assertFalse(Menu.objects.filter(symptoms__isnull=True).exists())
        self.assertEqual(Menu.objects.get(name='도넛').aliases, ['도너츠', '도나쓰'])
        # 목록 순서 = 분류표 순서
        names = list(Menu.objects.values_list('name', flat=True))
        self.assertEqual(names[:3], ['초코칩쿠키', '버터쿠키', '마카롱'])
        self.assertEqual(names[-1], '기타')
        self.assertLess(names.index('브라우니'), names.index('제누와즈'))
        self.assertLess(names.index('슈'), names.index('커스터드푸딩'))

    def test_taxonomy_with_partial_seed_skips_missing_menus(self):
        seed = [{'menuId': 1, 'name': '마카롱', 'category': '제과', 'aliases': [], 'imageUrl': None, 'symptoms': []}]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'menus.json'
            path.write_text(json.dumps(seed, ensure_ascii=False), encoding='utf-8')
            load(path=path)
        self.assertEqual(Menu.objects.count(), 1 + 19)
        self.assertEqual(Menu.objects.get(pk=1).group, '쿠키·구움과자')

    def test_taxonomy_conflict_warns_instead_of_failing(self):
        """서버가 뜰 때 돌기 때문에, 새 메뉴 번호를 다른 메뉴가 쓰고 있으면 멈추지 않고 건너뛴다"""
        Menu.objects.create(pk=23, name='관리자가 만든 메뉴', category=Menu.Category.PASTRY)
        err = StringIO()
        call_command('load_menus', stdout=StringIO(), stderr=err)
        self.assertIn('23번은 이미 다른 메뉴', err.getvalue())
        self.assertFalse(Menu.objects.filter(name='버터쿠키').exists())
        self.assertEqual(Menu.objects.get(pk=23).name, '관리자가 만든 메뉴')

    def test_missing_taxonomy_file(self):
        with self.assertRaises(CommandError):
            load(taxonomy=Path('/nonexistent/menu_taxonomy.json'))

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
        self.assertEqual(set(res.data[0]), {'menuId', 'name', 'category', 'group', 'imageUrl'})
        self.assertIn('/static/menus/', res.data[1]['imageUrl'])  # 지정 이미지 없음 → 메뉴 기본 이미지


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
        self.assertIn('/static/menus/', res.data['coverImageUrl'])  # 커버 없음 → 메뉴 기본 이미지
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
            'pageId', 'title', 'menu', 'coverImageUrl', 'hasCover', 'goal', 'status',
            'versionCount', 'overcomeBadge', 'firstTryBadge', 'createdAt', 'updatedAt',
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


# ---- 버전 게시글 (OVENOTE-17) ----

import io  # noqa: E402
import shutil  # noqa: E402
from unittest import mock  # noqa: E402

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.test import override_settings  # noqa: E402
from PIL import Image  # noqa: E402

from .models import Version, VersionPhoto  # noqa: E402


def make_image(fmt='PNG', name='cookie.png', size=(10, 10)):
    buf = io.BytesIO()
    Image.new('RGB', size, (255, 220, 118)).save(buf, format=fmt)
    return SimpleUploadedFile(name, buf.getvalue(), content_type=f'image/{fmt.lower()}')


class VersionTestBase(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()

        self.menu = Menu.objects.create(name='마카롱', category='제과')
        self.pied = SymptomTag.objects.create(menu=self.menu, name='피에 없음', description='d')
        self.hollow = SymptomTag.objects.create(menu=self.menu, name='속 빔', description='d')
        self.bread = Menu.objects.create(name='식빵', category='제빵')
        self.bread_tag = SymptomTag.objects.create(menu=self.bread, name='덜 부풂', description='d')

        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='b@example.com', password='pw', nickname='유정')
        self.page = BakingPage.objects.create(user=self.user, menu=self.menu, title='나의 마카롱 연구')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def payload(self, **overrides):
        data = {
            'ingredients': [{'name': '아몬드가루', 'amount': 100, 'unit': 'g'}, {'name': '흰자', 'amount': 70, 'unit': 'g'}],
            'steps': ['머랭을 단단하게 올린다', '마카로나주 40회'],
            'bake': {'ovenTemp': 150, 'bakeMinutes': 14, 'restMinutes': 30, 'restType': '건조'},
            'environment': {'temperature': 21.5, 'humidity': 65, 'source': 'KMA'},
            'goal': '매끈한 윗면',
            'symptomIds': [self.pied.pk, self.hollow.pk],
            'symptomText': '피에가 안 생기고 속이 비었음',
            'rating': 2,
            'isPublic': True,
        }
        data.update(overrides)
        return data

    def create(self, page=None, client=None, **overrides):
        page = page or self.page
        return (client or self.client).post(
            reverse('bakings:version-create', args=[page.pk]), self.payload(**overrides), format='json',
        )

    def make_version(self, page=None, **overrides):
        res = self.create(page=page, **overrides)
        assert res.status_code == 201, res.data
        return Version.objects.get(pk=res.data['versionId'])

    def detail_url(self, version):
        return reverse('bakings:version-detail', args=[version.pk if hasattr(version, 'pk') else version])

    def upload(self, *files, key='images[]', client=None):
        return (client or self.client).post(reverse('bakings:image-upload'), {key: list(files)}, format='multipart')


class SymptomListApiTests(VersionTestBase):
    def test_list(self):
        res = APIClient().get(reverse('bakings:menu-symptoms', args=[self.menu.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertEqual([s['name'] for s in res.data], ['피에 없음', '속 빔'])
        self.assertEqual(set(res.data[0]), {'symptomId', 'name', 'description'})

    def test_unknown_menu(self):
        res = APIClient().get(reverse('bakings:menu-symptoms', args=[9999]))
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data['code'], 'MENU_NOT_FOUND')


class VersionCreateTests(VersionTestBase):
    def test_create(self):
        res = self.create()
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data['versionNo'], 1)
        self.assertEqual(res.data['pageId'], self.page.pk)
        self.assertEqual(res.data['bake'], {'ovenTemp': 150, 'bakeMinutes': 14, 'restMinutes': 30, 'restType': '건조'})
        self.assertEqual(res.data['environment'], {'temperature': 21.5, 'humidity': 65.0, 'source': 'KMA'})
        self.assertEqual(res.data['symptomIds'], [self.pied.pk, self.hollow.pk])
        self.assertEqual([s['name'] for s in res.data['symptoms']], ['피에 없음', '속 빔'])
        self.assertEqual(res.data['ingredients'][0], {'name': '아몬드가루', 'amount': 100.0, 'unit': 'g'})
        self.assertEqual(res.data['author'], {'userId': self.user.pk, 'nickname': '도연'})
        self.assertTrue(res.data['isMine'])
        self.assertIsNone(res.data['analysis'])
        self.assertFalse(res.data['analysisStale'])

    def test_version_no_increments_per_page(self):
        self.assertEqual(self.create().data['versionNo'], 1)
        self.assertEqual(self.create().data['versionNo'], 2)
        other_page = BakingPage.objects.create(user=self.user, menu=self.menu, title='두 번째')
        self.assertEqual(self.create(page=other_page).data['versionNo'], 1)

    def test_version_no_after_delete_uses_max(self):
        self.make_version()
        v2 = self.make_version()
        self.make_version()
        self.client.delete(self.detail_url(v2))
        # 지운 번호를 다시 쓰지 않고 마지막 번호 다음으로
        self.assertEqual(self.create().data['versionNo'], 4)

    def test_minimal_payload(self):
        res = self.client.post(reverse('bakings:version-create', args=[self.page.pk]), {
            'bake': {'ovenTemp': 150, 'bakeMinutes': 14},
            'symptomIds': [self.pied.pk],
            'symptomText': '  피에 없음  ',
        }, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['symptomText'], '피에 없음')
        self.assertIsNone(res.data['environment'])
        self.assertIsNone(res.data['rating'])
        self.assertTrue(res.data['isPublic'])
        self.assertEqual(res.data['bake']['restType'], None)

    def test_blank_steps_dropped(self):
        res = self.create(steps=['머랭', '  ', ''])
        self.assertEqual(res.data['steps'], ['머랭'])

    def test_symptoms_required(self):
        self.assertEqual(self.create(symptomIds=[]).status_code, 400)
        self.assertEqual(self.create(symptomText='   ').status_code, 400)

    def test_symptom_of_other_menu_rejected(self):
        res = self.create(symptomIds=[self.pied.pk, self.bread_tag.pk])
        self.assertEqual(res.status_code, 400)
        self.assertIn('symptomIds', res.data)

    def test_duplicate_symptoms_collapsed(self):
        res = self.create(symptomIds=[self.pied.pk, self.pied.pk])
        self.assertEqual(res.data['symptomIds'], [self.pied.pk])

    def test_range_validation(self):
        self.assertEqual(self.create(rating=6).status_code, 400)
        self.assertEqual(self.create(rating=0).status_code, 400)
        self.assertEqual(self.create(bake={'ovenTemp': 0, 'bakeMinutes': 14}).status_code, 400)
        self.assertEqual(self.create(bake={'ovenTemp': 150}).status_code, 400)
        self.assertEqual(self.create(bake={'ovenTemp': 150, 'bakeMinutes': 14, 'restType': '냉동'}).status_code, 400)
        self.assertEqual(self.create(environment={'humidity': 120}).status_code, 400)
        self.assertEqual(self.create(ingredients=[{'name': ' ', 'amount': 1}]).status_code, 400)
        self.assertEqual(self.create(ingredients=[{'name': 'x'}] * 51).status_code, 400)
        self.assertFalse(Version.objects.exists())

    def test_user_edited_environment(self):
        res = self.create(environment={'temperature': 24, 'humidity': 50, 'source': 'USER'})
        self.assertEqual(res.data['environment']['source'], 'USER')

    def test_others_page(self):
        # 공개 버전이 없는 남의 페이지는 보이지 않으니 404
        page = BakingPage.objects.create(user=self.other, menu=self.menu, title='남의 페이지')
        self.assertEqual(self.create(page=page).status_code, 404)
        # 공개 버전이 있어 보이는 남의 페이지는 403
        other_client = APIClient()
        other_client.force_authenticate(self.other)
        self.assertEqual(self.create(page=page, client=other_client).status_code, 201)
        res = self.create(page=page)
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.data['code'], 'NOT_VERSION_OWNER')

    def test_requires_login(self):
        self.assertEqual(self.create(client=APIClient()).status_code, 401)

    def test_page_detail_lists_versions(self):
        self.make_version(rating=2)
        self.make_version(rating=5, isPublic=False)
        res = self.client.get(reverse('bakings:page-detail', args=[self.page.pk]))
        self.assertEqual([v['versionNo'] for v in res.data['versions']], [1, 2])
        self.assertEqual(set(res.data['versions'][0]),
                         {'versionId', 'versionNo', 'isPublic', 'thumbnailUrl', 'outcome', 'rating', 'goal', 'createdAt'})
        self.assertTrue(res.data['overcomeBadge'])

    def test_my_page_list_counts(self):
        self.make_version(rating=5, isPublic=False)
        self.make_version()
        empty = BakingPage.objects.create(user=self.user, menu=self.menu, title='빈 페이지')
        res = self.client.get(reverse('bakings:my-page-list'))
        items = {item['pageId']: item for item in res.data['items']}
        self.assertEqual((items[self.page.pk]['versionCount'], items[self.page.pk]['overcomeBadge']), (2, True))
        self.assertEqual((items[empty.pk]['versionCount'], items[empty.pk]['overcomeBadge']), (0, False))


class VersionVisibilityRuleTests(VersionTestBase):
    """남에게는 공개 버전만, 공개 버전이 없으면 페이지도 숨긴다(API 명세 0장·미정 규칙 4)"""

    def setUp(self):
        super().setUp()
        self.public = self.make_version(rating=2)
        self.private = self.make_version(rating=5, isPublic=False)
        self.viewer = APIClient()
        self.viewer.force_authenticate(self.other)

    def test_private_version_hidden_from_others(self):
        for client in (self.viewer, APIClient()):
            res = client.get(self.detail_url(self.private))
            self.assertEqual(res.status_code, 404)
            self.assertEqual(res.data['code'], 'VERSION_NOT_FOUND')
            res = client.get(self.detail_url(self.public))
            self.assertEqual(res.status_code, 200)
            self.assertFalse(res.data['isMine'])
        self.assertEqual(self.client.get(self.detail_url(self.private)).status_code, 200)

    def test_page_shows_only_public_versions_to_others(self):
        res = self.viewer.get(reverse('bakings:page-detail', args=[self.page.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertEqual([v['versionNo'] for v in res.data['versions']], [1])
        # 비공개 5점 버전으로는 남에게 극복 배지가 붙지 않는다
        self.assertFalse(res.data['overcomeBadge'])
        self.assertEqual(APIClient().get(reverse('bakings:page-detail', args=[self.page.pk])).status_code, 200)

    def test_page_ingredient_changes_follow_visible_versions(self):
        # OVENOTE-168: 노트 상세 배합 변화표. 남에게는 공개 버전 열만
        self.make_version(ingredients=[{'name': '아몬드가루', 'amount': 90, 'unit': 'g'}])
        url = reverse('bakings:page-detail', args=[self.page.pk])
        mine = self.client.get(url).data['ingredientChanges']
        self.assertEqual(mine['versionNos'], [1, 2, 3])
        almond = next(row for row in mine['rows'] if row['name'] == '아몬드가루')
        self.assertEqual(almond['values'][2], {'amount': 90, 'unit': 'g', 'delta': 0 - 10})
        theirs = self.viewer.get(url).data['ingredientChanges']
        self.assertEqual(theirs['versionNos'], [1, 3])
        almond = next(row for row in theirs['rows'] if row['name'] == '아몬드가루')
        self.assertEqual(almond['values'][1]['delta'], -10)

    def test_page_hidden_when_no_public_version(self):
        self.client.patch(reverse('bakings:version-visibility', args=[self.public.pk]), {'isPublic': False},
                          format='json')
        self.assertEqual(self.viewer.get(reverse('bakings:page-detail', args=[self.page.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('bakings:page-detail', args=[self.page.pk])).status_code, 200)

    def test_others_cannot_edit(self):
        url = self.detail_url(self.public)
        res = self.viewer.put(url, self.payload(), format='json')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.viewer.delete(url).status_code, 403)
        res = self.viewer.patch(reverse('bakings:version-visibility', args=[self.public.pk]), {'isPublic': False},
                                format='json')
        self.assertEqual(res.status_code, 403)
        # 남의 비공개 버전은 있는지도 모르게 404
        self.assertEqual(self.viewer.delete(self.detail_url(self.private)).status_code, 404)
        self.assertEqual(Version.objects.count(), 2)

    def test_page_patch_by_others_still_blocked(self):
        # 공개 버전이 있어 보이는 페이지라도 수정·삭제는 본인만
        res = self.viewer.patch(reverse('bakings:page-detail', args=[self.page.pk]), {'title': 'x'}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.viewer.delete(reverse('bakings:page-detail', args=[self.page.pk])).status_code, 403)


class VersionUpdateDeleteTests(VersionTestBase):
    def test_put_replaces(self):
        version = self.make_version()
        res = self.client.put(self.detail_url(version), self.payload(
            symptomIds=[self.hollow.pk], symptomText='속만 빔', rating=4, environment=None, steps=[],
        ), format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['versionNo'], 1)
        self.assertEqual(res.data['symptomIds'], [self.hollow.pk])
        self.assertEqual(res.data['rating'], 4)
        self.assertIsNone(res.data['environment'])
        self.assertEqual(res.data['steps'], [])

    def test_put_validation(self):
        version = self.make_version()
        res = self.client.put(self.detail_url(version), self.payload(symptomIds=[self.bread_tag.pk]), format='json')
        self.assertEqual(res.status_code, 400)
        version.refresh_from_db()
        self.assertEqual(list(version.symptoms.values_list('pk', flat=True)), [self.pied.pk, self.hollow.pk])

    def test_visibility(self):
        version = self.make_version()
        before = version.updated_at
        url = reverse('bakings:version-visibility', args=[version.pk])
        res = self.client.patch(url, {'isPublic': False}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, {'isPublic': False})
        version.refresh_from_db()
        self.assertFalse(version.is_public)
        # 공개 전환은 내용 수정이 아니라 수정일이 바뀌지 않는다
        self.assertEqual(version.updated_at, before)
        self.assertEqual(self.client.patch(url, {}, format='json').status_code, 400)

    def test_delete(self):
        version = self.make_version()
        self.assertEqual(self.client.delete(self.detail_url(version)).status_code, 204)
        self.assertFalse(Version.objects.exists())
        self.assertEqual(self.client.delete(self.detail_url(version)).status_code, 404)

    def test_requires_login(self):
        version = self.make_version()
        anon = APIClient()
        self.assertEqual(anon.put(self.detail_url(version), self.payload(), format='json').status_code, 401)
        self.assertEqual(anon.delete(self.detail_url(version)).status_code, 401)

    def test_page_delete_removes_versions(self):
        self.make_version()
        self.client.delete(reverse('bakings:page-detail', args=[self.page.pk]))
        self.assertFalse(Version.objects.exists())

    def test_used_symptom_cannot_be_deleted(self):
        self.make_version()
        with self.assertRaises(ProtectedError):
            self.pied.delete()


class VersionPhotoTests(VersionTestBase):
    def stored_files(self):
        root = Path(self.media)
        return sorted(p.name for p in root.rglob('*') if p.is_file())

    def test_upload(self):
        res = self.upload(make_image(name='내 사진.png'), make_image('JPEG', 'b.jpg'))
        self.assertEqual(res.status_code, 201)
        self.assertEqual(len(res.data), 2)
        self.assertEqual(set(res.data[0]), {'imageId', 'url'})
        self.assertTrue(res.data[0]['url'].startswith('http://testserver/media/versions/'))
        photo = VersionPhoto.objects.get(pk=res.data[0]['imageId'])
        self.assertIsNone(photo.version)
        self.assertEqual(photo.uploader, self.user)
        # 원래 파일명은 버린다
        self.assertNotIn('내 사진', photo.image.name)
        self.assertTrue(photo.image.name.endswith('.png'))

    def test_upload_plain_key(self):
        self.assertEqual(self.upload(make_image(), key='images').status_code, 201)

    def test_upload_validation(self):
        self.assertEqual(self.upload().status_code, 400)
        self.assertEqual(self.upload(*[make_image() for _ in range(6)]).status_code, 400)
        self.assertEqual(self.upload(make_image('GIF', 'a.png')).status_code, 400)
        fake = SimpleUploadedFile('a.png', b'not an image', content_type='image/png')
        self.assertEqual(self.upload(fake).status_code, 400)
        self.assertFalse(VersionPhoto.objects.exists())

    def test_upload_size_limit(self):
        with mock.patch('bakings.serializers.VERSION_IMAGE_MAX_BYTES', 10):
            self.assertEqual(self.upload(make_image()).status_code, 400)

    def test_upload_requires_login(self):
        self.assertEqual(self.upload(make_image(), client=APIClient()).status_code, 401)

    def test_attach_in_order_and_thumbnail(self):
        ids = [item['imageId'] for item in self.upload(make_image(), make_image(), make_image()).data]
        res = self.create(imageIds=[ids[2], ids[0]])
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data['imageIds'], [ids[2], ids[0]])
        self.assertEqual([i['imageId'] for i in res.data['images']], [ids[2], ids[0]])
        page = self.client.get(reverse('bakings:page-detail', args=[self.page.pk])).data
        self.assertEqual(page['versions'][0]['thumbnailUrl'], res.data['images'][0]['url'])

    def test_cannot_attach_others_or_used_photo(self):
        other_client = APIClient()
        other_client.force_authenticate(self.other)
        others = self.upload(make_image(), client=other_client).data[0]['imageId']
        self.assertEqual(self.create(imageIds=[others]).status_code, 400)

        mine = self.upload(make_image()).data[0]['imageId']
        self.assertEqual(self.create(imageIds=[mine]).status_code, 201)
        # 이미 다른 버전에 붙은 사진은 다시 못 붙인다
        res = self.create(imageIds=[mine])
        self.assertEqual(res.status_code, 400)
        self.assertIn('imageIds', res.data)
        self.assertEqual(self.create(imageIds=[9999]).status_code, 400)

    def test_max_five_images(self):
        ids = [item['imageId'] for item in self.upload(*[make_image() for _ in range(5)]).data]
        extra = self.upload(make_image()).data[0]['imageId']
        self.assertEqual(self.create(imageIds=ids + [extra]).status_code, 400)
        self.assertEqual(self.create(imageIds=ids).status_code, 201)

    def test_put_keeps_reorders_and_removes_photos(self):
        ids = [item['imageId'] for item in self.upload(make_image(), make_image()).data]
        version = self.make_version(imageIds=ids)
        new = self.upload(make_image()).data[0]['imageId']
        self.assertEqual(len(self.stored_files()), 3)

        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.put(self.detail_url(version), self.payload(imageIds=[new, ids[1]]), format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['imageIds'], [new, ids[1]])
        # 글에서 뺀 사진은 행과 파일 모두 지운다
        self.assertFalse(VersionPhoto.objects.filter(pk=ids[0]).exists())
        self.assertEqual(len(self.stored_files()), 2)

    def test_delete_version_removes_files(self):
        ids = [item['imageId'] for item in self.upload(make_image(), make_image()).data]
        version = self.make_version(imageIds=ids)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.delete(self.detail_url(version))
        self.assertFalse(VersionPhoto.objects.exists())
        self.assertEqual(self.stored_files(), [])

    def test_delete_page_removes_files(self):
        ids = [item['imageId'] for item in self.upload(make_image()).data]
        self.make_version(imageIds=ids)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.delete(reverse('bakings:page-detail', args=[self.page.pk]))
        self.assertEqual(self.stored_files(), [])


# ---------------------------------------------------------------------------
# 날씨 자동 입력 (OVENOTE-18) — 기상청 호출은 모두 모킹
# ---------------------------------------------------------------------------
from datetime import datetime as _dt  # noqa: E402

import requests  # noqa: E402
from django.core.cache import cache  # noqa: E402

from data.scripts.weather.kma import KST  # noqa: E402

from . import weather  # noqa: E402

KMA_GET = 'data.scripts.weather.kma.requests.get'


def kma_ok(t1h='21.5', reh='65'):
    res = mock.Mock()
    res.raise_for_status.return_value = None
    res.json.return_value = {'response': {
        'header': {'resultCode': '00', 'resultMsg': 'NORMAL_SERVICE'},
        'body': {'items': {'item': [
            {'category': 'T1H', 'obsrValue': t1h},
            {'category': 'REH', 'obsrValue': reh},
            {'category': 'RN1', 'obsrValue': '0'},
        ]}},
    }}
    return res


def kma_error(code='03', msg='NO_DATA'):
    res = mock.Mock()
    res.raise_for_status.return_value = None
    res.json.return_value = {'response': {'header': {'resultCode': code, 'resultMsg': msg}}}
    return res


class PageCoverPhotoTests(VersionTestBase):
    """대문 사진: 직접 정한 커버 → 가장 최근 버전의 첫 사진 → 메뉴 기본 이미지"""

    def make_photo_version(self, **overrides):
        """사진 2장짜리 버전을 만들고 (버전, 첫 사진 주소)를 돌려준다."""
        # 업로드 API는 횟수 제한이 있어 사진을 바로 만든다
        a, b = [VersionPhoto.objects.create(uploader=self.user, image=make_image()) for _ in range(2)]
        # 먼저 올린 것과 순서를 뒤집어, id가 아니라 글에서의 순서로 고르는지 본다
        version = self.make_version(imageIds=[b.pk, a.pk], **overrides)
        return version, f'http://testserver{b.image.url}'

    def cover(self, client=None):
        """상세와 목록의 대문이 같은지 확인하고 그 주소를 돌려준다."""
        client = client or self.client
        detail = client.get(reverse('bakings:page-detail', args=[self.page.pk])).data['coverImageUrl']
        items = client.get(reverse('bakings:user-page-list', args=[self.user.pk])).data['items']
        self.assertEqual(items[0]['coverImageUrl'], detail)
        return detail

    def other_client(self):
        client = APIClient()
        client.force_authenticate(self.other)
        return client

    def test_latest_version_first_photo(self):
        self.make_photo_version()
        _, latest = self.make_photo_version()
        self.assertEqual(self.cover(), latest)
        mine = self.client.get(reverse('bakings:my-page-list')).data['items']
        self.assertEqual(mine[0]['coverImageUrl'], latest)

    def test_skips_versions_without_photo(self):
        _, url = self.make_photo_version()
        self.make_version()
        self.assertEqual(self.cover(), url)

    def test_menu_image_when_no_photo(self):
        self.make_version()
        self.assertIn('/static/menus/', self.cover())

    def test_chosen_cover_wins(self):
        self.make_photo_version()
        BakingPage.objects.filter(pk=self.page.pk).update(cover_image_url='https://example.com/c.png')
        self.assertEqual(self.cover(), 'https://example.com/c.png')

    def test_private_photo_hidden_from_others(self):
        _, public_url = self.make_photo_version()
        _, private_url = self.make_photo_version(isPublic=False)
        self.assertEqual(self.cover(), private_url)
        self.assertEqual(self.cover(self.other_client()), public_url)
        self.assertEqual(self.cover(APIClient()), public_url)

    def test_others_see_menu_image_when_only_private_photo(self):
        self.make_version()
        self.make_photo_version(isPublic=False)
        self.assertIn('/static/menus/', self.cover(self.other_client()))


@override_settings(DATA_GO_KR_KEY='test-key')
class WeatherServiceTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_grid_matches_kma_examples(self):
        self.assertEqual(weather.to_grid(37.5665, 126.9780), (60, 127))   # 서울 중구
        self.assertEqual(weather.to_grid(33.4996, 126.5312), (53, 38))    # 제주시
        self.assertIsNone(weather.to_grid(35.6762, 139.6503))             # 도쿄 → 격자 밖

    def test_base_time_waits_ten_minutes_after_the_hour(self):
        with mock.patch(KMA_GET, return_value=kma_ok()) as get:
            weather.current_weather(37.5665, 126.9780, now=_dt(2026, 12, 13, 10, 5, tzinfo=KST))
            self.assertEqual(get.call_args.kwargs['params']['base_time'], '0900')
            data = weather.current_weather(37.5665, 126.9780, now=_dt(2026, 12, 13, 10, 30, tzinfo=KST))
            self.assertEqual(get.call_args.kwargs['params']['base_time'], '1000')
        self.assertEqual(data['baseTime'], '2026-12-13T10:00+09:00')

    def test_falls_back_to_previous_hour_when_not_ready(self):
        with mock.patch(KMA_GET, side_effect=[kma_error(), kma_ok(t1h='3.1', reh='58')]) as get:
            data = weather.current_weather(37.5665, 126.9780, now=_dt(2026, 12, 13, 10, 30, tzinfo=KST))
        self.assertEqual([c.kwargs['params']['base_time'] for c in get.call_args_list], ['1000', '0900'])
        self.assertEqual(data, {'temperature': 3.1, 'humidity': 58,
                                'baseTime': '2026-12-13T09:00+09:00', 'source': 'KMA'})

    def test_caches_same_grid_and_base_time(self):
        now = _dt(2026, 12, 13, 10, 30, tzinfo=KST)
        with mock.patch(KMA_GET, return_value=kma_ok()) as get:
            weather.current_weather(37.5665, 126.9780, now=now)
            weather.current_weather(37.5700, 126.9800, now=now)  # 같은 격자
        self.assertEqual(get.call_count, 1)

    @override_settings(DATA_GO_KR_KEY='abc%2Bdef%3D%3D')
    def test_encoded_key_is_decoded_once(self):
        with mock.patch(KMA_GET, return_value=kma_ok()) as get:
            weather.current_weather(37.5665, 126.9780)
        self.assertEqual(get.call_args.kwargs['params']['serviceKey'], 'abc+def==')

    def test_failure_log_does_not_leak_key(self):
        leak = requests.ConnectionError('https://apis.data.go.kr/...?serviceKey=test-key&nx=60')
        with mock.patch(KMA_GET, side_effect=leak), self.assertLogs('bakings.weather', 'WARNING') as logs:
            with self.assertRaises(weather.WeatherUnavailable):
                weather.current_weather(37.5665, 126.9780)
        self.assertNotIn('test-key', '\n'.join(logs.output))
        self.assertIn('ConnectionError', '\n'.join(logs.output))

    @override_settings(DATA_GO_KR_KEY='')
    def test_missing_key(self):
        with mock.patch(KMA_GET) as get, self.assertLogs('bakings.weather', 'ERROR'):
            with self.assertRaises(weather.WeatherUnavailable):
                weather.current_weather(37.5665, 126.9780)
        get.assert_not_called()


@override_settings(DATA_GO_KR_KEY='test-key')
class WeatherApiTests(TestCase):
    url = '/api/v1/weather/current/'

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_requires_login(self):
        self.assertEqual(APIClient().get(self.url).status_code, 401)

    def test_current_weather_for_location(self):
        with mock.patch(KMA_GET, return_value=kma_ok()) as get:
            res = self.client.get(self.url, {'lat': 33.4996, 'lon': 126.5312})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(set(res.data), {'temperature', 'humidity', 'baseTime', 'source'})
        self.assertEqual((res.data['temperature'], res.data['humidity'], res.data['source']), (21.5, 65, 'KMA'))
        params = get.call_args.kwargs['params']
        self.assertEqual((params['nx'], params['ny'], params['dataType']), (53, 38, 'JSON'))

    def test_defaults_to_seoul_without_location(self):
        with mock.patch(KMA_GET, return_value=kma_ok()) as get:
            res = self.client.get(self.url)
        self.assertEqual(res.status_code, 200)
        params = get.call_args.kwargs['params']
        self.assertEqual((params['nx'], params['ny']), (60, 127))

    def test_invalid_location(self):
        with mock.patch(KMA_GET) as get:
            self.assertEqual(self.client.get(self.url, {'lat': 37.5}).status_code, 400)
            self.assertEqual(self.client.get(self.url, {'lat': 'abc', 'lon': 127}).status_code, 400)
            self.assertEqual(self.client.get(self.url, {'lat': 91, 'lon': 127}).status_code, 400)
            res = self.client.get(self.url, {'lat': 35.6762, 'lon': 139.6503})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data['code'], 'LOCATION_OUT_OF_RANGE')
        get.assert_not_called()

    def test_kma_failure_is_502(self):
        with mock.patch(KMA_GET, side_effect=requests.Timeout()), self.assertLogs('bakings.weather', 'WARNING'):
            res = self.client.get(self.url, {'lat': 37.5665, 'lon': 126.9780})
        self.assertEqual(res.status_code, 502)
        self.assertEqual(res.data['code'], 'WEATHER_UNAVAILABLE')

    def test_throttled_per_user(self):
        with mock.patch(KMA_GET, return_value=kma_ok()):
            codes = [self.client.get(self.url).status_code for _ in range(31)]
        self.assertEqual(codes[:30], [200] * 30)
        self.assertEqual(codes[30], 429)


# ---- 시작할 레시피 (OVENOTE-143) ----

from recipes.models import Recipe  # noqa: E402


class PageBaseRecipeTests(TestCase):
    def setUp(self):
        self.menu = Menu.objects.create(name='마카롱', category='제과')
        self.other_menu = Menu.objects.create(name='식빵', category='제빵')
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.recipe = Recipe.objects.create(
            menu=self.menu, title='우유 마카롱', source_type='youtube', source_name='한세 HANSE',
            source_url='https://www.youtube.com/watch?v=abc',
        )
        self.no_menu = Recipe.objects.create(
            menu=None, title='Pavlova', source_type='themealdb', source_name='TheMealDB',
            source_url='https://www.themealdb.com/meal/1',
        )
        self.bread = Recipe.objects.create(menu=self.other_menu, title='기본 식빵', source_type='seed',
                                           source_name='OVENOTE 제공')

    def create(self, **body):
        return self.client.post(reverse('bakings:page-create'),
                                {'menuId': self.menu.pk, 'title': '도전기', **body}, format='json')

    def test_create_with_base_recipe(self):
        res = self.create(baseRecipeId=self.recipe.pk)
        self.assertEqual(res.status_code, 201)
        self.assertEqual(BakingPage.objects.get().base_recipe, self.recipe)
        self.assertEqual(res.data['baseRecipe'], {
            'recipeId': self.recipe.pk, 'title': '우유 마카롱', 'sourceType': 'youtube',
            'sourceName': '한세 HANSE', 'sourceUrl': 'https://www.youtube.com/watch?v=abc',
        })
        # 상세 조회에도 그대로 나온다
        detail = self.client.get(reverse('bakings:page-detail', args=[res.data['pageId']]))
        self.assertEqual(detail.data['baseRecipe']['recipeId'], self.recipe.pk)

    def test_create_without_base_recipe(self):
        for body in ({}, {'baseRecipeId': None}):
            with self.subTest(body=body):
                res = self.create(**body)
                self.assertEqual(res.status_code, 201)
                self.assertIsNone(res.data['baseRecipe'])

    def test_recipe_without_menu_fits_any_menu(self):
        # TheMealDB처럼 메뉴가 안 맞춰진 레시피는 어느 메뉴로든 시작할 수 있다
        res = self.create(baseRecipeId=self.no_menu.pk)
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data['baseRecipe']['sourceName'], 'TheMealDB')

    def test_create_rejects_bad_recipe(self):
        for recipe_id in (self.bread.pk, 9999, 'abc'):
            with self.subTest(recipe_id=recipe_id):
                res = self.create(baseRecipeId=recipe_id)
                self.assertEqual(res.status_code, 400)
                self.assertIn('baseRecipeId', res.data)
        self.assertEqual(self.create(baseRecipeId=self.bread.pk).data['baseRecipeId'], ['고른 메뉴의 레시피가 아니에요.'])
        self.assertFalse(BakingPage.objects.exists())

    def test_patch_cannot_change_base_recipe(self):
        page = BakingPage.objects.create(user=self.user, menu=self.menu, title='도전기', base_recipe=self.recipe)
        url = reverse('bakings:page-detail', args=[page.pk])
        res = self.client.patch(url, {'baseRecipeId': self.no_menu.pk, 'title': '새 제목'}, format='json')
        self.assertEqual(res.status_code, 200)
        page.refresh_from_db()
        self.assertEqual(page.title, '새 제목')
        self.assertEqual(page.base_recipe, self.recipe)

    def test_deleted_recipe_keeps_page(self):
        page = BakingPage.objects.create(user=self.user, menu=self.menu, title='도전기', base_recipe=self.recipe)
        self.recipe.delete()
        page.refresh_from_db()
        self.assertIsNone(page.base_recipe)
        res = self.client.get(reverse('bakings:page-detail', args=[page.pk]))
        self.assertIsNone(res.data['baseRecipe'])


# ---- 메뉴 기본 이미지 ----

from django.test import override_settings  # noqa: E402

from .menu_images import _static_path, menu_image_url, photo_or_menu_image  # noqa: E402

# 앱 안의 실제 이미지(bakings/static/menus)는 빼고 임시 폴더만 보게 한다
FS_ONLY = ['django.contrib.staticfiles.finders.FileSystemFinder']


class MenuDefaultImageTests(TestCase):
    def setUp(self):
        _static_path.cache_clear()
        self.addCleanup(_static_path.cache_clear)

    def test_every_seed_menu_has_image(self):
        load()
        for menu in Menu.objects.all():
            self.assertTrue(menu_image_url(menu).endswith(f'menus/{menu.pk}.jpg'), menu.name)

    def test_no_image_files_keeps_empty(self):
        with tempfile.TemporaryDirectory() as d, override_settings(STATICFILES_DIRS=[d], STATICFILES_FINDERS=FS_ONLY):
            menu = Menu(pk=7, name='x', category='제과')
            self.assertEqual(menu_image_url(menu), '')
            self.assertIsNone(photo_or_menu_image(None, menu))

    def test_menu_image_by_id(self):
        with tempfile.TemporaryDirectory() as d, override_settings(STATICFILES_DIRS=[d], STATICFILES_FINDERS=FS_ONLY):
            (Path(d) / 'menus').mkdir()
            (Path(d) / 'menus' / '7.jpg').write_bytes(b'jpg')
            menu = Menu(pk=7, name='a', category='제과')
            self.assertTrue(menu_image_url(menu).endswith('menus/7.jpg'))
            self.assertEqual(menu_image_url(Menu(pk=8, name='b', category='제과')), '')
            self.assertEqual(photo_or_menu_image('http://x/p.jpg', menu), 'http://x/p.jpg')
            self.assertEqual(menu_image_url(Menu(pk=9, name='c', category='제과', image_url='http://x/m.png')), 'http://x/m.png')
