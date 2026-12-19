"""보안 점검 테스트 (OVENOTE-38).

한 파일에 모아 둔 이유: 기능별 테스트는 "이 기능이 되는가"를 보고, 여기는 "남이·로그인 없이 할 수 없는가"를 API 전체에 걸쳐 본다.
새 API를 만들면 아래 표(MATRIX)에 한 줄을 더하면 된다.
"""
import io
import os
import shutil
import tempfile
from unittest import mock

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from PIL import Image
from rest_framework.test import APIClient

from accounts.models import User
from ai.models import AIAnalysis, ChatSession
from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionPhoto
from community.models import Comment


def jpeg_with_gps(size=(40, 20), orientation=None):
    """휴대폰 사진처럼 GPS 위치와 회전 정보가 EXIF에 들어 있는 JPEG."""
    img = Image.new('RGB', size, (250, 200, 120))
    exif = Image.Exif()
    exif[0x010F] = 'PhoneMaker'                     # Make
    gps = exif.get_ifd(0x8825)                       # GPSInfo
    gps[1], gps[2] = 'N', (37.0, 30.0, 0.0)          # 위도
    gps[3], gps[4] = 'E', (127.0, 2.0, 0.0)          # 경도
    if orientation:
        exif[0x0112] = orientation
    buf = io.BytesIO()
    img.save(buf, format='JPEG', exif=exif)
    return buf.getvalue()


class SecurityBase(TestCase):
    def setUp(self):
        cache.clear()  # 요청 제한(throttle) 카운트가 테스트끼리 섞이지 않게
        self.media = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()

        self.owner = User.objects.create_user(email='owner@example.com', password='pw', nickname='주인')
        self.other = User.objects.create_user(email='other@example.com', password='pw', nickname='남')
        menu = Menu.objects.create(name='마카롱', category='제과')
        self.tag = SymptomTag.objects.create(menu=menu, name='피에 없음', description='d')
        self.page = BakingPage.objects.create(user=self.owner, menu=menu, title='주인의 마카롱')
        self.public = self.make_version(1, True)
        self.private = self.make_version(2, False)
        self.comment = Comment.objects.create(user=self.owner, version=self.public, content='주인 댓글')
        self.session = ChatSession.objects.create(user=self.owner, version=self.private)
        self.photo = VersionPhoto.objects.create(
            uploader=self.owner, image=SimpleUploadedFile('a.jpg', jpeg_with_gps(), content_type='image/jpeg'),
        )

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)
        cache.clear()

    def make_version(self, no, public):
        version = Version.objects.create(
            page=self.page, version_no=no, oven_temp=150, bake_minutes=14,
            symptom_text='피에가 안 생겼어요', rating=2, is_public=public,
        )
        version.symptoms.add(self.tag)
        return version

    def client_for(self, user=None):
        client = APIClient()
        if user is not None:
            client.force_authenticate(user)
        return client


# (설명, 메서드, URL 이름, 인자를 만드는 함수, 보낼 값, 남이 받아야 할 코드)
# 남의 비공개 버전은 "있는지조차" 숨기므로 404, 보이지만 내 것이 아니면 403 (API 명세 0장)
MATRIX = [
    ('남의 비공개 버전 보기', 'get', 'bakings:version-detail', lambda t: [t.private.pk], None, 404),
    ('남의 비공개 버전 수정', 'put', 'bakings:version-detail', lambda t: [t.private.pk], {'goal': 'x'}, 404),
    ('남의 공개 버전 수정', 'put', 'bakings:version-detail', lambda t: [t.public.pk], {'goal': 'x'}, 403),
    ('남의 공개 버전 삭제', 'delete', 'bakings:version-detail', lambda t: [t.public.pk], None, 403),
    ('남의 버전 공개 여부 바꾸기', 'patch', 'bakings:version-visibility', lambda t: [t.public.pk],
     {'isPublic': False}, 403),
    ('남의 비공개 버전 포크', 'post', 'bakings:version-fork', lambda t: [t.private.pk], {}, 404),
    ('남의 비공개 버전 포크 목록', 'get', 'bakings:version-forks', lambda t: [t.private.pk], None, 404),
    ('남의 페이지 수정', 'patch', 'bakings:page-detail', lambda t: [t.page.pk], {'title': 'x'}, 403),
    ('남의 페이지 삭제', 'delete', 'bakings:page-detail', lambda t: [t.page.pk], None, 403),
    ('남의 페이지에 버전 쓰기', 'post', 'bakings:version-create', lambda t: [t.page.pk], {}, 403),
    ('남의 비공개 버전 댓글 보기', 'get', 'community:version-comments', lambda t: [t.private.pk], None, 404),
    ('남의 비공개 버전에 댓글', 'post', 'community:version-comments', lambda t: [t.private.pk],
     {'content': 'x'}, 404),
    ('남의 비공개 버전에 하트', 'post', 'community:version-likes', lambda t: [t.private.pk], None, 404),
    ('남의 댓글 수정', 'patch', 'community:comment-detail', lambda t: [t.comment.pk], {'content': 'x'}, 403),
    ('남의 댓글 삭제', 'delete', 'community:comment-detail', lambda t: [t.comment.pk], None, 403),
    ('남의 비공개 버전 분석 보기', 'get', 'ai:version-analysis', lambda t: [t.private.pk], None, 404),
    ('남의 공개 버전 분석 요청', 'post', 'ai:version-analysis', lambda t: [t.public.pk], {}, 403),
    ('남의 대화 메시지 보기', 'get', 'ai:chat-messages', lambda t: [t.session.pk], None, 404),
    ('남의 대화에 메시지 보내기', 'post', 'ai:chat-messages', lambda t: [t.session.pk], {'content': 'x'}, 404),
    ('남의 대화 지우기', 'delete', 'ai:chat-session', lambda t: [t.session.pk], None, 404),
    ('남의 비공개 버전으로 대화 시작', 'post', 'ai:chat-sessions', lambda t: [], {'versionId': 0}, 404),
]


class OtherUserAccessTests(SecurityBase):
    """로그인한 다른 사람이 남의 것을 보거나 바꿀 수 없다."""

    def test_matrix(self):
        client = self.client_for(self.other)
        for label, method, name, args, data, expected in MATRIX:
            if name == 'ai:chat-sessions':
                data = {'versionId': self.private.pk}
            with self.subTest(label):
                res = getattr(client, method)(reverse(name, args=args(self)), data, format='json')
                self.assertEqual(res.status_code, expected, f'{label}: {res.status_code} {getattr(res, "data", "")}')

        # 아무것도 바뀌지 않았다
        self.page.refresh_from_db()
        self.public.refresh_from_db()
        self.comment.refresh_from_db()
        self.assertEqual(self.page.title, '주인의 마카롱')
        self.assertTrue(self.public.is_public)
        self.assertEqual(self.comment.content, '주인 댓글')
        self.assertTrue(ChatSession.objects.filter(pk=self.session.pk).exists())
        self.assertFalse(AIAnalysis.objects.exists())

    def test_cannot_attach_someone_elses_photo(self):
        """남이 올린 사진 id를 내 글에 붙이면 400 (사진을 가로채 내 글에 쓰지 못하게)."""
        menu = self.page.menu
        mine = BakingPage.objects.create(user=self.other, menu=menu, title='내 마카롱')
        res = self.client_for(self.other).post(reverse('bakings:version-create', args=[mine.pk]), {
            'ingredients': [{'name': '아몬드가루', 'amount': 100, 'unit': 'g'}],
            'steps': ['굽기'],
            'bake': {'ovenTemp': 150, 'bakeMinutes': 14},
            'environment': {'temperature': 20, 'humidity': 50, 'source': 'USER'},
            'symptomIds': [self.tag.pk], 'symptomText': '피에 없음', 'rating': 2,
            'imageIds': [self.photo.pk],
        }, format='json')
        self.assertEqual(res.status_code, 400)
        self.photo.refresh_from_db()
        self.assertIsNone(self.photo.version_id)

    def test_private_version_hidden_from_lists(self):
        """피드·남의 페이지 목록·페이지 상세에 남의 비공개 버전이 섞여 나오지 않는다."""
        client = self.client_for(self.other)
        feed = client.get(reverse('community:feed'))
        self.assertEqual(feed.status_code, 200)
        self.assertNotIn(self.private.pk, [item.get('versionId') for item in feed.data['items']])

        page = client.get(reverse('bakings:page-detail', args=[self.page.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(self.private.pk, [v['versionId'] for v in page.data['versions']])


class AnonymousAccessTests(SecurityBase):
    """로그인하지 않으면 쓰기와 내 정보 API는 401."""

    def test_writes_and_private_data_need_login(self):
        client = self.client_for()
        cases = [
            ('get', reverse('users:me'), None),
            ('get', reverse('users:my_oven'), None),
            ('get', reverse('bakings:my-page-list'), None),
            ('get', reverse('dashboard:dashboard'), None),
            ('get', reverse('community:recipe-book'), None),
            ('get', reverse('community:recipe-book-analyses'), None),
            ('get', reverse('recipes:recipe-recommended'), None),
            ('post', reverse('bakings:page-create'), {'title': 'x'}),
            ('post', reverse('bakings:image-upload'), {}),
            ('post', reverse('community:version-comments', args=[self.public.pk]), {'content': 'x'}),
            ('post', reverse('community:version-likes', args=[self.public.pk]), None),
            ('post', reverse('bakings:version-fork', args=[self.public.pk]), {}),
            ('post', reverse('ai:chat-sessions'), {}),
            ('post', reverse('ai:version-analysis', args=[self.public.pk]), {}),
            ('get', reverse('bakings:weather-current'), None),
        ]
        for method, url, data in cases:
            with self.subTest(f'{method} {url}'):
                res = getattr(client, method)(url, data, format='json')
                self.assertEqual(res.status_code, 401)

    def test_anonymous_never_sees_private_version(self):
        res = self.client_for().get(reverse('bakings:version-detail', args=[self.private.pk]))
        self.assertEqual(res.status_code, 404)


@override_settings(REST_FRAMEWORK={
    **__import__('django.conf').conf.settings.REST_FRAMEWORK,
    'NUM_PROXIES': 1,
})
class ForwardedForSpoofTests(TestCase):
    """요청 제한은 프록시(nginx)가 붙인 진짜 IP로 센다. 사용자가 X-Forwarded-For를 지어 보내도 피할 수 없다."""

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_login_throttle_not_bypassed_by_fake_forwarded_for(self):
        client = APIClient()
        url = reverse('accounts:login')
        codes = []
        for i in range(12):  # login: 10/min
            # nginx는 사용자가 보낸 값 뒤에 진짜 IP를 붙인다($proxy_add_x_forwarded_for)
            res = client.post(url, {'email': 'x@example.com', 'password': 'wrong'}, format='json',
                              HTTP_X_FORWARDED_FOR=f'10.0.0.{i}, 203.0.113.7')
            codes.append(res.status_code)
        self.assertEqual(codes[:10], [401] * 10)
        self.assertEqual(codes[10:], [429, 429])

    def test_different_real_clients_are_counted_separately(self):
        client = APIClient()
        url = reverse('accounts:login')
        for _ in range(10):
            client.post(url, {'email': 'x@example.com', 'password': 'wrong'}, format='json',
                        HTTP_X_FORWARDED_FOR='203.0.113.7')
        res = client.post(url, {'email': 'x@example.com', 'password': 'wrong'}, format='json',
                          HTTP_X_FORWARDED_FOR='198.51.100.9')
        self.assertEqual(res.status_code, 401)


class DirectConnectionSpoofTests(TestCase):
    """프록시 없이 바로 붙는 개발 서버(기본 NUM_PROXIES=0)에서는 X-Forwarded-For를 아예 믿지 않는다."""

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_forwarded_for_ignored_without_proxy(self):
        client = APIClient()
        url = reverse('accounts:login')
        codes = [
            client.post(url, {'email': 'x@example.com', 'password': 'wrong'}, format='json',
                        HTTP_X_FORWARDED_FOR=f'10.0.0.{i}').status_code
            for i in range(11)
        ]
        self.assertEqual(codes[-1], 429)


class UploadMetadataTests(SecurityBase):
    """올린 사진에서 위치(GPS) 같은 EXIF 정보를 지우고 저장한다. 사진은 /media/로 누구나 받을 수 있어서."""

    def saved_exif(self, path):
        with Image.open(path) as img:
            return dict(img.getexif()), img.size

    def test_version_photo_exif_removed(self):
        client = self.client_for(self.owner)
        upload = SimpleUploadedFile('IMG_0001.jpg', jpeg_with_gps(), content_type='image/jpeg')
        res = client.post(reverse('bakings:image-upload'), {'images[]': [upload]}, format='multipart')
        self.assertEqual(res.status_code, 201, res.data)
        photo = VersionPhoto.objects.get(pk=res.data[0]['imageId'])
        exif, _ = self.saved_exif(photo.image.path)
        self.assertEqual(exif, {})
        self.assertNotIn('IMG_0001', photo.image.name)

    def test_rotation_kept_when_exif_removed(self):
        """회전 정보(Orientation=6, 90° 돌림)를 지우기 전에 픽셀에 반영해서 사진이 눕지 않는다."""
        client = self.client_for(self.owner)
        upload = SimpleUploadedFile('a.jpg', jpeg_with_gps(size=(40, 20), orientation=6), content_type='image/jpeg')
        res = client.post(reverse('bakings:image-upload'), {'images[]': [upload]}, format='multipart')
        photo = VersionPhoto.objects.get(pk=res.data[0]['imageId'])
        exif, size = self.saved_exif(photo.image.path)
        self.assertEqual(exif, {})
        self.assertEqual(size, (20, 40))

    def test_profile_image_exif_removed(self):
        client = self.client_for(self.owner)
        upload = SimpleUploadedFile('me.jpg', jpeg_with_gps(), content_type='image/jpeg')
        res = client.post(reverse('users:profile_image'), {'image': upload}, format='multipart')
        self.assertEqual(res.status_code, 200, res.data)
        self.owner.refresh_from_db()
        exif, _ = self.saved_exif(self.owner.profile_image.path)
        self.assertEqual(exif, {})

    def test_png_text_chunks_removed(self):
        img = Image.new('RGB', (10, 10), (1, 2, 3))
        from PIL.PngImagePlugin import PngInfo
        info = PngInfo()
        info.add_text('Comment', '<script>alert(1)</script>')
        buf = io.BytesIO()
        img.save(buf, format='PNG', pnginfo=info)
        client = self.client_for(self.owner)
        res = client.post(reverse('bakings:image-upload'),
                          {'images[]': [SimpleUploadedFile('a.png', buf.getvalue(), content_type='image/png')]},
                          format='multipart')
        photo = VersionPhoto.objects.get(pk=res.data[0]['imageId'])
        with Image.open(photo.image.path) as saved:
            self.assertNotIn('Comment', saved.info)
            self.assertEqual(saved.getpixel((0, 0)), (1, 2, 3))  # 사진 자체는 그대로


class SecurityHeaderTests(TestCase):
    def test_api_responses_carry_basic_headers(self):
        res = APIClient().get(reverse('bakings:menu-list'))
        self.assertEqual(res['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(res['X-Frame-Options'], 'DENY')
        self.assertEqual(res['Referrer-Policy'], 'same-origin')


def rates(**changes):
    """요청 제한 값을 테스트에서만 작게 바꾼다 (실제 값으로 20번씩 올리면 느리다).

    DRF는 제한 값을 처음 불러올 때 클래스 속성(THROTTLE_RATES)에 담아 두어서 override_settings로는 안 바뀐다.
    """
    from rest_framework.throttling import SimpleRateThrottle
    return mock.patch.object(SimpleRateThrottle, 'THROTTLE_RATES', {**SimpleRateThrottle.THROTTLE_RATES, **changes})


class NewThrottleTests(SecurityBase):
    @rates(upload='2/min')
    def test_upload_throttled_per_user(self):
        client = self.client_for(self.owner)
        codes = [
            client.post(reverse('bakings:image-upload'),
                        {'images[]': [SimpleUploadedFile('a.jpg', jpeg_with_gps(), content_type='image/jpeg')]},
                        format='multipart').status_code
            for _ in range(3)
        ]
        self.assertEqual(codes, [201, 201, 429])
        # 프로필 사진도 같은 묶음으로 센다
        res = client.post(reverse('users:profile_image'),
                          {'image': SimpleUploadedFile('me.jpg', jpeg_with_gps(), content_type='image/jpeg')},
                          format='multipart')
        self.assertEqual(res.status_code, 429)
        # 다른 사람은 따로 센다
        res = self.client_for(self.other).post(
            reverse('bakings:image-upload'),
            {'images[]': [SimpleUploadedFile('a.jpg', jpeg_with_gps(), content_type='image/jpeg')]},
            format='multipart')
        self.assertEqual(res.status_code, 201)

    @rates(token_refresh='2/min')
    def test_token_refresh_throttled(self):
        client = self.client_for()
        url = reverse('accounts:token_refresh')
        codes = [client.post(url, {'refreshToken': 'guess'}, format='json').status_code for _ in range(3)]
        self.assertEqual(codes[-1], 429)


class CleanImageTests(TestCase):
    def test_transparent_png_keeps_alpha(self):
        from config.uploads import clean_image
        img = Image.new('RGBA', (4, 4), (0, 0, 0, 0))
        img.putpixel((1, 1), (255, 0, 0, 255))
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        out = clean_image(io.BytesIO(buf.getvalue()), 'PNG', 'png')
        with Image.open(out) as saved:
            self.assertEqual(saved.getpixel((0, 0))[3], 0)
            self.assertEqual(saved.getpixel((1, 1)), (255, 0, 0, 255))
        self.assertTrue(out.name.endswith('.png'))

    def test_palette_png_transparency_kept(self):
        """팔레트(P) PNG의 투명색이 검게 바뀌지 않는다."""
        from config.uploads import clean_image
        img = Image.new('P', (4, 4), 0)
        img.putpalette([0, 0, 0, 0, 0, 255] + [0] * 762)
        img.putpixel((2, 2), 1)
        buf = io.BytesIO()
        img.save(buf, format='PNG', transparency=0)
        out = clean_image(io.BytesIO(buf.getvalue()), 'PNG', 'png')
        with Image.open(out) as saved:
            self.assertEqual(saved.mode, 'RGBA')
            self.assertEqual(saved.getpixel((0, 0))[3], 0)
            self.assertEqual(saved.getpixel((2, 2)), (0, 0, 255, 255))

    def test_cmyk_jpeg_becomes_rgb(self):
        from config.uploads import clean_image
        buf = io.BytesIO()
        Image.new('CMYK', (4, 4), (0, 255, 255, 0)).save(buf, format='JPEG')
        out = clean_image(io.BytesIO(buf.getvalue()), 'JPEG', 'jpg')
        with Image.open(out) as saved:
            self.assertEqual(saved.mode, 'RGB')


class EnvIntTests(SimpleTestCase):
    """.env.example을 복사해 값을 비워 둔 줄(KEY=)이 있어도 서버가 뜬다"""

    def test_empty_or_missing_uses_default(self):
        from config.settings import env_int

        with mock.patch.dict('os.environ', {'OVENOTE_TEST_INT': '  '}):
            self.assertEqual(env_int('OVENOTE_TEST_INT', 3), 3)
        with mock.patch.dict('os.environ', {}, clear=False):
            os.environ.pop('OVENOTE_TEST_INT', None)
            self.assertEqual(env_int('OVENOTE_TEST_INT', 3), 3)
        with mock.patch.dict('os.environ', {'OVENOTE_TEST_INT': ' 2 '}):
            self.assertEqual(env_int('OVENOTE_TEST_INT', 3), 2)
