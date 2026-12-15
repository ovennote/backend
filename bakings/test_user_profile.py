"""남의 프로필·페이지 목록 API (OVENOTE-62, API 명세 1장 GET /users/{id}/, /users/{id}/pages/)"""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.models import Follow

from .models import BakingPage, Menu, Version

User = get_user_model()


def profile_url(user_id):
    return reverse('users:profile', args=[user_id])


def pages_url(user_id):
    return reverse('bakings:user-page-list', args=[user_id])


class UserProfileFixture(TestCase):
    def setUp(self):
        self.menu = Menu.objects.create(name='쿠키', category='제과')
        self.minji = User.objects.create_user(email='m@example.com', password='pw', nickname='민지의 오븐',
                                              bio='쿠키만 굽는 사람')
        self.me = User.objects.create_user(email='me@example.com', password='pw', nickname='도연')
        self.fan = User.objects.create_user(email='f@example.com', password='pw', nickname='버터노트')

        # 공개 2개 + 비공개 1개(5점)인 페이지 / 비공개만 있는 페이지 / 버전이 없는 페이지
        self.cookie = BakingPage.objects.create(user=self.minji, menu=self.menu, title='초코칩 쿠키 연구')
        self.version(self.cookie, 1, rating=3)
        self.version(self.cookie, 2, rating=None)
        self.version(self.cookie, 3, rating=5, public=False)
        self.secret = BakingPage.objects.create(user=self.minji, menu=self.menu, title='비밀 마들렌')
        self.version(self.secret, 1, rating=5, public=False)
        self.empty = BakingPage.objects.create(user=self.minji, menu=self.menu, title='아직 빈 페이지')
        self.done = BakingPage.objects.create(user=self.minji, menu=self.menu, title='버터 쿠키 완성')
        self.version(self.done, 1, rating=5)

        Follow.objects.create(follower=self.fan, following=self.minji)
        Follow.objects.create(follower=self.minji, following=self.fan)
        self.client = APIClient()

    @staticmethod
    def version(page, no, *, rating, public=True):
        return Version.objects.create(page=page, version_no=no, oven_temp=170, bake_minutes=12,
                                      ingredients=[], rating=rating, is_public=public)


class UserProfileTests(UserProfileFixture):
    def test_anonymous_sees_public_profile(self):
        res = self.client.get(profile_url(self.minji.pk))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, {
            'userId': self.minji.pk, 'nickname': '민지의 오븐', 'profileImageUrl': None, 'bio': '쿠키만 굽는 사람',
            'followerCount': 1, 'followingCount': 1, 'pageCount': 2, 'isFollowing': False,
        })
        self.assertNotIn('email', res.data)

    def test_logged_in_follower_gets_is_following(self):
        self.client.force_authenticate(self.fan)
        res = self.client.get(profile_url(self.minji.pk))
        self.assertTrue(res.data['isFollowing'])
        self.client.force_authenticate(self.me)
        self.assertFalse(self.client.get(profile_url(self.minji.pk)).data['isFollowing'])

    def test_owner_counts_every_page(self):
        self.client.force_authenticate(self.minji)
        self.assertEqual(self.client.get(profile_url(self.minji.pk)).data['pageCount'], 4)

    def test_inactive_follower_not_counted(self):
        self.fan.is_active = False
        self.fan.save()
        res = self.client.get(profile_url(self.minji.pk))
        self.assertEqual((res.data['followerCount'], res.data['followingCount']), (0, 0))

    def test_missing_or_inactive_user_is_404(self):
        res = self.client.get(profile_url(9999))
        self.assertEqual((res.status_code, res.data['code']), (404, 'USER_NOT_FOUND'))
        self.minji.is_active = False
        self.minji.save()
        self.assertEqual(self.client.get(profile_url(self.minji.pk)).status_code, 404)


class UserPageListTests(UserProfileFixture):
    def titles(self, res):
        return [item['pageId'] for item in res.data['items']]

    def test_others_see_pages_with_public_versions_only(self):
        self.client.force_authenticate(self.me)
        res = self.client.get(pages_url(self.minji.pk))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.titles(res), [self.done.pk, self.cookie.pk])  # 최신순
        self.assertEqual(res.data['total'], 2)
        cookie = res.data['items'][1]
        # 비공개 ver.3(5점)은 수와 배지에서 빠진다
        self.assertEqual((cookie['versionCount'], cookie['overcomeBadge']), (2, False))
        self.assertTrue(res.data['items'][0]['overcomeBadge'])

    def test_anonymous_same_as_others(self):
        res = self.client.get(pages_url(self.minji.pk))
        self.assertEqual(self.titles(res), [self.done.pk, self.cookie.pk])

    def test_owner_sees_everything(self):
        self.client.force_authenticate(self.minji)
        res = self.client.get(pages_url(self.minji.pk))
        self.assertEqual(self.titles(res), [self.done.pk, self.empty.pk, self.secret.pk, self.cookie.pk])
        by_id = {item['pageId']: item for item in res.data['items']}
        self.assertEqual((by_id[self.cookie.pk]['versionCount'], by_id[self.cookie.pk]['overcomeBadge']), (3, True))
        self.assertEqual(by_id[self.empty.pk]['versionCount'], 0)

    def test_total_matches_profile_page_count(self):
        for viewer in (None, self.me, self.minji):
            self.client.force_authenticate(viewer)
            total = self.client.get(pages_url(self.minji.pk)).data['total']
            self.assertEqual(total, self.client.get(profile_url(self.minji.pk)).data['pageCount'])

    def test_pagination(self):
        res = self.client.get(pages_url(self.minji.pk), {'size': 1, 'page': 2})
        self.assertEqual((res.data['page'], res.data['size'], res.data['total']), (2, 1, 2))
        self.assertEqual(self.titles(res), [self.cookie.pk])

    def test_missing_user_is_404(self):
        res = self.client.get(pages_url(9999))
        self.assertEqual((res.status_code, res.data['code']), (404, 'USER_NOT_FOUND'))
