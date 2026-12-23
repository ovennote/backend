"""분석 결과의 photoSymptoms: 사진에서만 보인 증상 (OVENOTE-195, 화면은 OVENOTE-97).

AI 서비스(analyze_version)가 이미 돌려주는 photo_symptoms를 저장하고 응답에 싣는지만 본다.
AI 판정 자체(read_photo_symptoms)는 ai/tests.py에서 다룬다.
"""
import shutil
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from bakings.models import OTHER_SYMPTOM, BakingPage, Menu, SymptomTag, Version, VersionPhoto, VersionSymptom

from .models import AIAnalysis
from .runner import normalize

User = get_user_model()
SERVICE = 'ai.runner.call_analysis_service'


def analysis_url(version_id):
    return reverse('ai:version-analysis', args=[version_id])


def answers_url(version_id):
    return reverse('ai:version-analysis-answers', args=[version_id])


def result(**extra):
    return {
        'type': 'result', 'cause': '굽는 온도가 높아 윗면이 먼저 굳었어요',
        'improvements': ['170℃ → 160℃'], 'sources': [],
        'model': 'gpt-4o-mini', 'prompt_version': 'analysis-v1', 'usage': {},
        **extra,
    }


class NormalizePhotoSymptomsTests(SimpleTestCase):
    def test_result_keeps_clean_names_up_to_two(self):
        out = normalize(result(photo_symptoms=[' 갈라짐 ', '', None, 3, '피에 없음', '속 빔']))
        self.assertEqual(out['photo_symptoms'], ['갈라짐', '피에 없음'])

    def test_missing_or_wrong_shape_is_empty(self):
        self.assertEqual(normalize(result())['photo_symptoms'], [])
        self.assertEqual(normalize(result(photo_symptoms={'a': 1}))['photo_symptoms'], [])

    def test_question_keeps_photo_symptoms(self):
        out = normalize({'type': 'question', 'question': '머랭을 얼마나 쳤나요?', 'photo_symptoms': ['갈라짐']})
        self.assertEqual(out['photo_symptoms'], ['갈라짐'])


@override_settings(LLM_MOCK='')
class PhotoSymptomsApiTests(TestCase):
    def setUp(self):
        cache.clear()
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.menu = Menu.objects.create(name='마카롱', category='제과')
        self.tag = SymptomTag.objects.create(menu=self.menu, name='피에 없음', description='-')
        page = BakingPage.objects.create(user=self.user, menu=self.menu, title='마카롱 연습')
        self.version = Version.objects.create(page=page, version_no=1, oven_temp=150, bake_minutes=14,
                                              symptom_text='피에가 안 생겼어요', is_public=True)
        VersionSymptom.objects.create(version=self.version, tag=self.tag)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def add_photo(self, order=0):
        photo = VersionPhoto(version=self.version, uploader=self.user, order=order)
        photo.image.save(f'p{order}.jpg', ContentFile(b'jpg'), save=True)
        return photo

    def analyze(self, **extra):
        with mock.patch(SERVICE, return_value=result(**extra)):
            return self.client.post(analysis_url(self.version.pk))

    def test_result_saves_and_returns_photo_symptoms(self):
        res = self.analyze(photo_symptoms=['갈라짐'])
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()['photoSymptoms'], ['갈라짐'])
        self.assertEqual(AIAnalysis.objects.get().photo_symptoms, ['갈라짐'])

    def test_get_and_version_detail_show_photo_symptoms(self):
        self.analyze(photo_symptoms=['갈라짐'])
        self.assertEqual(self.client.get(analysis_url(self.version.pk)).json()['photoSymptoms'], ['갈라짐'])
        detail = self.client.get(reverse('bakings:version-detail', args=[self.version.pk])).json()
        self.assertEqual(detail['analysis']['photoSymptoms'], ['갈라짐'])

    def test_others_see_it_on_public_version(self):
        self.analyze(photo_symptoms=['갈라짐'])
        res = APIClient().get(analysis_url(self.version.pk))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['photoSymptoms'], ['갈라짐'])

    def test_without_photo_symptoms_is_empty_list(self):
        self.assertEqual(self.analyze().json()['photoSymptoms'], [])

    def test_analysis_saved_before_this_field_is_empty_list(self):
        AIAnalysis.objects.create(version=self.version, cause='예전 분석', content_hash='x')
        self.assertEqual(self.client.get(analysis_url(self.version.pk)).json()['photoSymptoms'], [])

    def test_reanalysis_overwrites_photo_symptoms(self):
        self.analyze(photo_symptoms=['갈라짐'])
        self.version.symptom_text = '피에가 조금 생겼어요'
        self.version.save()
        self.assertEqual(self.analyze().json()['photoSymptoms'], [])
        self.assertEqual(AIAnalysis.objects.get().photo_symptoms, [])

    def test_kept_when_answers_lead_to_guess(self):
        question = {'type': 'question', 'question': '머랭을 얼마나 쳤나요?', 'photo_symptoms': ['갈라짐'],
                    'model': 'gpt-4o-mini', 'prompt_version': 'analysis-v1', 'usage': {}}
        with mock.patch(SERVICE, return_value=question):
            res = self.client.post(answers_url(self.version.pk), {'answers': ['5분'], }, format='json')
        self.assertEqual(res.status_code, 201)
        self.assertTrue(res.json()['isGuess'])
        self.assertEqual(res.json()['photoSymptoms'], ['갈라짐'])

    @override_settings(LLM_MOCK='result')
    def test_mock_with_photo_picks_first_untagged_menu_symptom(self):
        SymptomTag.objects.create(menu=self.menu, name=OTHER_SYMPTOM, description='')
        SymptomTag.objects.create(menu=self.menu, name='갈라짐', description='윗면이 갈라짐')
        self.add_photo()
        res = self.client.post(analysis_url(self.version.pk))
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()['photoSymptoms'], ['갈라짐'])

    @override_settings(LLM_MOCK='result')
    def test_mock_without_photo_has_none(self):
        SymptomTag.objects.create(menu=self.menu, name='갈라짐', description='윗면이 갈라짐')
        res = self.client.post(analysis_url(self.version.pk))
        self.assertEqual(res.json()['photoSymptoms'], [])
