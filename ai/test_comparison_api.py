"""비교 분석 API 테스트 (OVENOTE-158, API 명세 8-2).

GMS는 부르지 않는다: ai.services.llm.chat_json을 가짜로 바꾸거나 LLM_MOCK을 쓴다.
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionSymptom
from config.test_security import rates

from .models import AIComparison, LlmUsage
from .services.llm import LLMError

User = get_user_model()
CHAT_JSON = 'ai.services.llm.chat_json'
USAGE = {'model': 'gpt-4o-mini', 'input_tokens': 900, 'output_tokens': 120}
ANSWER = {
    'effective_changes': ['ver1→ver2 건조 20→40분: 피에 없음 해소, 별점 2→4'],
    'ineffective_changes': [],
    'next_suggestion': ['오븐 150→145℃로 윗면 갈변 줄이기', '건조 시간은 그대로'],
}


def url(page_id):
    return reverse('ai:page-comparison', args=[page_id])


def visibility_url(page_id):
    return reverse('ai:page-comparison-visibility', args=[page_id])


@override_settings(LLM_MOCK='')
class ComparisonApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='b@example.com', password='pw', nickname='유정')
        menu = Menu.objects.create(name='마카롱', category='제과')
        self.tag = SymptomTag.objects.create(menu=menu, name='피에 없음', description='프릴이 안 생김')
        self.page = BakingPage.objects.create(user=self.user, menu=menu, title='마카롱 연습')
        self.v1 = self.add(rating=2, symptom=True)
        self.v2 = self.add(rating=4, rest_minutes=40)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def add(self, is_public=True, symptom=False, **fields):
        no = max(self.page.versions.values_list('version_no', flat=True), default=0) + 1
        fields = {'oven_temp': 150, 'bake_minutes': 14, 'rest_type': '건조', 'rest_minutes': 20, **fields}
        version = Version.objects.create(page=self.page, version_no=no, is_public=is_public, **fields)
        if symptom:
            VersionSymptom.objects.create(version=version, tag=self.tag)
        return version

    def post(self, body=None, answer=ANSWER):
        with mock.patch(CHAT_JSON, return_value=(answer, USAGE)) as chat:
            res = self.client.post(url(self.page.pk), body or {}, format='json')
        return res, chat

    def as_user(self, user):
        client = APIClient()
        if user:
            client.force_authenticate(user)
        return client

    # ---- POST ----

    def test_compares_all_versions_and_saves(self):
        res, chat = self.post()
        self.assertEqual(res.status_code, 201)
        chat.assert_called_once()
        self.assertEqual(chat.call_args.kwargs['feature'], 'comparison')
        body = res.json()
        self.assertEqual(body['pageId'], self.page.pk)
        self.assertEqual(body['versionIds'], [self.v1.pk, self.v2.pk])
        self.assertEqual(body['coveredVersionCount'], 2)
        self.assertFalse(body['canRecompare'])
        self.assertEqual(body['effectiveChanges'], ANSWER['effective_changes'])
        self.assertEqual(body['nextSuggestion'], ANSWER['next_suggestion'])
        self.assertTrue(body['isPublic'])  # 전부 공개 버전이면 생략 시 공개
        self.assertEqual((body['model'], body['promptVersion']), ('gpt-4o-mini', 'comparison-v2'))
        self.assertEqual(AIComparison.objects.get(page=self.page).covered_version_count, 2)

    def test_not_enough_versions(self):
        self.v2.delete()
        res, chat = self.post()
        self.assertEqual((res.status_code, res.json()['code']), (400, 'NOT_ENOUGH_VERSIONS'))
        chat.assert_not_called()

    def test_private_version_needs_visibility_choice(self):
        self.add(is_public=False)
        res, chat = self.post()
        self.assertEqual((res.status_code, res.json()['code']), (400, 'VISIBILITY_REQUIRED'))
        chat.assert_not_called()

        res, _ = self.post({'isPublic': False})
        self.assertEqual(res.status_code, 201)
        self.assertFalse(res.json()['isPublic'])
        self.assertEqual(res.json()['coveredVersionCount'], 3)  # 비공개 버전도 비교에 들어간다

    def test_up_to_date_returns_existing(self):
        self.post()
        res, chat = self.post()
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['code'], 'COMPARISON_UP_TO_DATE')
        self.assertEqual(res.json()['comparison']['versionIds'], [self.v1.pk, self.v2.pk])
        chat.assert_not_called()

    def test_new_version_allows_recompare_and_overwrites(self):
        first, _ = self.post()
        v3 = self.add(rating=5)
        res = self.client.get(url(self.page.pk))
        self.assertTrue(res.json()['canRecompare'])

        res, chat = self.post(answer={**ANSWER, 'effective_changes': ['ver2→ver3 극복']})
        self.assertEqual(res.status_code, 201)
        chat.assert_called_once()
        self.assertEqual(res.json()['versionIds'], [self.v1.pk, self.v2.pk, v3.pk])
        self.assertEqual(res.json()['effectiveChanges'], ['ver2→ver3 극복'])
        self.assertFalse(res.json()['canRecompare'])
        self.assertEqual(res.json()['comparisonId'], first.json()['comparisonId'])  # 덮어쓴다
        self.assertEqual(AIComparison.objects.count(), 1)

    def test_swapped_version_counts_as_new(self):
        """하나 지우고 하나 추가해 개수가 같아도 다시 비교할 수 있다 (ERD 12: 개수 대신 집합)."""
        self.add(rating=3)
        self.post()
        self.v2.delete()
        self.add(rating=5)
        res, chat = self.post()
        self.assertEqual(res.status_code, 201)
        chat.assert_called_once()

    def test_llm_retries_once_then_502(self):
        with mock.patch(CHAT_JSON, side_effect=[LLMError('timeout'), (ANSWER, USAGE)]) as chat:
            res = self.client.post(url(self.page.pk), {}, format='json')
        self.assertEqual((res.status_code, chat.call_count), (201, 2))

        AIComparison.objects.all().delete()
        with mock.patch(CHAT_JSON, return_value=({'effective_changes': 'x'}, USAGE)) as chat:
            res = self.client.post(url(self.page.pk), {}, format='json')
        self.assertEqual((res.status_code, res.json()['code'], chat.call_count), (502, 'LLM_ERROR', 2))
        self.assertFalse(AIComparison.objects.exists())

    def test_in_progress_lock(self):
        cache.add(f'ai-comparison:{self.page.pk}', 1, 60)
        res, chat = self.post()
        self.assertEqual((res.status_code, res.json()['code']), (409, 'ANALYSIS_IN_PROGRESS'))
        chat.assert_not_called()

    def test_only_owner_can_request(self):
        res = self.as_user(self.other).post(url(self.page.pk), {}, format='json')
        self.assertEqual((res.status_code, res.json()['code']), (403, 'NOT_PAGE_OWNER'))
        self.assertEqual(self.as_user(None).post(url(self.page.pk), {}, format='json').status_code, 401)
        self.assertEqual(self.client.post(url(999), {}, format='json').status_code, 404)

    def test_bad_is_public(self):
        res, _ = self.post({'isPublic': 'maybe'})
        self.assertEqual(res.status_code, 400)
        self.assertIn('isPublic', res.json())

    @rates(ai_analysis='1/min')
    def test_throttled(self):
        self.post()
        res, _ = self.post()
        self.assertEqual(res.status_code, 429)

    # ---- GET ----

    def test_get_visibility_rules(self):
        self.assertEqual(self.client.get(url(self.page.pk)).json()['code'], 'COMPARISON_NOT_FOUND')
        self.post()
        for user in [self.user, self.other, None]:
            res = self.as_user(user).get(url(self.page.pk))
            self.assertEqual(res.status_code, 200)
            self.assertFalse(res.json()['canRecompare'])

        AIComparison.objects.update(is_public=False)
        self.assertEqual(self.client.get(url(self.page.pk)).status_code, 200)  # 주인은 비공개도 본다
        for user in [self.other, None]:
            res = self.as_user(user).get(url(self.page.pk))
            self.assertEqual((res.status_code, res.json()['code']), (404, 'COMPARISON_NOT_FOUND'))

    def test_others_never_see_can_recompare(self):
        self.post()
        self.add(is_public=False)
        self.assertTrue(self.client.get(url(self.page.pk)).json()['canRecompare'])
        self.assertFalse(self.as_user(self.other).get(url(self.page.pk)).json()['canRecompare'])

    def test_hidden_page_is_404(self):
        self.post()
        Version.objects.update(is_public=False)
        res = self.as_user(self.other).get(url(self.page.pk))
        self.assertEqual((res.status_code, res.json()['code']), (404, 'PAGE_NOT_FOUND'))

    def test_page_detail_includes_comparison(self):
        detail = reverse('bakings:page-detail', args=[self.page.pk])
        self.assertIsNone(self.client.get(detail).json()['comparison'])
        self.post()
        self.assertEqual(self.as_user(self.other).get(detail).json()['comparison']['pageId'], self.page.pk)
        AIComparison.objects.update(is_public=False)
        self.assertIsNone(self.as_user(self.other).get(detail).json()['comparison'])
        self.assertIsNotNone(self.client.get(detail).json()['comparison'])

    # ---- PATCH visibility ----

    def test_change_visibility(self):
        self.assertEqual(self.client.patch(visibility_url(self.page.pk), {'isPublic': False},
                                           format='json').json()['code'], 'COMPARISON_NOT_FOUND')
        self.post()
        res = self.client.patch(visibility_url(self.page.pk), {'isPublic': False}, format='json')
        self.assertEqual((res.status_code, res.json()), (200, {'isPublic': False}))
        self.assertFalse(AIComparison.objects.get().is_public)

        self.assertEqual(self.client.patch(visibility_url(self.page.pk), {}, format='json').status_code, 400)
        res = self.as_user(self.other).patch(visibility_url(self.page.pk), {'isPublic': True}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertFalse(AIComparison.objects.get().is_public)


@override_settings(LLM_MOCK='result')
class ComparisonMockTests(TestCase):
    """LLM_MOCK: GMS를 부르지 않고, 실제로 바뀐 점으로 테스트 문장을 만든다."""

    def test_mock_uses_real_changes_and_costs_nothing(self):
        user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        menu = Menu.objects.create(name='쿠키', category='제과')
        page = BakingPage.objects.create(user=user, menu=menu, title='쿠키')
        for no, (minutes, rating) in enumerate([(12, 2), (10, 4), (9, 3)], start=1):
            Version.objects.create(page=page, version_no=no, oven_temp=170, bake_minutes=minutes, rating=rating)
        client = APIClient()
        client.force_authenticate(user)
        with mock.patch(CHAT_JSON) as chat:
            res = client.post(url(page.pk), {}, format='json')
        chat.assert_not_called()
        self.assertEqual(res.status_code, 201)
        body = res.json()
        self.assertEqual(body['model'], 'mock')
        self.assertEqual(body['effectiveChanges'], ['[테스트 응답] ver1→ver2 굽기 시간 12→10분: 좋아짐'])
        self.assertEqual(body['ineffectiveChanges'], ['[테스트 응답] ver2→ver3 굽기 시간 10→9분: 나빠짐'])
        self.assertFalse(LlmUsage.objects.exists())
