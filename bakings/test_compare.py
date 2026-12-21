"""버전 나란히 비교 API (OVENOTE-101, API 명세 9장)"""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from .compare import diff_fields, ingredient_amounts
from .models import BakingPage, Menu, SymptomTag, Version, VersionSymptom

User = get_user_model()


def make_version(page, no, *, ingredients=None, oven=170, bake=12, rest=None, rating=None, public=True,
                 humidity=None, symptoms=()):
    v = Version.objects.create(
        page=page, version_no=no, oven_temp=oven, bake_minutes=bake, rest_minutes=rest,
        ingredients=ingredients if ingredients is not None else [{'name': '설탕', 'amount': 90, 'unit': 'g'}],
        humidity=humidity, symptom_text='퍼짐', rating=rating, is_public=public,
    )
    VersionSymptom.objects.bulk_create([VersionSymptom(version=v, tag=t) for t in symptoms])
    return v


class IngredientAmountTests(TestCase):
    def test_amount_text(self):
        self.assertEqual(ingredient_amounts([
            {'name': '설탕', 'amount': 90.0, 'unit': 'g'},
            {'name': ' 소금 ', 'amount': None, 'unit': '약간'},
            {'name': '버터', 'amount': 2.5, 'unit': ''},
            {'name': '설탕', 'amount': 10, 'unit': 'g'},
            {'name': ''}, 'bad',
        ]), {'설탕': '90g + 10g', '소금': '약간', '버터': '2.5'})


class PageCompareTests(TestCase):
    def setUp(self):
        self.menu = Menu.objects.create(name='쿠키', category='제과')
        self.spread = SymptomTag.objects.create(menu=self.menu, name='너무 퍼짐', description='-')
        self.hard = SymptomTag.objects.create(menu=self.menu, name='딱딱함', description='-')
        self.owner = User.objects.create_user(email='o@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='x@example.com', password='pw', nickname='빵순')
        self.page = BakingPage.objects.create(user=self.owner, menu=self.menu, title='초코칩 쿠키 연구')
        sugar = lambda g: [{'name': '설탕', 'amount': g, 'unit': 'g'}, {'name': '버터', 'amount': 100, 'unit': 'g'}]
        self.v1 = make_version(self.page, 1, ingredients=sugar(90), rest=20, rating=2, symptoms=[self.spread])
        self.v2 = make_version(self.page, 2, ingredients=sugar(80), rest=30, rating=None, symptoms=[self.spread])
        self.v3 = make_version(self.page, 3, ingredients=sugar(80), rest=30, rating=4, public=False,
                               symptoms=[self.hard])
        self.client = APIClient()

    def get(self, ids, page=None):
        url = reverse('bakings:page-compare', args=[page or self.page.pk])
        return self.client.get(url, {'versionIds': ids} if ids is not None else {})

    def test_compare_two_public_versions_anonymous(self):
        res = self.get(f'{self.v2.pk},{self.v1.pk}')  # 순서가 달라도 버전 번호 순으로
        self.assertEqual(res.status_code, 200)
        self.assertEqual([v['versionNo'] for v in res.data['versions']], [1, 2])
        self.assertEqual(res.data['diffFields'], ['ingredients.설탕', 'bake.restMinutes', 'rating'])
        first = res.data['versions'][0]
        self.assertEqual(first['bake'], {'ovenTemp': 170, 'bakeMinutes': 12, 'restMinutes': 20, 'restType': None})
        self.assertEqual(first['symptoms'], [{'symptomId': self.spread.pk, 'name': '너무 퍼짐'}])
        self.assertIn('/static/menus/', first['thumbnailUrl'])  # 사진 없음 → 메뉴 기본 이미지
        # 별점 추이는 볼 수 있는 모든 버전 (남에게는 비공개 ver.3이 안 보임)
        self.assertEqual(res.data['ratings'], [
            {'versionId': self.v1.pk, 'versionNo': 1, 'rating': 2},
            {'versionId': self.v2.pk, 'versionNo': 2, 'rating': None},
        ])

    def test_owner_can_include_private_version(self):
        self.client.force_authenticate(self.owner)
        res = self.get(f'{self.v2.pk},{self.v3.pk}')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['diffFields'], ['symptoms', 'rating'])
        self.assertEqual([r['versionNo'] for r in res.data['ratings']], [1, 2, 3])

    def test_others_cannot_include_private_version(self):
        self.client.force_authenticate(self.other)
        res = self.get(f'{self.v2.pk},{self.v3.pk}')
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data['code'], 'VERSION_NOT_FOUND')

    def test_version_from_another_page(self):
        page2 = BakingPage.objects.create(user=self.owner, menu=self.menu, title='다른 연구')
        foreign = make_version(page2, 1)
        res = self.get(f'{self.v1.pk},{foreign.pk}')
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data['code'], 'VERSION_NOT_FOUND')

    def test_hidden_page(self):
        private_page = BakingPage.objects.create(user=self.owner, menu=self.menu, title='비밀')
        a, b = make_version(private_page, 1, public=False), make_version(private_page, 2, public=False)
        res = self.get(f'{a.pk},{b.pk}', page=private_page.pk)
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data['code'], 'PAGE_NOT_FOUND')
        self.assertEqual(self.get('1,2', page=99999).status_code, 404)

    def test_invalid_version_ids(self):
        for ids in (None, '', f'{self.v1.pk}', f'{self.v1.pk},{self.v1.pk}', 'a,b', '1,-2',
                    '1,2,3,4,5'):
            with self.subTest(ids=ids):
                res = self.get(ids)
                self.assertEqual(res.status_code, 400)
                self.assertIn('versionIds', res.data)

    def test_up_to_four_versions(self):
        self.client.force_authenticate(self.owner)
        v4 = make_version(self.page, 4, oven=160)
        res = self.get(f'{self.v1.pk},{self.v2.pk},{self.v3.pk},{v4.pk}')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data['versions']), 4)
        self.assertIn('bake.ovenTemp', res.data['diffFields'])


class DiffFieldsTests(TestCase):
    def setUp(self):
        menu = Menu.objects.create(name='쿠키', category='제과')
        user = User.objects.create_user(email='o@example.com', password='pw', nickname='도연')
        self.page = BakingPage.objects.create(user=user, menu=menu, title='t')

    def test_same_versions_have_no_diff(self):
        a, b = make_version(self.page, 1), make_version(self.page, 2)
        self.assertEqual(diff_fields([a, b]), [])

    def test_added_and_removed_ingredients_and_environment(self):
        a = make_version(self.page, 1, ingredients=[{'name': '설탕', 'amount': 90, 'unit': 'g'}], humidity=50)
        b = make_version(self.page, 2, ingredients=[{'name': '소금', 'amount': 1, 'unit': 'g'}], humidity=51)
        self.assertEqual(diff_fields([a, b]), ['ingredients.설탕', 'ingredients.소금', 'environment.humidity'])

    def test_steps_and_goal(self):
        a, b = make_version(self.page, 1), make_version(self.page, 2)
        b.steps, b.goal = ['반죽 휴지 30분'], '덜 퍼지게'
        self.assertEqual(diff_fields([a, b]), ['steps', 'goal'])
