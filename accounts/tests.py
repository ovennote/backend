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
        self.assertEqual(user.email, 'baker@example.com')  # 회원가입·로그인과 같이 전체 소문자화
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


# ---- 회원가입 · 중복 확인 (OVENOTE-45) ----

from unittest import mock  # noqa: E402

from django.core.cache import cache  # noqa: E402


class SignupTests(TestCase):
    url = reverse('accounts:signup')

    def setUp(self):
        cache.clear()  # 요청 제한 카운터 초기화
        self.client = APIClient()

    def payload(self, **overrides):
        return {'email': 'baker@example.com', 'password': 'macaron-1234', 'nickname': '도연', **overrides}

    def test_signup_creates_user(self):
        res = self.client.post(self.url, self.payload(), format='json')
        self.assertEqual(res.status_code, 201)
        self.assertEqual(set(res.data), {'userId', 'email', 'nickname'})
        user = User.objects.get(pk=res.data['userId'])
        self.assertTrue(user.check_password('macaron-1234'))
        self.assertNotIn('password', res.data)

    def test_email_is_lowercased(self):
        res = self.client.post(self.url, self.payload(email='  Baker@Example.COM '), format='json')
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data['email'], 'baker@example.com')

    def test_duplicate_email_case_insensitive(self):
        User.objects.create_user(email='baker@example.com', password='x', nickname='기존')
        res = self.client.post(self.url, self.payload(email='BAKER@example.com'), format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('email', res.data)

    def test_duplicate_nickname(self):
        User.objects.create_user(email='other@example.com', password='x', nickname='도연')
        res = self.client.post(self.url, self.payload(nickname=' 도연 '), format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('nickname', res.data)

    def test_weak_passwords_rejected_with_field_error(self):
        for weak in ['short1', '12345678', 'password', 'baker@example.com']:
            with self.subTest(password=weak):
                res = self.client.post(self.url, self.payload(password=weak), format='json')
                self.assertEqual(res.status_code, 400)
                self.assertIn('password', res.data)
        self.assertFalse(User.objects.exists())

    def test_required_fields_and_nickname_length(self):
        res = self.client.post(self.url, {}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(set(res.data), {'email', 'password', 'nickname'})
        res = self.client.post(self.url, self.payload(nickname='가' * 21), format='json')
        self.assertIn('nickname', res.data)

    def test_stale_token_header_does_not_block_signup(self):
        self.client.credentials(HTTP_AUTHORIZATION='Bearer expired.or.garbage')
        res = self.client.post(self.url, self.payload(), format='json')
        self.assertEqual(res.status_code, 201)

    def test_race_condition_integrity_error_becomes_400(self):
        # 검증은 통과했지만 저장 직전에 다른 요청이 같은 이메일로 가입한 상황
        with mock.patch('accounts.serializers.SignupSerializer.create', side_effect=IntegrityError):
            res = self.client.post(self.url, self.payload(), format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('email', res.data)

    def test_signup_is_throttled(self):
        # 요청 제한은 입력 검증보다 먼저 적용되므로 빈 요청도 횟수에 포함된다 (20/hour)
        codes = [self.client.post(self.url, {}, format='json').status_code for _ in range(21)]
        self.assertEqual(codes[:20], [400] * 20)
        self.assertEqual(codes[20], 429)


class CheckDuplicateTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        User.objects.create_user(email='baker@example.com', password='x', nickname='도연')

    def test_check_email(self):
        url = reverse('accounts:check_email')
        self.assertEqual(self.client.get(url, {'email': 'new@example.com'}).data, {'available': True})
        self.assertEqual(self.client.get(url, {'email': 'BAKER@example.com'}).data, {'available': False})

    def test_check_email_requires_valid_email(self):
        url = reverse('accounts:check_email')
        self.assertEqual(self.client.get(url).status_code, 400)
        self.assertEqual(self.client.get(url, {'email': 'nope'}).status_code, 400)

    def test_check_nickname(self):
        url = reverse('accounts:check_nickname')
        self.assertEqual(self.client.get(url, {'nickname': '새닉네임'}).data, {'available': True})
        self.assertEqual(self.client.get(url, {'nickname': ' 도연 '}).data, {'available': False})
        self.assertEqual(self.client.get(url).status_code, 400)

    def test_check_is_throttled(self):
        url = reverse('accounts:check_nickname')
        codes = [self.client.get(url, {'nickname': f'n{i}'}).status_code for i in range(31)]
        self.assertEqual(codes[:30], [200] * 30)
        self.assertEqual(codes[30], 429)


class LoginTests(TestCase):
    url = reverse('accounts:login')

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.user = User.objects.create_user(email='baker@example.com', password='oven-note-2026', nickname='도연')

    def login(self, email='baker@example.com', password='oven-note-2026', **kwargs):
        return self.client.post(self.url, {'email': email, 'password': password}, format='json', **kwargs)

    def test_login_success(self):
        res = self.login()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(set(res.data), {'accessToken', 'refreshToken', 'user'})
        self.assertEqual(res.data['user'], {'userId': self.user.id, 'nickname': '도연', 'profileImageUrl': None})

        # 발급한 access 토큰으로 인증되고, refresh 토큰으로 재발급된다
        self.assertEqual(RefreshToken(res.data['refreshToken'])['user_id'], str(self.user.id))
        refreshed = self.client.post(
            reverse('accounts:token_refresh'), {'refreshToken': res.data['refreshToken']}, format='json'
        )
        self.assertEqual(refreshed.status_code, 200)

    def test_updates_last_login(self):
        self.assertIsNone(self.user.last_login)
        self.login()
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.last_login)

    def test_email_is_case_insensitive(self):
        self.assertEqual(self.login(email='  Baker@EXAMPLE.com ').status_code, 200)

    def test_wrong_password_and_unknown_email_look_the_same(self):
        wrong_pw = self.login(password='wrong-password')
        unknown = self.login(email='nobody@example.com')
        for res in (wrong_pw, unknown):
            self.assertEqual(res.status_code, 401)
            self.assertEqual(res.data['code'], 'INVALID_CREDENTIALS')
            self.assertIn('WWW-Authenticate', res)
        self.assertEqual(wrong_pw.data, unknown.data)

    def test_inactive_user_cannot_login(self):
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.login().status_code, 401)

    def test_validation_errors(self):
        res = self.client.post(self.url, {'email': 'not-an-email'}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('email', res.data)
        self.assertIn('password', res.data)

    def test_password_is_not_trimmed(self):
        self.assertEqual(self.login(password=' oven-note-2026 ').status_code, 401)

    def test_stale_access_header_does_not_block_login(self):
        res = self.login(HTTP_AUTHORIZATION='Bearer expired.or.broken')
        self.assertEqual(res.status_code, 200)

    def test_profile_image_is_absolute_url(self):
        self.user.profile_image = 'profiles/me.png'
        self.user.save()
        res = self.login()
        self.assertEqual(res.data['user']['profileImageUrl'], 'http://testserver/media/profiles/me.png')

    def test_superuser_created_with_uppercase_can_login(self):
        User.objects.create_superuser(email='Admin@Example.com', password='admin-pass-2026', nickname='관리자')
        self.assertEqual(self.login(email='admin@example.com', password='admin-pass-2026').status_code, 200)

    def test_login_is_throttled(self):
        # 요청 제한은 입력 검증보다 먼저 적용되므로 빈 요청으로 확인 (10/min)
        codes = [self.client.post(self.url, {}, format='json').status_code for _ in range(11)]
        self.assertEqual(codes[:10], [400] * 10)
        self.assertEqual(codes[10], 429)


class LogoutTests(TestCase):
    url = reverse('accounts:logout')

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.user = User.objects.create_user(email='baker@example.com', password='oven-note-2026', nickname='도연')
        self.refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {self.refresh.access_token}')

    def logout(self, token):
        return self.client.post(self.url, {'refreshToken': str(token)}, format='json')

    def refresh_with(self, token):
        return APIClient().post(reverse('accounts:token_refresh'), {'refreshToken': str(token)}, format='json')

    def test_logout_revokes_refresh_token(self):
        self.assertEqual(self.refresh_with(self.refresh).status_code, 200)
        res = self.logout(self.refresh)
        self.assertEqual(res.status_code, 204)
        self.assertEqual(self.refresh_with(self.refresh).status_code, 401)

    def test_requires_login(self):
        res = APIClient().post(self.url, {'refreshToken': str(self.refresh)}, format='json')
        self.assertEqual(res.status_code, 401)

    def test_logout_twice_is_ok(self):
        self.assertEqual(self.logout(self.refresh).status_code, 204)
        self.assertEqual(self.logout(self.refresh).status_code, 204)

    def test_expired_refresh_token_is_ok(self):
        from datetime import timedelta

        expired = RefreshToken.for_user(self.user)
        expired.set_exp(lifetime=-timedelta(seconds=1))
        self.assertEqual(self.logout(expired).status_code, 204)

    def test_broken_token_is_400(self):
        res = self.logout('not.a.token')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data['code'], 'INVALID_TOKEN')

    def test_access_token_is_not_accepted_as_refresh(self):
        res = self.logout(self.refresh.access_token)
        self.assertEqual(res.status_code, 400)

    def test_missing_token_is_400(self):
        res = self.client.post(self.url, {}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('refreshToken', res.data)

    def test_cannot_revoke_someone_elses_token(self):
        other = User.objects.create_user(email='other@example.com', password='oven-note-2026', nickname='다른사람')
        others_refresh = RefreshToken.for_user(other)
        res = self.logout(others_refresh)
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.data['code'], 'TOKEN_OWNER_MISMATCH')
        self.assertEqual(self.refresh_with(others_refresh).status_code, 200)

    def test_other_sessions_stay_logged_in(self):
        # 다른 기기에서 로그인한 세션(다른 refresh 토큰)은 영향 없음
        other_device = RefreshToken.for_user(self.user)
        self.logout(self.refresh)
        self.assertEqual(self.refresh_with(other_device).status_code, 200)
