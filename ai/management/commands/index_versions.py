"""python manage.py index_versions [--dry-run]

공개 버전 글을 '나도 같은 실패' 책장에 모두 넣고, 이제 공개가 아닌 글은 뺀다.
처음 한 번, 또는 자동 색인(SIMILAR_INDEX_ENABLED)이 꺼져 있던 동안 쌓인 글을 맞출 때 쓴다.
이미 같은 내용으로 들어간 글은 다시 임베딩하지 않는다.
"""
from django.core.management.base import BaseCommand

from ai.services.similar import _key, get_index, index_version, version_text
from ai.services.usage import calc_credits
from bakings.models import Version

TOKENS_PER_CHAR = 1.3


class Command(BaseCommand):
    help = "공개 버전 글을 '나도 같은 실패' 검색 책장에 넣는다(GMS 임베딩 사용)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="GMS를 부르지 않고 개수와 예상 크레딧만 보여 준다")

    def handle(self, *args, dry_run=False, **options):
        versions = (
            Version.objects.filter(is_public=True, page__user__is_active=True)
            .select_related("page__menu", "page__user").prefetch_related("symptoms").order_by("id")
        )
        if dry_run:
            texts = [version_text(v) for v in versions]
            # 한국어는 글자보다 토큰이 약 1.3배 많아서 글자 수에 1.3을 곱한다 (2026-12-15 실제 시험: 글자 286 → 토큰 약 340)
            tokens = round(sum(len(t) for t in texts) * TOKENS_PER_CHAR)
            credits = calc_credits("text-embedding-3-small", tokens, 0)
            self.stdout.write(f"공개 버전 {len(texts)}개, 예상 토큰 약 {tokens:,}, 예상 크레딧 약 {credits:.3f}"
                              " (이미 들어간 글은 건너뛰므로 실제로는 더 적어요)")
            return

        counts = {"indexed": 0, "skipped": 0, "removed": 0}
        public_keys = set()
        for version in versions:
            counts[index_version(version)] += 1
            public_keys.add(_key(version.pk))
        index = get_index()
        stale = [key for key in index.get(include=[])["ids"] if key not in public_keys]
        if stale:
            index.delete(ids=stale)
        self.stdout.write(self.style.SUCCESS(
            f"새로 넣음 {counts['indexed']}개, 그대로 {counts['skipped']}개, 뺌 {len(stale)}개"
        ))
