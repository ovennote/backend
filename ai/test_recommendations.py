"""같은 실패를 극복한 글 추천 테스트 (OVENOTE-119). LLM은 부르지 않는다."""
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionSymptom

from .models import AIAnalysis
from .recommendations import find_recommendations, hydrate_recommendations

User = get_user_model()


class RecommendationTestBase(TestCase):
    def setUp(self):
        cache.clear()
        self.me = User.objects.create_user(email='me@example.com', password='pw', nickname='도연')
        self.menu = Menu.objects.create(name='마카롱', category='제과')
        self.other_menu = Menu.objects.create(name='마들렌', category='제과')
        self.no_feet = SymptomTag.objects.create(menu=self.menu, name='피에 없음', description='-')
        self.cracked = SymptomTag.objects.create(menu=self.menu, name='윗면 갈라짐', description='-')
        self.hollow = SymptomTag.objects.create(menu=self.menu, name='속이 빔', description='-')
        self.my_page = BakingPage.objects.create(user=self.me, menu=self.menu, title='내 마카롱')
        self.mine = self.version(self.my_page, [self.no_feet, self.cracked], '피에가 안 생기고 윗면이 갈라졌어요')

    def version(self, page, tags, text='증상', rating=None, is_public=True):
        v = Version.objects.create(
            page=page, version_no=page.versions.count() + 1, oven_temp=150, bake_minutes=14,
            symptom_text=text, rating=rating, is_public=is_public,
        )
        for tag in tags:
            VersionSymptom.objects.create(version=v, tag=tag)
        return v

    def overcome_page(self, nickname, tags, text='증상', menu=None, solved=True, solved_public=True):
        """실패 버전 1개 + (solved면) 별 5개 버전 1개가 있는 남의 페이지"""
        user = User.objects.create_user(email=f'{nickname}@example.com', password='pw', nickname=nickname)
        page = BakingPage.objects.create(user=user, menu=menu or self.menu, title=f'{nickname}의 마카롱')
        failed = self.version(page, tags, text, rating=2)
        win = self.version(page, [], '성공', rating=5, is_public=solved_public) if solved else None
        return page, failed, win


class FindRecommendationsTests(RecommendationTestBase):
    def test_ranks_by_tag_overlap_then_text(self):
        _, same_both, _ = self.overcome_page('a', [self.no_feet, self.cracked], '피에가 안 생기고 윗면이 갈라짐')
        _, one_tag, _ = self.overcome_page('b', [self.no_feet], '피에가 안 생겼어요')
        _, one_tag_far, _ = self.overcome_page('c', [self.no_feet, self.hollow], '전혀 다른 설명')
        recs = find_recommendations(self.mine)
        self.assertEqual([r['versionId'] for r in recs], [same_both.id, one_tag.id, one_tag_far.id])
        self.assertGreater(recs[0]['similarity'], recs[1]['similarity'])
        self.assertTrue(all(0 <= r['similarity'] <= 1 for r in recs))

    def test_only_overcome_public_others_same_menu_overlapping(self):
        self.overcome_page('notsolved', [self.no_feet], solved=False)          # 극복 안 함
        self.overcome_page('privatewin', [self.no_feet], solved_public=False)  # 별 5개가 비공개
        self.overcome_page('othermenu', [], menu=self.other_menu)              # 다른 메뉴
        self.overcome_page('nooverlap', [self.hollow])                         # 겹치는 증상 없음
        page, failed, _ = self.overcome_page('privatefail', [self.no_feet])
        failed.is_public = False
        failed.save()                                                          # 비공개 실패 글
        self.version(self.my_page, [self.no_feet], rating=5)                    # 내 페이지는 제외
        self.assertEqual(find_recommendations(self.mine), [])

    def test_one_per_page_and_at_most_three(self):
        page, first, _ = self.overcome_page('a', [self.no_feet])
        better = self.version(page, [self.no_feet, self.cracked], '피에가 안 생기고 윗면이 갈라졌어요')
        for name in ('b', 'c', 'd'):
            self.overcome_page(name, [self.no_feet])
        recs = find_recommendations(self.mine)
        self.assertEqual(len(recs), 3)
        self.assertEqual(recs[0]['versionId'], better.id)
        self.assertNotIn(first.id, [r['versionId'] for r in recs])

    def test_no_symptoms_no_recommendations(self):
        self.overcome_page('a', [self.no_feet])
        plain = self.version(self.my_page, [])
        self.assertEqual(find_recommendations(plain), [])


SIMILAR = 'ai.services.similar.similar_to_version'


class MeaningSimilarityTests(RecommendationTestBase):
    """OVENOTE-118: 글 비교를 임베딩(뜻) 검색으로. 진짜 임베딩·벡터DB 대신 similar_to_version을 가짜로 바꾼다."""

    def setUp(self):
        super().setUp()
        # 내 글과 태그는 똑같이 1개 겹치고, 글만 다른 두 극복 글
        self.mine.symptom_text = '꼬끄가 안 부풀었어요'
        self.mine.save()
        _, self.same_words, _ = self.overcome_page('words', [self.no_feet], '꼬끄가 안 구워졌어요')   # 글자는 많이 겹침
        _, self.same_meaning, _ = self.overcome_page('meaning', [self.no_feet], '마카롱이 납작해요')  # 글자는 안 겹침

    @override_settings(SIMILAR_INDEX_ENABLED=True, LLM_MOCK='')
    def test_meaning_close_post_ranks_first(self):
        sims = [(self.same_meaning.id, 0.91), (self.same_words.id, 0.40)]
        with mock.patch(SIMILAR, return_value=sims) as fake:
            recs = find_recommendations(self.mine)
        self.assertEqual([r['versionId'] for r in recs], [self.same_meaning.id, self.same_words.id])
        kwargs = fake.call_args.kwargs
        self.assertEqual((kwargs['menu_id'], kwargs['overcome_only']), (self.menu.id, True))
        self.assertEqual(set(kwargs['symptom_ids']), {self.no_feet.id, self.cracked.id})

    @override_settings(SIMILAR_INDEX_ENABLED=True, LLM_MOCK='')
    def test_search_error_falls_back_to_letters(self):
        with mock.patch(SIMILAR, side_effect=RuntimeError('벡터DB 없음')):
            recs = find_recommendations(self.mine)
        # 글자 비교로 돌아가서, 글자가 겹치는 글이 먼저 나온다
        self.assertEqual([r['versionId'] for r in recs], [self.same_words.id, self.same_meaning.id])

    @override_settings(SIMILAR_INDEX_ENABLED=False)
    def test_index_off_does_not_search(self):
        with mock.patch(SIMILAR) as fake:
            recs = find_recommendations(self.mine)
        fake.assert_not_called()
        self.assertEqual([r['versionId'] for r in recs], [self.same_words.id, self.same_meaning.id])


class HydrateRecommendationsTests(RecommendationTestBase):
    def test_card_fields_and_solved_version(self):
        page, failed, win = self.overcome_page('유정', [self.no_feet, self.cracked])
        items = hydrate_recommendations([{'versionId': failed.id, 'similarity': 0.8}])
        self.assertEqual(items, [{
            'versionId': failed.id, 'versionNo': 1, 'pageId': page.id, 'pageTitle': '유정의 마카롱',
            'authorNickname': '유정', 'menuName': '마카롱', 'symptoms': ['피에 없음', '윗면 갈라짐'],
            'similarity': 0.8, 'solvedInVersionId': win.id,
        }])

    def test_drops_posts_that_are_no_longer_visible_or_overcome(self):
        _, private_later, _ = self.overcome_page('a', [self.no_feet])
        _, unsolved_later, win_b = self.overcome_page('b', [self.no_feet])
        _, deleted_later, _ = self.overcome_page('c', [self.no_feet])
        page_d, left_user, _ = self.overcome_page('d', [self.no_feet])
        _, kept, _ = self.overcome_page('e', [self.no_feet])
        snapshot = [{'versionId': v.id, 'similarity': 0.5}
                    for v in (private_later, unsolved_later, deleted_later, left_user, kept)]

        private_later.is_public = False
        private_later.save()
        win_b.rating = 4
        win_b.save()
        deleted_later.delete()
        page_d.user.is_active = False  # 탈퇴
        page_d.user.save()

        self.assertEqual([i['versionId'] for i in hydrate_recommendations(snapshot)], [kept.id])

    def test_bad_snapshot_is_ignored(self):
        self.assertEqual(hydrate_recommendations(None), [])
        self.assertEqual(hydrate_recommendations([{'versionId': 'x'}, 3, {}]), [])


@override_settings(LLM_MOCK='result')
class AnalysisRecommendationApiTests(RecommendationTestBase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(self.me)
        self.url = reverse('ai:version-analysis', args=[self.mine.id])

    def test_saved_with_analysis_and_refreshed_on_read(self):
        _, failed, win = self.overcome_page('유정', [self.no_feet])
        res = self.client.post(self.url)
        self.assertEqual(res.status_code, 201)
        recs = res.json()['recommendations']
        self.assertEqual([(r['versionId'], r['solvedInVersionId']) for r in recs], [(failed.id, win.id)])
        self.assertEqual(AIAnalysis.objects.get().recommendations[0]['versionId'], failed.id)

        # 추천된 글이 비공개가 되면 다음 조회부터 빠진다(스냅샷은 그대로)
        failed.is_public = False
        failed.save()
        self.assertEqual(self.client.get(self.url).json()['recommendations'], [])
        self.assertEqual(len(AIAnalysis.objects.get().recommendations), 1)

    def test_recommendation_error_does_not_block_analysis(self):
        with mock.patch('ai.recommendations.find_recommendations', side_effect=RuntimeError('boom')), \
                self.assertLogs('ai.recommendations', 'ERROR'):
            res = self.client.post(self.url)
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()['recommendations'], [])
