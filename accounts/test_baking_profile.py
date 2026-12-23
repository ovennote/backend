"""베이킹 취향 설문 GET·PUT /users/me/baking-profile/ (OVENOTE-190)"""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.models import BakingProfile
from bakings.models import Menu

User = get_user_model()


class MyBakingProfileTests(TestCase):
    url = reverse('users:my_baking_profile')

    @classmethod
    def setUpTestData(cls):
        Menu.objects.create(name='초코칩쿠키', category='제과', group='쿠키·구움과자')
        Menu.objects.create(name='바게트', category='제빵', group='식사빵')
        Menu.objects.create(name='기타 메뉴', category='기타', group='')

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(email='baker@example.com', password='oven-note-2026', nickname='도연')
        self.client.force_authenticate(self.user)

    def put(self, body):
        return self.client.put(self.url, body, format='json')

    def test_requires_login(self):
        self.assertEqual(APIClient().get(self.url).status_code, 401)
        self.assertEqual(APIClient().put(self.url, {}, format='json').status_code, 401)

    def test_get_before_answering_is_empty_and_not_created(self):
        res = self.client.get(self.url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, {'experience': '', 'experienceLabel': '', 'interests': [], 'updatedAt': None})
        self.assertFalse(BakingProfile.objects.exists())  # 조회만으로는 만들지 않음

    def test_put_saves_answers(self):
        res = self.put({'experience': 'regular', 'interests': ['식사빵', ' 쿠키·구움과자 ', '식사빵']})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['experience'], 'regular')
        self.assertEqual(res.data['experienceLabel'], '꾸준히 굽고 있어요')
        self.assertEqual(res.data['interests'], ['식사빵', '쿠키·구움과자'])  # 공백·중복 정리, 순서 유지
        self.assertIsNotNone(res.data['updatedAt'])
        self.assertEqual(self.user.baking.experience, 'regular')

    def test_empty_put_means_skipped(self):
        # 건너뛰기: 빈 값으로 저장돼 updatedAt이 생긴다 → 화면이 다시 묻지 않음
        res = self.put({})
        self.assertEqual(res.status_code, 200)
        self.assertEqual((res.data['experience'], res.data['interests']), ('', []))
        self.assertIsNotNone(res.data['updatedAt'])
        self.assertEqual(BakingProfile.objects.count(), 1)

    def test_put_replaces_everything(self):
        self.put({'experience': 'first', 'interests': ['식사빵']})
        res = self.put({'experience': 'confident'})
        self.assertEqual(res.data['interests'], [])
        self.assertEqual(BakingProfile.objects.count(), 1)

    def test_validation(self):
        for body in (
            {'experience': 'expert'},
            {'interests': ['없는 분류']},
            {'interests': ['']},
            {'interests': 'not-a-list'},
            {'interests': ['x' * 31]},
            {'interests': ['식사빵'] * 21},
        ):
            self.assertEqual(self.put(body).status_code, 400, body)

    def test_unknown_interest_message_names_it(self):
        res = self.put({'interests': ['식사빵', '없는 분류']})
        self.assertIn('없는 분류', str(res.data))

    def test_each_user_has_own_profile(self):
        other = User.objects.create_user(email='other@example.com', password='oven-note-2026', nickname='다른사람')
        BakingProfile.objects.create(user=other, experience='confident', interests=['식사빵'])
        self.assertIsNone(self.client.get(self.url).data['updatedAt'])
        self.put({'experience': 'first'})
        other.baking.refresh_from_db()
        self.assertEqual(other.baking.experience, 'confident')

    def test_deleted_with_user(self):
        self.put({'experience': 'some'})
        self.user.delete()
        self.assertFalse(BakingProfile.objects.exists())
