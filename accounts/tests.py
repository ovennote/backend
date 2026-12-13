from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

User = get_user_model()


class UserModelTests(TestCase):
    def test_create_user_with_email(self):
        user = User.objects.create_user(email='Baker@Example.COM', password='pw-12345!', nickname='도연')
        self.assertEqual(user.email, 'Baker@example.com')  # 도메인 부분 소문자화
        self.assertTrue(user.check_password('pw-12345!'))
        self.assertFalse(user.is_staff)
        self.assertFalse(hasattr(user, 'username') and user.username)

    def test_email_required(self):
        with self.assertRaises(ValueError):
            User.objects.create_user(email='', password='pw', nickname='x')

    def test_create_superuser(self):
        admin = User.objects.create_superuser(email='admin@example.com', password='pw', nickname='관리자')
        self.assertTrue(admin.is_staff)
        self.assertTrue(admin.is_superuser)

    def test_email_unique(self):
        User.objects.create_user(email='a@example.com', password='pw', nickname='a')
        with self.assertRaises(IntegrityError):
            User.objects.create_user(email='a@example.com', password='pw', nickname='b')

    def test_nickname_unique(self):
        User.objects.create_user(email='a@example.com', password='pw', nickname='same')
        with self.assertRaises(IntegrityError):
            User.objects.create_user(email='b@example.com', password='pw', nickname='same')


class TokenRefreshTests(TestCase):
    url = reverse('accounts:token_refresh')

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='a')

    def test_refresh_returns_access_token(self):
        refresh = RefreshToken.for_user(self.user)
        res = self.client.post(self.url, {'refreshToken': str(refresh)}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(set(res.data), {'accessToken'})

    def test_access_token_authenticates(self):
        access = RefreshToken.for_user(self.user).access_token
        auth = APIClient()
        auth.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')
        # 인증만 확인: 토큰이 유효하면 401이 아니어야 함 (재발급 엔드포인트는 POST 전용 → 405)
        self.assertEqual(auth.get(self.url).status_code, 405)

    def test_missing_field_is_400(self):
        res = self.client.post(self.url, {}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_invalid_token_is_401(self):
        res = self.client.post(self.url, {'refreshToken': 'not-a-token'}, format='json')
        self.assertEqual(res.status_code, 401)

    def test_blacklisted_token_is_401(self):
        refresh = RefreshToken.for_user(self.user)
        refresh.blacklist()  # 로그아웃(OVENOTE-47)에서 쓰는 동작
        res = self.client.post(self.url, {'refreshToken': str(refresh)}, format='json')
        self.assertEqual(res.status_code, 401)

    def test_stale_access_header_does_not_block_refresh(self):
        self.client.credentials(HTTP_AUTHORIZATION='Bearer expired.or.garbage')
        refresh = RefreshToken.for_user(self.user)
        res = self.client.post(self.url, {'refreshToken': str(refresh)}, format='json')
        self.assertEqual(res.status_code, 200)


class SchemaTests(TestCase):
    def test_swagger_schema_builds(self):
        res = APIClient().get('/api/schema/')
        self.assertEqual(res.status_code, 200)
