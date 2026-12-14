from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from accounts.models import OvenProfile
from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionSymptom

from .services.analysis import AnalysisFormatError, build_analysis_input, get_oven_offset, parse_analysis_result
from .services.llm import LLMError, chat_json

User = get_user_model()


class BuildAnalysisInputTests(TestCase):
    """주문서 만들기 (OVENOTE-88). GMS를 부르지 않는다."""

    def setUp(self):
        self.user = User.objects.create_user(email='yu@test.com', password='pw12345!', nickname='유정')
        menu = Menu.objects.create(name='마카롱', category=Menu.Category.PASTRY)
        self.tag = SymptomTag.objects.create(menu=menu, name='피에 없음', description='피에가 안 생김')
        page = BakingPage.objects.create(user=self.user, menu=menu, title='마카롱 도전', goal='매끈한 꼬끄')
        self.version = Version.objects.create(
            page=page, version_no=1,
            ingredients=[{'name': '아몬드가루', 'amount': 100, 'unit': 'g'}, {'name': '달걀흰자', 'amount': 2, 'unit': '개'}],
            steps=['머랭 만들기', '마카로나주'],
            oven_temp=150, bake_minutes=14, rest_minutes=30, rest_type=Version.RestType.DRY,
            temperature=22.5, humidity=70,
            symptom_text='피에가 안 생기고 속이 비었음',
        )
        VersionSymptom.objects.create(version=self.version, tag=self.tag)

    def test_sections_match_prompt(self):
        text = build_analysis_input(self.version, ['머랭이 약하면 피에가 안 생긴다'])
        for label in ['[버전 정보]', '[오븐 보정값]', '[참고자료]']:
            self.assertIn(label, text)

    def test_version_info(self):
        text = build_analysis_input(self.version, [])
        self.assertIn('메뉴: 마카롱', text)
        self.assertIn('달걀흰자 2개', text)          # 단위가 g로 바뀌지 않는다
        self.assertIn('건조: 30분', text)            # 휴지 종류가 그대로 들어간다
        self.assertIn('기온·습도: 22.5℃, 70%', text)
        self.assertIn('목표: 매끈한 꼬끄', text)      # 버전 목표가 없으면 페이지 목표
        self.assertIn('실패 증상 태그: 피에 없음', text)
        self.assertIn('- 관련 자료 없음', text)

    def test_no_oven_profile_means_zero(self):
        self.assertEqual(get_oven_offset(self.user), 0)
        self.assertIn('+0℃ (설정 150℃ → 실제 약 150℃)', build_analysis_input(self.version, []))

    def test_oven_offset(self):
        OvenProfile.objects.create(user=self.user, temp_offset=10)
        self.user.refresh_from_db()
        self.version.refresh_from_db()
        self.assertIn('+10℃ (설정 150℃ → 실제 약 160℃)', build_analysis_input(self.version, []))


class ParseAnalysisResultTests(TestCase):
    """AI 답 모양 검사 (OVENOTE-88). GMS를 부르지 않는다."""

    def test_result(self):
        data = {'type': 'result', 'cause': ' 머랭이 약했어요 ', 'improvements': ['머랭 3분 → 5분', ' ']}
        self.assertEqual(parse_analysis_result(data), {
            'type': 'result', 'cause': '머랭이 약했어요', 'improvements': ['머랭 3분 → 5분'],
        })

    def test_result_without_improvement(self):  # 규칙 8: 굳이 안 고쳐도 되면 0개
        data = {'type': 'result', 'cause': '오븐 문 열기', 'improvements': []}
        self.assertEqual(parse_analysis_result(data)['improvements'], [])

    def test_question(self):
        data = {'type': 'question', 'question': '머랭을 몇 분 쳤나요?'}
        self.assertEqual(parse_analysis_result(data), data)

    def test_bad_shapes(self):
        bad = [
            [],
            {'type': 'result', 'cause': '', 'improvements': []},
            {'type': 'result', 'cause': '원인', 'improvements': '문자열'},
            {'type': 'result', 'cause': '원인', 'improvements': ['a', 'b', 'c']},
            {'type': 'question', 'question': ''},
            {'type': 'hello'},
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(AnalysisFormatError):
                parse_analysis_result(data)


class ChatJsonTests(TestCase):
    """GMS 호출 함수. 진짜 GMS 대신 가짜(mock) 클라이언트를 끼워서 크레딧을 안 쓴다."""

    def fake_client(self, content):
        res = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=120, completion_tokens=30),
        )
        client = MagicMock()
        client.chat.completions.create.return_value = res
        return client

    def test_returns_json_and_usage(self):
        client = self.fake_client('{"type": "question", "question": "몇 분?"}')
        with patch('ai.services.llm.get_client', return_value=client):
            data, usage = chat_json('지시서', '주문서', model='gpt-4o-mini')
        self.assertEqual(data['type'], 'question')
        self.assertEqual(usage, {'model': 'gpt-4o-mini', 'input_tokens': 120, 'output_tokens': 30})
        sent = client.chat.completions.create.call_args.kwargs
        self.assertEqual(sent['response_format'], {'type': 'json_object'})
        self.assertEqual(sent['messages'][0], {'role': 'system', 'content': '지시서'})

    def test_not_json(self):
        with patch('ai.services.llm.get_client', return_value=self.fake_client('그냥 글')):
            with self.assertRaises(LLMError):
                chat_json('지시서', '주문서')
