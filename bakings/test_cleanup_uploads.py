"""cleanup_uploads 명령 (OVENOTE-17·71): 안 붙인 오래된 사진·DB에 없는 파일 정리"""
import io
import os
import shutil
import tempfile
import time
from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from .models import BakingPage, Menu, Version, VersionPhoto

User = get_user_model()


def make_image(name='a.png'):
    buf = io.BytesIO()
    Image.new('RGB', (4, 4), (255, 220, 118)).save(buf, format='PNG')
    return SimpleUploadedFile(name, buf.getvalue(), content_type='image/png')


class CleanupUploadsTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        menu = Menu.objects.create(name='마카롱', category='제과')
        self.page = BakingPage.objects.create(user=self.user, menu=menu, title='연구')
        self.version = Version.objects.create(page=self.page, version_no=1, oven_temp=150, bake_minutes=14)

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def run_cmd(self, *args):
        out = StringIO()
        with self.captureOnCommitCallbacks(execute=True):
            call_command('cleanup_uploads', *args, stdout=out)
        return out.getvalue()

    def photo(self, version=None, hours_ago=0):
        photo = VersionPhoto.objects.create(uploader=self.user, version=version, image=make_image())
        if hours_ago:
            VersionPhoto.objects.filter(pk=photo.pk).update(created_at=timezone.now() - timedelta(hours=hours_ago))
        return photo

    def path(self, name):
        return os.path.join(self.media, name)

    def stray_file(self, name, hours_ago=48):
        path = self.path(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as f:
            f.write(b'x' * 10)
        old = time.time() - hours_ago * 3600
        os.utime(path, (old, old))
        return path

    def test_deletes_only_old_unattached_photos(self):
        old = self.photo(hours_ago=30)
        fresh = self.photo(hours_ago=2)  # 지금 글을 쓰는 중일 수 있다
        attached = self.photo(version=self.version, hours_ago=100)
        old_file = self.path(old.image.name)

        out = self.run_cmd()
        self.assertIn('안 붙인 사진 1장', out)
        self.assertEqual(set(VersionPhoto.objects.values_list('pk', flat=True)), {fresh.pk, attached.pk})
        self.assertFalse(os.path.exists(old_file))
        self.assertTrue(os.path.exists(self.path(fresh.image.name)))
        self.assertTrue(os.path.exists(self.path(attached.image.name)))

    def test_hours_option(self):
        self.photo(hours_ago=3)
        self.run_cmd('--hours', '4')
        self.assertEqual(VersionPhoto.objects.count(), 1)
        self.run_cmd('--hours', '2')
        self.assertEqual(VersionPhoto.objects.count(), 0)

    def test_hours_must_be_positive(self):
        with self.assertRaises(CommandError):
            call_command('cleanup_uploads', '--hours', '0', stdout=StringIO())

    def test_dry_run_keeps_everything(self):
        old = self.photo(hours_ago=30)
        stray = self.stray_file('versions/2026/12/stray.png')
        out = self.run_cmd('--files', '--dry-run')
        self.assertIn('[미리 보기] 안 붙인 사진 1장', out)
        self.assertIn('versions/2026/12/stray.png', out)
        self.assertTrue(VersionPhoto.objects.filter(pk=old.pk).exists())
        self.assertTrue(os.path.exists(stray))

    def test_files_removes_only_unreferenced_old_files_in_upload_dirs(self):
        attached = self.photo(version=self.version)
        self.page.cover_image = make_image('cover.png')
        self.page.save()
        self.user.profile_image = make_image('me.png')
        self.user.save()
        keep = [self.path(attached.image.name), self.path(self.page.cover_image.name),
                self.path(self.user.profile_image.name)]
        for path in keep:  # DB에 있는 파일은 오래돼도 남긴다
            os.utime(path, (time.time() - 99 * 3600,) * 2)

        strays = [self.stray_file('versions/2026/12/stray-a.png'), self.stray_file('covers/2026/12/stray-b.png'),
                  self.stray_file('profiles/stray-c.png')]
        fresh = self.stray_file('versions/2026/12/new.png', hours_ago=1)
        other = self.stray_file('manual/keep.png')  # 우리 폴더가 아니면 건드리지 않음

        out = self.run_cmd('--files')
        self.assertIn('DB에 없는 파일 3개', out)
        for path in strays:
            self.assertFalse(os.path.exists(path), path)
        for path in keep + [fresh, other]:
            self.assertTrue(os.path.exists(path), path)

    def test_without_files_flag_leaves_stray_files(self):
        stray = self.stray_file('versions/2026/12/a.png')
        out = self.run_cmd()
        self.assertNotIn('DB에 없는 파일', out)
        self.assertTrue(os.path.exists(stray))

    def test_missing_media_dirs_are_fine(self):
        out = self.run_cmd('--files')
        self.assertIn('DB에 없는 파일 0개', out)

    def test_files_stops_when_db_has_no_photos(self):
        # 빈 DB(경로를 잘못 잡은 경우)면 모든 파일이 'DB에 없는 파일'이 되므로 멈춘다
        stray = self.stray_file('versions/2026/12/stray.png')
        with self.assertRaises(CommandError):
            call_command('cleanup_uploads', '--files', stdout=StringIO())
        self.assertTrue(os.path.exists(stray))
        out = self.run_cmd('--files', '--force')
        self.assertIn('DB에 없는 파일 1개', out)
        self.assertFalse(os.path.exists(stray))
