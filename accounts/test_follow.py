"""팔로우 API (OVENOTE-49, API 명세 2장)"""
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from .models import Follow

User = get_user_model()


def follow_url(user_id):
    return reverse('users:follow', args=[user_id])


def followers_url(user_id):
    return reverse('users:followers', args=[user_id])


def followings_url(user_id):
    return reverse('users:followings', args=[user_id])


class FollowFixture(TestCase):
    def setUp(self):
        self.me = User.objects.create_user(email='me@example.com', password='pw', nickname='도연')
        self.minji = User.objects.create_user(email='m@example.com', password='pw', nickname='민지의 오븐')
        self.butter = User.objects.create_user(email='b@example.com', password='pw', nickname='버터노트')
        self.client = APIClient()


class FollowModelTests(FollowFixture):
    def test_no_duplicate_or_self_follow(self):
        Follow.objects.create(follower=self.me, following=self.minji)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Follow.objects.create(follower=self.me, following=self.minji)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Follow.objects.create(follower=self.me, following=self.me)


class FollowToggleTests(FollowFixture):
    def test_requires_login(self):
        self.assertEqual(self.client.post(follow_url(self.minji.id)).status_code, 401)
        self.assertEqual(self.client.delete(follow_url(self.minji.id)).status_code, 401)

    def test_follow_then_again(self):
        self.client.force_authenticate(self.me)
        response = self.client.post(follow_url(self.minji.id))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data, {'isFollowing': True, 'followerCount': 1, 'followingCount': 0})
        response = self.client.post(follow_url(self.minji.id))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['followerCount'], 1)
        self.assertEqual(Follow.objects.count(), 1)

    def test_unfollow_twice(self):
        Follow.objects.create(follower=self.me, following=self.minji)
        self.client.force_authenticate(self.me)
        for _ in range(2):
            response = self.client.delete(follow_url(self.minji.id))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, {'isFollowing': False, 'followerCount': 0, 'followingCount': 0})

    def test_self_and_missing(self):
        self.client.force_authenticate(self.me)
        response = self.client.post(follow_url(self.me.id))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'CANNOT_FOLLOW_SELF')
        response = self.client.post(follow_url(99999))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['code'], 'USER_NOT_FOUND')
        User.objects.filter(pk=self.minji.pk).update(is_active=False)
        self.assertEqual(self.client.post(follow_url(self.minji.id)).status_code, 404)

    def test_state_is_public(self):
        Follow.objects.create(follower=self.me, following=self.minji)
        Follow.objects.create(follower=self.minji, following=self.butter)
        response = self.client.get(follow_url(self.minji.id))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {'isFollowing': False, 'followerCount': 1, 'followingCount': 1})
        self.client.force_authenticate(self.me)
        self.assertTrue(self.client.get(follow_url(self.minji.id)).data['isFollowing'])

    def test_me_shows_real_counts(self):
        Follow.objects.create(follower=self.me, following=self.minji)
        Follow.objects.create(follower=self.butter, following=self.me)
        self.client.force_authenticate(self.me)
        data = self.client.get(reverse('users:me')).data
        self.assertEqual((data['followerCount'], data['followingCount']), (1, 1))

    def test_counts_skip_inactive_users(self):
        Follow.objects.create(follower=self.me, following=self.minji)
        Follow.objects.create(follower=self.butter, following=self.minji)
        User.objects.filter(pk=self.butter.pk).update(is_active=False)
        self.assertEqual(self.client.get(follow_url(self.minji.id)).data['followerCount'], 1)


class FollowListTests(FollowFixture):
    def setUp(self):
        super().setUp()
        self.first = Follow.objects.create(follower=self.me, following=self.minji)
        self.second = Follow.objects.create(follower=self.butter, following=self.minji)
        Follow.objects.create(follower=self.minji, following=self.butter)

    def test_followers_latest_first_with_my_state(self):
        Follow.objects.create(follower=self.me, following=self.butter)
        self.client.force_authenticate(self.me)
        response = self.client.get(followers_url(self.minji.id))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([u['nickname'] for u in response.data['items']], ['버터노트', '도연'])
        self.assertEqual([u['isFollowing'] for u in response.data['items']], [True, False])
        self.assertEqual(response.data['total'], 2)
        self.assertEqual(set(response.data['items'][0]), {'userId', 'nickname', 'profileImageUrl', 'isFollowing'})

    def test_followings_anonymous(self):
        response = self.client.get(followings_url(self.minji.id))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['items'], [
            {'userId': self.butter.id, 'nickname': '버터노트', 'profileImageUrl': None, 'isFollowing': False},
        ])

    def test_inactive_users_hidden_and_missing_404(self):
        User.objects.filter(pk=self.butter.pk).update(is_active=False)
        response = self.client.get(followers_url(self.minji.id))
        self.assertEqual([u['nickname'] for u in response.data['items']], ['도연'])
        self.assertEqual(self.client.get(followers_url(99999)).status_code, 404)
        self.assertEqual(self.client.get(followings_url(self.butter.id)).status_code, 404)

    def test_deleting_user_removes_follows(self):
        self.minji.delete()
        self.assertFalse(Follow.objects.exists())
