"""'나도 같은 실패' 검색 API 테스트 (OVENOTE-156, API 명세 11장).

GMS는 부르지 않는다: ai.test_similar의 가짜 임베딩(낱말 수 좌표) + 테스트마다 새 임시 벡터DB.
기본 설정(SIMILAR_INDEX_ENABLED 꺼짐)에서는 글자 비교로, 켜면 임베딩 책장으로 찾는다.
"""
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from ai.services import similar
from ai.services.llm import LLMError
from ai.test_similar import SimilarTestBase
from config.test_security import rates


class SimilarApiBase(SimilarTestBase):
    def setUp(self):
        super().setUp()
        cache.clear()  # 요청 제한(throttle) 기록을 테스트마다 비운다
        self.addCleanup(cache.clear)
        self.client = APIClient()
        self.mine = self.add(self.me, self.macaron, '피에가 안 생기고 납작해요', [self.no_pied])
        self.close = self.add(self.other, self.macaron, '피에가 안 생겨서 납작했어요', [self.no_pied], rating=2)
        self.solved = self.add(self.other, self.macaron, '피에가 안 생기고 납작했는데 해결', [self.no_pied], rating=5)
        self.cracked_only = self.add(self.third, self.macaron, '윗면이 갈라지고 납작', [self.cracked])
        self.hidden = self.add(self.third, self.macaron, '피에가 안 생기고 납작해요', [self.no_pied],
                               is_public=False)
        self.cookie_v = self.add(self.third, self.cookie, '피에가 안 생기고 퍼짐', [self.spread])

    def search(self, **params):
        return self.client.get(reverse('community:similar-failures'), params)

    def similar_to(self, version, body=None, **params):
        url = reverse('community:version-similar', args=[version.pk])
        if params:
            url += '?' + '&'.join(f'{k}={v}' for k, v in params.items())
        return self.client.post(url, body or {}, format='json')

    @staticmethod
    def ids(res):
        return [item['versionId'] for item in res.data['items']]

    def other_page(self, ids):
        """close와 solved는 같은 페이지(남의 마카롱 도전)라 둘 중 하나만 나와야 한다."""
        found = [i for i in ids if i in (self.close.pk, self.solved.pk)]
        self.assertEqual(len(found), 1, '같은 페이지는 가장 비슷한 버전 1개만')
        return found[0]


class TextFallbackTests(SimilarApiBase):
    """색인이 꺼진 기본 설정: 글자 비교로 대신하고 임베딩은 부르지 않는다."""

    def test_search_returns_feed_cards_with_similarity(self):
        res = self.search(q='피에가 안 생겨요', menuId=self.macaron.pk)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['method'], 'text')
        ids = self.ids(res)
        shown = self.other_page(ids)
        self.assertNotIn(self.hidden.pk, ids)        # 비공개 글은 안 나온다
        self.assertNotIn(self.cookie_v.pk, ids)      # 메뉴 필터
        self.assertNotIn(self.cracked_only.pk, ids)  # 검색어와 겹치는 글자가 적다
        item = next(i for i in res.data['items'] if i['versionId'] == shown)
        self.assertEqual(item['solvedInVersionId'], self.solved.pk)  # 그 페이지에서 극복한 버전
        self.assertTrue(item['overcomeBadge'])
        self.assertGreater(item['similarity'], 0)
        self.assertEqual(item['author']['nickname'], '남')
        scores = [i['similarity'] for i in res.data['items']]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.embed.assert_not_called()

    def test_anonymous_sees_all_logged_in_excludes_own(self):
        self.assertIn(self.mine.pk, self.ids(self.search(q='피에가 안 생기고 납작')))
        self.client.force_authenticate(self.me)
        self.assertNotIn(self.mine.pk, self.ids(self.search(q='피에가 안 생기고 납작')))

    def test_symptom_and_overcome_filters(self):
        res = self.search(q='납작', symptomIds=str(self.cracked.pk))
        self.assertEqual(self.ids(res), [self.cracked_only.pk])
        res = self.search(q='피에가 안 생기고 납작', overcomeOnly='true')
        ids = self.ids(res)
        self.assertEqual(ids, [self.other_page(ids)])  # 별 5개가 있는 페이지의 글만

    def test_query_is_required_and_limited(self):
        self.assertEqual(self.search().status_code, 400)
        self.assertEqual(self.search(q='   ').status_code, 400)
        self.assertEqual(self.search(q='가' * 101).status_code, 400)
        self.assertEqual(self.search(q='피에', symptomIds='a,b').status_code, 400)

    def test_pagination_keeps_rank_order(self):
        full = self.ids(self.search(q='피에가 안 생기고 납작'))
        self.assertGreaterEqual(len(full), 3)
        res = self.search(q='피에가 안 생기고 납작', size=1, page=2)
        self.assertEqual(self.ids(res), [full[1]])
        self.assertEqual(res.data['total'], len(full))

    def test_similar_to_my_version_same_menu_without_my_posts(self):
        self.client.force_authenticate(self.me)
        res = self.similar_to(self.mine)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['method'], 'text')
        ids = self.ids(res)
        self.other_page(ids)
        self.assertNotIn(self.mine.pk, ids)
        self.assertNotIn(self.hidden.pk, ids)
        self.assertNotIn(self.cookie_v.pk, ids)  # 마카롱 기록이면 마카롱 글만
        self.embed.assert_not_called()

    def test_similar_to_my_version_overcome_only(self):
        self.client.force_authenticate(self.me)
        res = self.similar_to(self.mine, {'overcomeOnly': True})
        self.assertNotIn(self.cracked_only.pk, self.ids(res))
        self.assertTrue(all(i['overcomeBadge'] for i in res.data['items']))

    def test_similar_to_needs_login_and_own_version(self):
        self.assertEqual(self.similar_to(self.mine).status_code, 401)
        self.client.force_authenticate(self.me)
        res = self.similar_to(self.close)  # 남의 글
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data['code'], 'VERSION_NOT_FOUND')

    def test_private_own_version_can_search(self):
        mine_private = self.add(self.me, self.macaron, '피에가 안 생기고 납작해요', [self.no_pied], is_public=False)
        self.client.force_authenticate(self.me)
        res = self.similar_to(mine_private)
        self.assertEqual(res.status_code, 200)
        self.other_page(self.ids(res))

    def test_one_version_per_page_keeps_the_most_similar(self):
        third_close = self.add(self.third, self.macaron, '피에가 안 생기고 납작해요 피에가 안 생겨요', [self.no_pied])
        res = self.search(q='피에가 안 생기고 납작해요', menuId=self.macaron.pk)
        ids = self.ids(res)
        pages = [i['pageId'] for i in res.data['items']]
        self.assertEqual(len(pages), len(set(pages)))
        self.assertIn(third_close.pk, ids)  # 셋의 마카롱 페이지에서는 더 비슷한 이 글이 대표
        self.assertNotIn(self.cracked_only.pk, ids)


@override_settings(SIMILAR_INDEX_ENABLED=True, LLM_MOCK='')
class MeaningSearchTests(SimilarApiBase):
    """색인이 켜져 있으면 임베딩 책장(뜻)으로 찾는다."""

    def setUp(self):
        super().setUp()
        for v in [self.mine, self.close, self.solved, self.cracked_only, self.hidden, self.cookie_v]:
            similar.index_version(v)
        self.embed.reset_mock()

    def test_search_uses_index_and_records_account(self):
        self.client.force_authenticate(self.third)
        res = self.search(q='피에 피에', menuId=self.macaron.pk)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['method'], 'meaning')
        ids = self.ids(res)
        self.assertEqual(ids[0], self.other_page(ids))  # '피에'가 나온 남의 마카롱 글
        self.assertNotIn(self.hidden.pk, ids)
        self.assertNotIn(self.cookie_v.pk, ids)
        self.assertNotIn(self.cracked_only.pk, ids)  # 셋 자신의 글
        self.assertEqual(self.embed.call_count, 1)    # 검색어만 임베딩
        self.assertEqual(self.embed.call_args.kwargs['account'], self.third)

    def test_my_indexed_version_reuses_stored_vector(self):
        self.client.force_authenticate(self.me)
        res = self.similar_to(self.mine)
        self.assertEqual(res.data['method'], 'meaning')
        self.other_page(self.ids(res))
        self.assertNotIn(self.mine.pk, self.ids(res))
        self.embed.assert_not_called()  # 저장된 좌표를 다시 써서 크레딧을 안 쓴다

    def test_embedding_failure_falls_back_to_text(self):
        self.embed.side_effect = LLMError('GMS 키 없음')
        with self.assertLogs('ai.similar_failures', 'WARNING'):
            res = self.search(q='피에가 안 생겨요', menuId=self.macaron.pk)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['method'], 'text')
        self.other_page(self.ids(res))


class ThrottleTests(SimilarApiBase):
    @rates(similar_search='2/min')
    def test_search_is_rate_limited(self):
        codes = [self.search(q='피에').status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])
