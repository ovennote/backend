"""회원 탈퇴 DELETE /users/me/ (OVENOTE-175, API 명세 1장)"""
import os
import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import BakingProfile, Follow, OvenProfile
from ai.models import ChatSession
from bakings.models import BakingPage, Menu, Version, VersionPhoto
from community.models import Bookmark, Comment, Like

User = get_user_model()
ME_URL = reverse('users:me')
PASSWORD = 'oven-note-2026'


class WithdrawalTests(TestCase):
    def setUp(self):
        cache.clear()  # 탈퇴 요청 횟수 제한(throttle) 초기화
        self.media = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()

        self.cookie = Menu.objects.create(name='초코칩 쿠키', category='제과')
        self.me = User.objects.create_user(email='me@example.com', password=PASSWORD, nickname='도연', bio='빵 굽는 사람')
        self.other = User.objects.create_user(email='o@example.com', password=PASSWORD, nickname='유정')

        self.my_page = BakingPage.objects.create(user=self.me, menu=self.cookie, title='내 쿠키')
        self.my_version = Version.objects.create(page=self.my_page, version_no=1, oven_temp=180, bake_minutes=12, symptom_text='퍼짐', is_public=True)
        self.other_page = BakingPage.objects.create(user=self.other, menu=self.cookie, title='유정 쿠키')
        self.other_version = Version.objects.create(page=self.other_page, version_no=1, oven_temp=180, bake_minutes=12, symptom_text='딱딱', is_public=True)

        # 내가 남긴 것들
        Like.objects.create(user=self.me, version=self.other_version)
        Bookmark.objects.create(user=self.me, page=self.other_page)
        Follow.objects.create(follower=self.me, following=self.other)
        Follow.objects.create(follower=self.other, following=self.me)
        ChatSession.objects.create(user=self.me, title='마카롱 상담')
        OvenProfile.objects.create(user=self.me, oven_type='컨벡션', temp_offset=10)
        BakingProfile.objects.create(user=self.me, experience='some')
        self.my_comment = Comment.objects.create(user=self.me, version=self.other_version, content='저도 그랬어요')
        # 남이 내 글에 남긴 것 → 내 글과 함께 사라진다
        Comment.objects.create(user=self.other, version=self.my_version, content='응원해요')
        Like.objects.create(user=self.other, version=self.my_version)

        self.client = APIClient()
        self.refresh = RefreshToken.for_user(self.me)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {self.refresh.access_token}')

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def withdraw(self, password=PASSWORD):
        return self.client.delete(ME_URL, {'password': password}, format='json')

    def test_wrong_password_is_400_and_keeps_account(self):
        res = self.withdraw('wrong-password')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data['code'], 'WRONG_PASSWORD')
        self.me.refresh_from_db()
        self.assertTrue(self.me.is_active)
        self.assertTrue(BakingPage.objects.filter(pk=self.my_page.pk).exists())

    def test_password_required(self):
        res = self.client.delete(ME_URL, {}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('password', res.data)

    def test_login_required(self):
        res = APIClient().delete(ME_URL, {'password': PASSWORD}, format='json')
        self.assertEqual(res.status_code, 401)

    def test_withdraw_deactivates_and_clears_personal_info(self):
        res = self.withdraw()
        self.assertEqual(res.status_code, 204)

        self.me.refresh_from_db()
        self.assertFalse(self.me.is_active)
        self.assertNotEqual(self.me.email, 'me@example.com')
        self.assertNotEqual(self.me.nickname, '도연')
        self.assertEqual(self.me.bio, '')
        self.assertFalse(self.me.has_usable_password())

    def test_withdraw_removes_my_records_and_reactions(self):
        self.withdraw()

        self.assertFalse(BakingPage.objects.filter(user=self.me).exists())
        self.assertFalse(Version.objects.filter(pk=self.my_version.pk).exists())
        self.assertFalse(Like.objects.filter(user=self.me).exists())
        self.assertFalse(Bookmark.objects.filter(user=self.me).exists())
        self.assertFalse(Follow.objects.filter(follower=self.me).exists())
        self.assertFalse(Follow.objects.filter(following=self.me).exists())
        self.assertFalse(ChatSession.objects.filter(user=self.me).exists())
        self.assertFalse(OvenProfile.objects.filter(user=self.me).exists())
        self.assertFalse(BakingProfile.objects.filter(user=self.me).exists())
        # 남의 기록은 그대로
        self.assertTrue(Version.objects.filter(pk=self.other_version.pk).exists())

    def test_comment_on_others_post_stays_as_withdrawn_member(self):
        self.withdraw()

        self.assertTrue(Comment.objects.filter(pk=self.my_comment.pk).exists())
        viewer = APIClient()
        viewer.force_authenticate(self.other)
        res = viewer.get(reverse('community:version-comments', args=[self.other_version.pk]))
        self.assertEqual(res.status_code, 200)
        authors = [c['author'] for c in res.data['items']]
        self.assertEqual(authors[0]['nickname'], '탈퇴한 회원')
        self.assertIsNone(authors[0]['profileImageUrl'])

    def test_tokens_stop_working(self):
        self.withdraw()

        # access 토큰: 비활성 회원은 인증 실패
        self.assertEqual(self.client.get(ME_URL).status_code, 401)
        # refresh 토큰: 폐기돼 재발급 불가
        res = APIClient().post(reverse('accounts:token_refresh'), {'refreshToken': str(self.refresh)}, format='json')
        self.assertEqual(res.status_code, 401)

    def test_cannot_login_but_can_sign_up_again_with_same_email(self):
        self.withdraw()

        anon = APIClient()
        res = anon.post(reverse('accounts:login'), {'email': 'me@example.com', 'password': PASSWORD}, format='json')
        self.assertEqual(res.status_code, 401)
        self.assertTrue(anon.get(reverse('accounts:check_email'), {'email': 'me@example.com'}).data['available'])
        self.assertTrue(anon.get(reverse('accounts:check_nickname'), {'nickname': '도연'}).data['available'])
        res = anon.post(
            reverse('accounts:signup'),
            {'email': 'me@example.com', 'password': PASSWORD, 'nickname': '도연'},
            format='json',
        )
        self.assertEqual(res.status_code, 201)

    def test_profile_and_version_photos_are_deleted(self):
        self.me.profile_image.save('me.png', ContentFile(b'png'), save=True)
        photo = VersionPhoto(version=self.my_version, uploader=self.me)
        photo.image.save('cookie.png', ContentFile(b'png'), save=True)
        loose = VersionPhoto(uploader=self.me)  # 올렸지만 기록에 안 붙인 사진
        loose.image.save('loose.png', ContentFile(b'png'), save=True)
        paths = [self.me.profile_image.path, photo.image.path, loose.image.path]

        with self.captureOnCommitCallbacks(execute=True):
            self.withdraw()

        self.assertFalse(VersionPhoto.objects.filter(uploader=self.me).exists())
        for path in paths:
            self.assertFalse(os.path.exists(path), path)
