"""페이지 커버 사진 올리기·지우기 (OVENOTE-16): POST·DELETE /api/v1/pages/{id}/cover/"""
import io
import os
import shutil
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image
from rest_framework.test import APIClient

from .models import BakingPage, Menu, Version, VersionPhoto

User = get_user_model()


def make_image(fmt='PNG', name='cover.png', size=(12, 8), exif=None):
    buf = io.BytesIO()
    img = Image.new('RGB', size, (255, 220, 118))
    if exif is not None:
        img.save(buf, format=fmt, exif=exif)
    else:
        img.save(buf, format=fmt)
    return SimpleUploadedFile(name, buf.getvalue(), content_type=f'image/{fmt.lower()}')


class PageCoverApiTests(TestCase):
    def setUp(self):
        cache.clear()  # 업로드 횟수 제한(throttle) 초기화
        self.media = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()

        self.menu = Menu.objects.create(name='마카롱', category='제과')
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='b@example.com', password='pw', nickname='유정')
        self.page = BakingPage.objects.create(user=self.user, menu=self.menu, title='나의 마카롱 연구')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def url(self, page=None):
        return reverse('bakings:page-cover', args=[(page or self.page).pk])

    def upload(self, image=None, page=None):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.url(page), {'image': image or make_image()}, format='multipart')

    def file_path(self, name):
        return os.path.join(self.media, name)

    def test_upload_sets_cover_and_detail_uses_it(self):
        BakingPage.objects.filter(pk=self.page.pk).update(cover_image_url='https://example.com/old.png')
        res = self.upload()
        self.assertEqual(res.status_code, 200)
        self.page.refresh_from_db()
        self.assertTrue(self.page.cover_image.name.startswith('covers/'))
        self.assertTrue(self.page.cover_image.name.endswith('.png'))
        self.assertEqual(self.page.cover_image_url, '')  # 커버는 한 가지만 남긴다
        self.assertTrue(res.data['coverImageUrl'].startswith('http://testserver/media/covers/'))

        detail = self.client.get(reverse('bakings:page-detail', args=[self.page.pk])).data
        self.assertEqual(detail['coverImageUrl'], res.data['coverImageUrl'])
        self.assertTrue(detail['hasCover'])
        mine = self.client.get(reverse('bakings:my-page-list')).data['items']
        self.assertEqual(mine[0]['coverImageUrl'], res.data['coverImageUrl'])

    def test_uploaded_cover_beats_latest_version_photo(self):
        version = Version.objects.create(page=self.page, version_no=1, oven_temp=150, bake_minutes=14)
        VersionPhoto.objects.create(version=version, uploader=self.user, image=make_image(name='v.png'))
        res = self.upload()
        detail = self.client.get(reverse('bakings:page-detail', args=[self.page.pk])).data
        self.assertEqual(detail['coverImageUrl'], res.data['coverImageUrl'])

    def test_replace_deletes_old_file(self):
        self.upload()
        self.page.refresh_from_db()
        old = self.page.cover_image.name
        self.assertTrue(os.path.exists(self.file_path(old)))

        self.upload(make_image('JPEG', 'new.jpg'))
        self.page.refresh_from_db()
        self.assertNotEqual(self.page.cover_image.name, old)
        self.assertTrue(self.page.cover_image.name.endswith('.jpg'))
        self.assertFalse(os.path.exists(self.file_path(old)))

    def test_strips_exif_and_renames(self):
        exif = Image.Exif()
        exif[0x010F] = 'PhoneMaker'  # Make
        self.upload(make_image('JPEG', 'my-home.jpg', exif=exif.tobytes()))
        self.page.refresh_from_db()
        self.assertNotIn('my-home', self.page.cover_image.name)
        with Image.open(self.file_path(self.page.cover_image.name)) as saved:
            self.assertEqual(len(saved.getexif()), 0)

    def test_rejects_non_image_and_other_formats(self):
        fake = SimpleUploadedFile('a.png', b'not an image', content_type='image/png')
        self.assertEqual(self.upload(fake).status_code, 400)
        res = self.upload(make_image('GIF', 'a.gif'))
        self.assertEqual(res.status_code, 400)
        self.assertIn('image', res.data)
        self.page.refresh_from_db()
        self.assertFalse(self.page.cover_image)

    def test_rejects_too_large(self):
        with mock.patch('bakings.serializers.VERSION_IMAGE_MAX_BYTES', 10):
            res = self.upload()
        self.assertEqual(res.status_code, 400)
        self.assertIn('10MB', str(res.data['image']))

    def test_only_owner(self):
        self.client.force_authenticate(self.other)
        # 남의 페이지가 공개 버전이 없으면 존재를 숨긴다 → 404, 보이는 페이지면 403
        self.assertEqual(self.upload().status_code, 404)
        Version.objects.create(page=self.page, version_no=1, oven_temp=150, bake_minutes=14, is_public=True)
        self.assertEqual(self.upload().status_code, 403)
        self.assertEqual(self.client.delete(self.url()).status_code, 403)

        self.client.force_authenticate(None)
        self.assertEqual(self.upload().status_code, 401)

    def test_delete_clears_cover_and_file(self):
        self.upload()
        self.page.refresh_from_db()
        name = self.page.cover_image.name
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.delete(self.url())
        self.assertEqual(res.status_code, 204)
        self.page.refresh_from_db()
        self.assertFalse(self.page.cover_image)
        self.assertEqual(self.page.cover_image_url, '')
        self.assertFalse(os.path.exists(self.file_path(name)))
        # 커버가 없으면 메뉴 기본 이미지
        detail = self.client.get(reverse('bakings:page-detail', args=[self.page.pk])).data
        self.assertIn('/static/menus/', detail['coverImageUrl'])
        self.assertFalse(detail['hasCover'])

    def test_patch_cover_url_replaces_uploaded_cover(self):
        self.upload()
        self.page.refresh_from_db()
        name = self.page.cover_image.name
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.patch(reverse('bakings:page-detail', args=[self.page.pk]),
                                    {'coverImageUrl': 'https://example.com/n.png'}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['coverImageUrl'], 'https://example.com/n.png')
        self.page.refresh_from_db()
        self.assertFalse(self.page.cover_image)
        self.assertFalse(os.path.exists(self.file_path(name)))

    def test_patch_without_cover_keeps_uploaded_cover(self):
        self.upload()
        self.page.refresh_from_db()
        name = self.page.cover_image.name
        res = self.client.patch(reverse('bakings:page-detail', args=[self.page.pk]), {'title': '새 제목'}, format='json')
        self.assertEqual(res.status_code, 200)
        self.page.refresh_from_db()
        self.assertEqual(self.page.cover_image.name, name)

    def test_page_delete_removes_cover_file(self):
        self.upload()
        self.page.refresh_from_db()
        name = self.page.cover_image.name
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.delete(reverse('bakings:page-detail', args=[self.page.pk]))
        self.assertEqual(res.status_code, 204)
        self.assertFalse(os.path.exists(self.file_path(name)))

    def test_recipe_book_uses_uploaded_cover(self):
        Version.objects.create(page=self.page, version_no=1, oven_temp=150, bake_minutes=14, rating=5)
        res = self.upload()
        book = self.client.get(reverse('community:recipe-book'), {'tab': 'completed'}).data['items']
        self.assertEqual(book[0]['coverImageUrl'], res.data['coverImageUrl'])

    def test_withdrawal_removes_cover_file(self):
        from accounts.withdrawal import withdraw

        self.upload()
        self.page.refresh_from_db()
        name = self.page.cover_image.name
        with self.captureOnCommitCallbacks(execute=True):
            withdraw(self.user)
        self.assertFalse(os.path.exists(self.file_path(name)))
