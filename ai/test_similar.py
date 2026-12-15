"""'나도 같은 실패' 검색 테스트 (ai/services/similar.py, ai/signals.py, index_versions).

GMS는 부르지 않는다: 임베딩은 글 속 낱말 수로 만든 가짜 좌표, 벡터DB는 테스트마다 새 임시 폴더.
"""
import io
import shutil
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionSymptom

from .services import similar
from .services.llm import LLMError

User = get_user_model()
WORDS = ['피에', '퍼짐', '탔', '납작']


def fake_embed(text, account=None):
    """낱말이 몇 번 나오는지로 만든 좌표. 같은 낱말을 쓴 글끼리 가깝다."""
    return [float(text.count(w)) for w in WORDS] + [0.01]


class SimilarTestBase(TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        env = mock.patch.dict('os.environ', {'CHROMA_DIR': tmp})
        env.start()
        self.addCleanup(env.stop)
        similar.get_index.cache_clear()
        self.addCleanup(similar.get_index.cache_clear)
        patcher = mock.patch('ai.services.similar.embed', side_effect=fake_embed)
        self.embed = patcher.start()
        self.addCleanup(patcher.stop)

        self.me = User.objects.create_user(email='me@test.com', password='pw12345!', nickname='나')
        self.other = User.objects.create_user(email='other@test.com', password='pw12345!', nickname='남')
        self.third = User.objects.create_user(email='third@test.com', password='pw12345!', nickname='셋')
        self.macaron = Menu.objects.create(name='마카롱', category='제과')
        self.cookie = Menu.objects.create(name='쿠키', category='제과')
        self.no_pied = SymptomTag.objects.create(menu=self.macaron, name='피에 없음', description='-')
        self.cracked = SymptomTag.objects.create(menu=self.macaron, name='윗면 갈라짐', description='-')
        self.spread = SymptomTag.objects.create(menu=self.cookie, name='퍼짐', description='-')

    def add(self, user, menu, text, tags, rating=None, is_public=True, no=None):
        page, _ = BakingPage.objects.get_or_create(user=user, menu=menu, defaults={'title': f'{menu.name} 도전'})
        no = no or page.versions.count() + 1
        version = Version.objects.create(page=page, version_no=no, oven_temp=150, bake_minutes=14,
                                         symptom_text=text, rating=rating, is_public=is_public)
        for tag in tags:
            VersionSymptom.objects.create(version=version, tag=tag)
        return Version.objects.select_related('page__menu', 'page__user').prefetch_related('symptoms').get(
            pk=version.pk)

    def keys(self):
        return sorted(similar.get_index().get(include=[])['ids'])


class IndexTests(SimilarTestBase):
    def test_text(self):
        v = self.add(self.me, self.macaron, '피에가 안 생겼어요', [self.no_pied, self.cracked])
        v.additional_info = '가' * 300
        self.assertEqual(similar.version_text(v).split('\n')[:3],
                         ['메뉴: 마카롱', '증상: 피에 없음, 윗면 갈라짐', '설명: 피에가 안 생겼어요'])
        self.assertEqual(len(similar.version_text(v).split('\n')[3]), len('추가: ') + 200)

    def test_public_only(self):
        public = self.add(self.me, self.macaron, '피에 없음', [self.no_pied])
        private = self.add(self.me, self.macaron, '피에 없음', [self.no_pied], is_public=False)
        self.assertEqual(similar.index_version(public), 'indexed')
        self.assertEqual(similar.index_version(private), 'removed')
        self.assertEqual(self.keys(), [f'version::{public.pk}'])
        meta = similar.get_index().get(ids=[f'version::{public.pk}'], include=['metadatas', 'documents'])
        self.assertEqual(meta['metadatas'][0]['symptom_ids'], f',{self.no_pied.pk},')
        self.assertIsNone(meta['documents'][0])  # 글 내용은 벡터DB에 안 둔다

    def test_same_text_is_not_embedded_again(self):
        v = self.add(self.me, self.macaron, '피에 없음', [self.no_pied])
        similar.index_version(v)
        self.assertEqual(similar.index_version(v), 'skipped')
        self.assertEqual(self.embed.call_count, 1)
        v.symptom_text = '피에 없음, 바닥이 탔어요'
        self.assertEqual(similar.index_version(v), 'indexed')
        self.assertEqual(self.embed.call_count, 2)
        self.assertEqual(self.embed.call_args.kwargs['account'], self.me)  # 가계부에 글쓴이로 적힌다


class SearchTests(SimilarTestBase):
    def setUp(self):
        super().setUp()
        self.mine = self.add(self.me, self.macaron, '피에가 안 생기고 납작해요', [self.no_pied])
        self.close = self.add(self.other, self.macaron, '피에 피에 피에가 없어요', [self.no_pied], rating=2)
        self.solved = self.add(self.other, self.macaron, '피에가 안 생기고 납작했는데 해결', [self.no_pied], rating=5)
        self.cracked_only = self.add(self.third, self.macaron, '피에 납작 갈라짐', [self.cracked])
        self.cookie_v = self.add(self.third, self.cookie, '피에 퍼짐', [self.spread])
        for v in [self.mine, self.close, self.solved, self.cracked_only, self.cookie_v]:
            similar.index_version(v)

    def ids(self, results):
        return [vid for vid, _ in results]

    def test_similar_to_version_excludes_self_and_own(self):
        results = similar.similar_to_version(self.mine, menu_id=self.macaron.pk)
        self.assertNotIn(self.mine.pk, self.ids(results))
        self.assertEqual(self.ids(results)[0], self.solved.pk)  # 같은 낱말을 가장 많이 쓴 글
        self.assertTrue(all(0 <= score <= 1 for _, score in results))
        self.assertEqual(self.embed.call_count, 5)  # 저장된 좌표를 다시 써서 임베딩을 더 안 했다

    def test_filters(self):
        self.assertNotIn(self.cookie_v.pk, self.ids(similar.similar_to_version(self.mine, menu_id=self.macaron.pk)))
        by_tag = similar.similar_to_version(self.mine, menu_id=self.macaron.pk, symptom_ids=[self.no_pied.pk])
        self.assertCountEqual(self.ids(by_tag), [self.close.pk, self.solved.pk])
        solved = similar.similar_to_version(self.mine, overcome_only=True)
        # 극복 완료는 페이지 단위: solved(별 5개)와 같은 페이지인 close도 들어가고, 다른 사람 페이지는 빠진다
        self.assertEqual(self.ids(solved), [self.solved.pk, self.close.pk])
        self.assertEqual(len(similar.similar_to_version(self.mine, k=1)), 1)

    def test_overcome_is_page_level_and_live(self):
        Version.objects.filter(pk=self.solved.pk).update(rating=4)  # 별 5개가 사라지면 극복 완료가 아님
        self.assertEqual(similar.similar_to_version(self.mine, overcome_only=True), [])

    def test_db_recheck_hides_private(self):
        Version.objects.filter(pk=self.close.pk).update(is_public=False)  # 신호 없이 바뀌어 색인에 남아 있어도
        self.assertNotIn(self.close.pk, self.ids(similar.similar_to_version(self.mine)))
        self.other.is_active = False
        self.other.save()
        self.assertNotIn(self.solved.pk, self.ids(similar.similar_to_version(self.mine)))

    def test_search_by_text(self):
        results = similar.search_similar('피에 피에', menu_id=self.macaron.pk, exclude_user=self.me.pk, k=2)
        self.assertEqual(self.ids(results), [self.close.pk, self.solved.pk])

    def test_empty_index(self):
        similar.get_index().delete(ids=self.keys())
        self.assertEqual(similar.search_similar('피에'), [])


@override_settings(SIMILAR_INDEX_ENABLED=True, LLM_MOCK='')
class SignalTests(SimilarTestBase):
    def test_save_and_delete_follow(self):
        with self.captureOnCommitCallbacks(execute=True):
            v = self.add(self.me, self.macaron, '피에 없음', [self.no_pied])
        self.assertEqual(self.keys(), [f'version::{v.pk}'])
        meta = similar.get_index().get(ids=[f'version::{v.pk}'], include=['metadatas'])['metadatas'][0]
        self.assertEqual(meta['symptom_ids'], f',{self.no_pied.pk},')  # 커밋 뒤라 태그까지 붙은 글로 색인
        with self.captureOnCommitCallbacks(execute=True):
            v.delete()
        self.assertEqual(self.keys(), [])

    def test_visibility_api_removes_and_restores(self):
        with self.captureOnCommitCallbacks(execute=True):
            v = self.add(self.me, self.macaron, '피에 없음', [self.no_pied])
        client = APIClient()
        client.force_authenticate(self.me)
        url = reverse('bakings:version-visibility', args=[v.pk])
        updated_at = Version.objects.get(pk=v.pk).updated_at
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(client.patch(url, {'isPublic': False}, format='json').status_code, 200)
        self.assertEqual(self.keys(), [])
        self.assertEqual(Version.objects.get(pk=v.pk).updated_at, updated_at)  # 수정일은 그대로
        with self.captureOnCommitCallbacks(execute=True):
            client.patch(url, {'isPublic': True}, format='json')
        self.assertEqual(self.keys(), [f'version::{v.pk}'])

    def test_failure_never_breaks_saving(self):
        self.embed.side_effect = LLMError('GMS 키 없음')
        with self.assertLogs('ai.signals', 'WARNING'), self.captureOnCommitCallbacks(execute=True):
            v = self.add(self.me, self.macaron, '피에 없음', [self.no_pied])
        self.assertTrue(Version.objects.filter(pk=v.pk).exists())

    @override_settings(SIMILAR_INDEX_ENABLED=False)
    def test_off_switch(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.add(self.me, self.macaron, '피에 없음', [self.no_pied])
        self.embed.assert_not_called()

    @override_settings(LLM_MOCK='result')
    def test_mock_mode_skips(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.add(self.me, self.macaron, '피에 없음', [self.no_pied])
        self.embed.assert_not_called()


class CommandTests(SimilarTestBase):
    def run_command(self, *args):
        out = io.StringIO()
        call_command('index_versions', *args, stdout=out)
        return out.getvalue()

    def test_dry_run_calls_nothing(self):
        self.add(self.me, self.macaron, '피에 없음', [self.no_pied])
        self.add(self.me, self.macaron, '비공개', [self.no_pied], is_public=False)
        out = self.run_command('--dry-run')
        self.assertIn('공개 버전 1개', out)
        text = similar.version_text(Version.objects.get(symptom_text='피에 없음'))
        self.assertIn(f'예상 토큰 약 {round(len(text) * 1.3):,}', out)  # 글자 수 × 1.3
        self.embed.assert_not_called()

    def test_index_then_skip_and_clean(self):
        a = self.add(self.me, self.macaron, '피에 없음', [self.no_pied])
        b = self.add(self.other, self.macaron, '피에 탔어요', [self.no_pied])
        self.assertIn('새로 넣음 2개, 그대로 0개, 뺌 0개', self.run_command())
        Version.objects.filter(pk=b.pk).update(is_public=False)
        self.assertIn('새로 넣음 0개, 그대로 1개, 뺌 1개', self.run_command())
        self.assertEqual(self.keys(), [f'version::{a.pk}'])
