"""올리고 쓰지 않은 사진 정리 (OVENOTE-17·71)

1) 버전 사진(VersionPhoto)은 POST /images/로 먼저 올리고 글을 쓸 때 imageIds로 붙인다.
   글을 안 쓰고 나가면 어느 버전에도 붙지 않은 사진이 남는다 → 올린 지 --hours 시간이 지난 것을 지운다.
   행을 지우면 bakings/signals.py가 커밋 뒤에 파일도 지운다.
2) --files: media의 우리 폴더(versions·covers·profiles)에서 DB 어디에도 없는 파일을 지운다.
   예전 버그·중간에 끊긴 업로드로 파일만 남은 경우. 올리는 중인 파일을 건드리지 않게 --hours보다 오래된 것만.

여러 번 실행해도 안전하다. docker-entrypoint.sh가 컨테이너를 띄울 때마다 1)만 실행한다.
--files는 DB에 사진이 하나도 없으면 멈춘다(DB 경로를 잘못 잡아 빈 DB가 떴을 때 사진을 다 지우지 않게, --force로 넘김).

    python manage.py cleanup_uploads              # 24시간 지난 안 붙인 사진
    python manage.py cleanup_uploads --files      # + DB에 없는 파일
    python manage.py cleanup_uploads --dry-run    # 지우지 않고 개수만
"""
import os
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from bakings.models import BakingPage, VersionPhoto

# 우리가 upload_to로 쓰는 폴더만 본다. media에 다른 것(수동으로 둔 파일 등)이 있어도 건드리지 않는다
UPLOAD_DIRS = ('versions', 'covers', 'profiles')
DEFAULT_HOURS = 24


def _size(total):
    if total < 1024 * 1024:
        return f'{total / 1024:.1f}KB'
    return f'{total / 1024 / 1024:.1f}MB'


class Command(BaseCommand):
    help = '어느 버전에도 붙지 않은 오래된 사진(과 --files면 DB에 없는 파일)을 지운다'

    def add_arguments(self, parser):
        parser.add_argument('--hours', type=int, default=DEFAULT_HOURS,
                            help=f'올린 지 이 시간이 지난 것만 지운다 (기본 {DEFAULT_HOURS}, 1 이상)')
        parser.add_argument('--files', action='store_true', help='media에서 DB에 없는 파일도 지운다')
        parser.add_argument('--dry-run', action='store_true', help='지우지 않고 무엇을 지울지만 보여 준다')
        parser.add_argument('--force', action='store_true',
                            help='--files: DB에 사진이 하나도 없어도 지운다 (DB를 새로 만든 경우에만)')

    def handle(self, *args, hours, files, dry_run, force, **options):
        if hours < 1:
            # 0이면 지금 글을 쓰는 중인 사람의 사진까지 지워진다
            raise CommandError('--hours는 1 이상이어야 해요.')
        cutoff = timezone.now() - timedelta(hours=hours)
        prefix = '[미리 보기] ' if dry_run else ''

        stale = VersionPhoto.objects.filter(version__isnull=True, created_at__lt=cutoff)
        count = stale.count()
        if not dry_run and count:
            with transaction.atomic():
                stale.delete()  # 행마다 post_delete 신호 → 커밋 뒤 파일 삭제
        self.stdout.write(f'{prefix}안 붙인 사진 {count}장 정리 ({hours}시간 지난 것)')

        if files:
            removed, total = self._orphan_files(cutoff, dry_run, force)
            self.stdout.write(f'{prefix}DB에 없는 파일 {removed}개 정리 ({_size(total)})')

    def _referenced(self):
        names = set(VersionPhoto.objects.exclude(image='').values_list('image', flat=True))
        names |= set(BakingPage.objects.exclude(cover_image='').values_list('cover_image', flat=True))
        names |= set(get_user_model().objects.exclude(profile_image='').values_list('profile_image', flat=True))
        return names

    def _orphan_files(self, cutoff, dry_run, force):
        root = settings.MEDIA_ROOT
        referenced = self._referenced()
        # DB 경로를 잘못 잡아 빈 DB가 뜨면 모든 사진이 'DB에 없는 파일'이 된다. 그럴 때는 멈춘다
        guard = not referenced and not force and not dry_run
        cutoff_ts = cutoff.timestamp()
        removed = total = 0
        for top in UPLOAD_DIRS:
            base = os.path.join(root, top)
            if not os.path.isdir(base):
                continue
            for dirpath, _dirnames, filenames in os.walk(base):
                for filename in filenames:
                    path = os.path.join(dirpath, filename)
                    name = os.path.relpath(path, root).replace(os.sep, '/')
                    if name in referenced or os.path.islink(path):
                        continue
                    stat = os.stat(path)
                    if stat.st_mtime >= cutoff_ts:
                        continue  # 방금 올라와 아직 DB에 저장되기 전일 수 있다
                    if guard:
                        raise CommandError(
                            'DB에 사진이 하나도 없어서 파일 정리를 멈췄어요. DB 경로(SQLITE_PATH)를 확인하고, '
                            '정말 모두 지울 거면 --force를 붙여 주세요.')
                    removed += 1
                    total += stat.st_size
                    if dry_run:
                        self.stdout.write(f'  {name}')
                    else:
                        os.remove(path)
        return removed, total
