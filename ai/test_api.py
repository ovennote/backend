"""분석 요청·저장 API 테스트 (OVENOTE-90).

LLM(GMS)은 부르지 않는다: ai.runner.call_analysis_service를 가짜로 바꾸거나 LLM_MOCK을 쓴다.
OVENOTE-88 서비스 테스트(ai/tests.py)와 파일을 나눠 두었다.
"""
import shutil
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionPhoto, VersionSymptom

from .models import AIAnalysis
from .runner import AnalysisFailed, normalize

User = get_user_model()
SERVICE = 'ai.runner.call_analysis_service'


def analysis_url(version_id):
    return reverse('ai:version-analysis', args=[version_id])


def answers_url(version_id):
    return reverse('ai:version-analysis-answers', args=[version_id])


def result(**extra):
    return {
        'type': 'result', 'cause': '건조가 짧아 표면 막이 안 생김',
        'improvements': ['건조 30분 → 50분'], 'sources': ['마카롱은 건조 후 굽는다 ' * 5],
        'model': 'gpt-4o-mini', 'prompt_version': 'analysis-v1',
        'usage': {'model': 'gpt-4o-mini', 'input_tokens': 1200, 'output_tokens': 80},
        **extra,
    }


def question(text='머랭을 얼마나 쳤나요?'):
    return {'type': 'question', 'question': text, 'sources': [], 'model': 'gpt-4o-mini',
            'prompt_version': 'analysis-v1', 'usage': {}}


class NormalizeTests(SimpleTestCase):
    def test_question_string_becomes_list(self):
        self.assertEqual(normalize(question(' 몇 분? '))['questions'], ['몇 분?'])

    def test_questions_list_is_capped(self):
        out = normalize({'type': 'question', 'questions': ['a', ' ', 'b', 'c', 'd']})
        self.assertEqual(out['questions'], ['a', 'b', 'c'])

    def test_result_keeps_two_improvements_and_usage(self):
        out = normalize(result(improvements=['1', '2', '3'], isGuess=True))
        self.assertEqual(out['improvements'], ['1', '2'])
        self.assertTrue(out['is_guess'])
        self.assertEqual((out['input_tokens'], out['output_tokens']), (1200, 80))

    def test_bad_shapes_fail(self):
        for raw in [{'type': 'result', 'cause': ' '}, {'type': 'question'}, {'type': 'x'}]:
            with self.assertRaises(AnalysisFailed):
                normalize(raw)


@override_settings(LLM_MOCK='')
class AnalysisApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='b@example.com', password='pw', nickname='유정')
        menu = Menu.objects.create(name='마카롱', category='제과')
        self.tag = SymptomTag.objects.create(menu=menu, name='피에 없음', description='프릴이 안 생김')
        self.page = BakingPage.objects.create(user=self.user, menu=menu, title='마카롱 연습')
        self.version = self.make_version()
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def make_version(self, is_public=True, symptom=True, text='피에가 안 생겼어요'):
        no = self.page.versions.count() + 1
        version = Version.objects.create(
            page=self.page, version_no=no, oven_temp=150, bake_minutes=14, symptom_text=text,
            is_public=is_public,
        )
        if symptom:
            VersionSymptom.objects.create(version=version, tag=self.tag)
        return version

    # ---- POST /analysis/ ----

    def test_result_is_saved_and_returned(self):
        with mock.patch(SERVICE, return_value=result()) as service:
            res = self.client.post(analysis_url(self.version.pk))
        self.assertEqual(res.status_code, 201)
        service.assert_called_once()
        body = res.json()
        self.assertEqual(body['type'], 'result')
        self.assertEqual(body['versionId'], self.version.pk)
        self.assertEqual(body['improvements'], ['건조 30분 → 50분'])
        # OVENOTE-170: 원인 + 다음 시도 한 문단
        self.assertEqual(
            body['summary'],
            '건조가 짧아 표면 막이 안 생김. 다음번에는 ‘건조 30분 → 50분’, 이렇게 바꿔서 해 보는 걸 추천드려요!',
        )
        self.assertFalse(body['isGuess'])
        self.assertEqual(body['sources'][0]['id'], 'R1')
        self.assertTrue(body['sources'][0]['title'].endswith('…'))
        self.assertEqual(body['recommendations'], [])
        self.assertEqual(body['promptVersion'], 'analysis-v1')
        saved = AIAnalysis.objects.get(version=self.version)
        self.assertEqual((saved.input_tokens, saved.output_tokens), (1200, 80))

    def test_question_is_not_saved(self):
        with mock.patch(SERVICE, return_value=question()):
            res = self.client.post(analysis_url(self.version.pk))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {'type': 'question', 'questions': ['머랭을 얼마나 쳤나요?']})
        self.assertFalse(AIAnalysis.objects.exists())

    def test_same_content_returns_409_with_existing_result(self):
        with mock.patch(SERVICE, return_value=result()):
            self.client.post(analysis_url(self.version.pk))
        with mock.patch(SERVICE) as service:
            res = self.client.post(analysis_url(self.version.pk))
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['code'], 'ANALYSIS_ALREADY_EXISTS')
        self.assertEqual(res.json()['analysis']['cause'], '건조가 짧아 표면 막이 안 생김')
        service.assert_not_called()

    def test_edit_makes_stale_and_allows_reanalysis(self):
        with mock.patch(SERVICE, return_value=result()):
            self.client.post(analysis_url(self.version.pk))
        detail = self.client.get(reverse('bakings:version-detail', args=[self.version.pk])).json()
        self.assertFalse(detail['analysisStale'])
        self.assertEqual(detail['analysis']['cause'], '건조가 짧아 표면 막이 안 생김')

        self.version.oven_temp = 140
        self.version.save()
        detail = self.client.get(reverse('bakings:version-detail', args=[self.version.pk])).json()
        self.assertTrue(detail['analysisStale'])

        with mock.patch(SERVICE, return_value=result(cause='온도가 높음')):
            res = self.client.post(analysis_url(self.version.pk))
        self.assertEqual(res.status_code, 201)
        self.assertEqual(AIAnalysis.objects.get().cause, '온도가 높음')
        detail = self.client.get(reverse('bakings:version-detail', args=[self.version.pk])).json()
        self.assertFalse(detail['analysisStale'])

    def test_visibility_change_does_not_make_stale(self):
        with mock.patch(SERVICE, return_value=result()):
            self.client.post(analysis_url(self.version.pk))
        self.client.patch(reverse('bakings:version-visibility', args=[self.version.pk]),
                          {'isPublic': False}, format='json')
        detail = self.client.get(reverse('bakings:version-detail', args=[self.version.pk])).json()
        self.assertFalse(detail['analysisStale'])

    def test_symptom_required(self):
        for version in [self.make_version(symptom=False), self.make_version(text='  ')]:
            with mock.patch(SERVICE) as service:
                res = self.client.post(analysis_url(version.pk))
            self.assertEqual(res.status_code, 400)
            self.assertEqual(res.json()['code'], 'SYMPTOM_REQUIRED')
            service.assert_not_called()

    def test_llm_failure_returns_502_and_saves_nothing(self):
        with mock.patch(SERVICE, side_effect=AnalysisFailed('down')):
            res = self.client.post(analysis_url(self.version.pk))
        self.assertEqual(res.status_code, 502)
        self.assertEqual(res.json()['code'], 'LLM_ERROR')
        self.assertFalse(AIAnalysis.objects.exists())

    def test_bad_answer_shape_returns_502(self):
        with mock.patch(SERVICE, return_value={'type': 'result', 'cause': ''}):
            res = self.client.post(analysis_url(self.version.pk))
        self.assertEqual(res.status_code, 502)

    def test_in_progress_lock(self):
        cache.add(f'ai-analysis:{self.version.pk}', 1, 60)
        with mock.patch(SERVICE) as service:
            res = self.client.post(analysis_url(self.version.pk))
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['code'], 'ANALYSIS_IN_PROGRESS')
        service.assert_not_called()

    def test_lock_is_released_after_failure(self):
        with mock.patch(SERVICE, side_effect=AnalysisFailed('down')):
            self.client.post(analysis_url(self.version.pk))
        with mock.patch(SERVICE, return_value=result()):
            res = self.client.post(analysis_url(self.version.pk))
        self.assertEqual(res.status_code, 201)

    def test_owner_only(self):
        self.client.force_authenticate(self.other)
        with mock.patch(SERVICE) as service:
            self.assertEqual(self.client.post(analysis_url(self.version.pk)).status_code, 403)
            private = self.make_version(is_public=False)
            self.assertEqual(self.client.post(analysis_url(private.pk)).status_code, 404)
        service.assert_not_called()
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post(analysis_url(self.version.pk)).status_code, 401)

    # ---- GET /analysis/ ----

    def test_get_saved_analysis_respects_visibility(self):
        private = self.make_version(is_public=False)
        with mock.patch(SERVICE, return_value=result()):
            self.client.post(analysis_url(self.version.pk))
            self.client.post(analysis_url(private.pk))

        anon = APIClient()
        self.assertEqual(anon.get(analysis_url(self.version.pk)).status_code, 200)
        self.assertEqual(anon.get(analysis_url(private.pk)).status_code, 404)
        self.assertEqual(self.client.get(analysis_url(private.pk)).status_code, 200)

    def test_get_without_analysis_is_404(self):
        res = self.client.get(analysis_url(self.version.pk))
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.json()['code'], 'ANALYSIS_NOT_FOUND')

    # ---- POST /analysis/answers/ ----

    def test_answers_are_appended_then_result_saved(self):
        self.version.additional_info = '오븐 예열 20분'
        self.version.save()
        with mock.patch(SERVICE, return_value=result()) as service:
            res = self.client.post(answers_url(self.version.pk), {'answers': [' 뿔이 꼿꼿이 섬 ', '바닥 안 쳤음']},
                                   format='json')
        self.assertEqual(res.status_code, 201)
        self.version.refresh_from_db()
        self.assertEqual(self.version.additional_info, '오븐 예열 20분\nAI 질문 답변: 뿔이 꼿꼿이 섬 / 바닥 안 쳤음')
        # 서비스는 답변이 붙은 글을 받는다
        self.assertIn('AI 질문 답변', service.call_args.args[0].additional_info)
        detail = self.client.get(reverse('bakings:version-detail', args=[self.version.pk])).json()
        self.assertFalse(detail['analysisStale'])

    def test_second_question_becomes_guess_result(self):
        with mock.patch(SERVICE, return_value=question('온도계를 썼나요?')):
            res = self.client.post(answers_url(self.version.pk), {'answers': ['네']}, format='json')
        self.assertEqual(res.status_code, 201)
        body = res.json()
        self.assertTrue(body['isGuess'])
        self.assertIn('온도계를 썼나요?', body['improvements'][0])
        self.assertTrue(AIAnalysis.objects.get().is_guess)

    def test_answers_validation(self):
        for payload in [{}, {'answers': []}, {'answers': ['a', 'b', 'c', 'd']}, {'answers': ['x' * 301]}]:
            res = self.client.post(answers_url(self.version.pk), payload, format='json')
            self.assertEqual(res.status_code, 400, payload)
        self.version.refresh_from_db()
        self.assertEqual(self.version.additional_info, '')

    def test_answers_owner_only(self):
        self.client.force_authenticate(self.other)
        res = self.client.post(answers_url(self.version.pk), {'answers': ['네']}, format='json')
        self.assertEqual(res.status_code, 403)

    # ---- LLM_MOCK ----

    @override_settings(LLM_MOCK='question')
    def test_mock_question_then_result(self):
        with mock.patch(SERVICE) as service:
            first = self.client.post(analysis_url(self.version.pk))
            second = self.client.post(answers_url(self.version.pk), {'answers': ['많이']}, format='json')
        service.assert_not_called()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()['type'], 'question')
        self.assertEqual(second.status_code, 201)
        self.assertEqual(second.json()['model'], 'mock')

    @override_settings(LLM_MOCK='result')
    def test_mock_result(self):
        res = self.client.post(analysis_url(self.version.pk))
        self.assertEqual(res.status_code, 201)
        self.assertIn('[테스트 응답]', res.json()['cause'])


@override_settings(LLM_MOCK='')
class AnalysisPhotosApiTests(TestCase):
    """분석 결과의 photos: AI가 함께 본 사진 (OVENOTE-92). 사진 파일은 임시 폴더에 둔다."""

    def setUp(self):
        cache.clear()
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        menu = Menu.objects.create(name='마카롱', category='제과')
        tag = SymptomTag.objects.create(menu=menu, name='피에 없음', description='-')
        page = BakingPage.objects.create(user=self.user, menu=menu, title='마카롱 연습')
        self.version = Version.objects.create(page=page, version_no=1, oven_temp=150, bake_minutes=14,
                                              symptom_text='피에가 안 생겼어요', is_public=True)
        VersionSymptom.objects.create(version=self.version, tag=tag)
        self.photos = [self.add_photo(order) for order in range(3)]
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def add_photo(self, order):
        photo = VersionPhoto(version=self.version, uploader=self.user, order=order)
        photo.image.save(f'p{order}.jpg', ContentFile(b'jpg'), save=True)
        return photo

    def analyze(self, photo_ids):
        with mock.patch(SERVICE, return_value=result(photo_ids=photo_ids)):
            return self.client.post(analysis_url(self.version.pk))

    def test_result_returns_photos_ai_saw_in_order(self):
        first, second, _ = self.photos
        res = self.analyze([first.pk, second.pk])
        self.assertEqual(res.status_code, 201)
        photos = res.json()['photos']
        self.assertEqual([p['imageId'] for p in photos], [first.pk, second.pk])
        self.assertTrue(photos[0]['url'].startswith('http://testserver/media/'))
        self.assertEqual(AIAnalysis.objects.get().photo_ids, [first.pk, second.pk])

    def test_get_and_version_detail_show_photos(self):
        first = self.photos[0]
        self.analyze([first.pk])
        res = self.client.get(analysis_url(self.version.pk))
        self.assertEqual([p['imageId'] for p in res.json()['photos']], [first.pk])
        detail = self.client.get(reverse('bakings:version-detail', args=[self.version.pk])).json()
        self.assertEqual([p['imageId'] for p in detail['analysis']['photos']], [first.pk])
        self.assertTrue(detail['analysis']['photos'][0]['url'].startswith('http://testserver/media/'))

    def test_deleted_photo_is_left_out(self):
        first, second, _ = self.photos
        self.analyze([first.pk, second.pk])
        first.delete()
        res = self.client.get(analysis_url(self.version.pk))
        self.assertEqual([p['imageId'] for p in res.json()['photos']], [second.pk])

    def test_no_photos_is_empty_list(self):
        self.assertEqual(self.analyze([]).json()['photos'], [])

    def test_bad_photo_ids_from_service_are_ignored(self):
        res = self.analyze(['1', None, self.photos[0].pk])
        self.assertEqual([p['imageId'] for p in res.json()['photos']], [self.photos[0].pk])

    @override_settings(LLM_MOCK='result')
    def test_mock_marks_first_two_photos(self):
        res = self.client.post(analysis_url(self.version.pk))
        self.assertEqual([p['imageId'] for p in res.json()['photos']], [p.pk for p in self.photos[:2]])

    def test_photos_kept_when_answers_lead_to_guess(self):
        with mock.patch(SERVICE, return_value={**question(), 'photo_ids': [self.photos[0].pk]}):
            res = self.client.post(answers_url(self.version.pk), {'answers': ['네']}, format='json')
        self.assertEqual(res.status_code, 201)
        self.assertTrue(res.json()['isGuess'])
        self.assertEqual([p['imageId'] for p in res.json()['photos']], [self.photos[0].pk])


class ServiceBridgeTests(TestCase):
    """call_analysis_service: 재시도 1회, 서비스가 아직 없을 때"""

    def test_retries_once_then_fails(self):
        from . import runner

        class FakeLLMError(Exception):
            pass

        calls = []

        def broken(version):
            calls.append(version)
            raise FakeLLMError('down')

        fake_analysis = mock.MagicMock(analyze_version=broken, AnalysisFormatError=ValueError)
        fake_llm = mock.MagicMock(LLMError=FakeLLMError)
        with mock.patch.dict('sys.modules', {'ai.services.analysis': fake_analysis, 'ai.services.llm': fake_llm}):
            with self.assertRaises(AnalysisFailed):
                runner.call_analysis_service(mock.Mock(pk=1))
        self.assertEqual(len(calls), 2)

    def test_missing_service_fails_cleanly(self):
        from . import runner

        with mock.patch.dict('sys.modules', {'ai.services.analysis': None}):
            with self.assertRaises(AnalysisFailed):
                runner.call_analysis_service(mock.Mock(pk=1))
