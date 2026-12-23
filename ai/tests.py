import base64
import json
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from io import BytesIO, StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import chromadb
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from accounts.models import BakingProfile, OvenProfile
from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionPhoto, VersionSymptom

from .services.analysis import (
    AnalysisFormatError, analyze_version, build_analysis_input, get_oven_offset, parse_analysis_result,
)
from .models import AIAnalysis, LlmUsage
from .services import rag
from .services.chat_tools import MAX_RESULT_CHARS, NOT_MINE, TOOLS, run_tool
from .services.comparison import (
    ComparisonFormatError, NotEnoughVersions, build_comparison_input, compare_page, diff_rows,
    judge, parse_comparison_result, version_row,
)
from .services.llm import LLMError, chat_json, embed
from .services.photos import MAX_PHOTOS, PHOTO_SIDE, encode_photos
from .services.usage import calc_credits

User = get_user_model()


class MacaronVersionMixin:
    """테스트용 마카롱 ver1 기록 (피에 없음, 건조 30분, 달걀흰자 2개)."""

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


class BuildAnalysisInputTests(MacaronVersionMixin, TestCase):
    """주문서 만들기 (OVENOTE-88). GMS를 부르지 않는다."""

    def test_sections_match_prompt(self):
        text = build_analysis_input(self.version, ['머랭이 약하면 피에가 안 생긴다'])
        for label in ['[버전 정보]', '[오븐 보정값]', '[참고자료]']:
            self.assertIn(label, text)

    def test_version_info(self):
        text = build_analysis_input(self.version, [])
        self.assertIn('메뉴: 마카롱', text)
        self.assertIn('달걀흰자 2개', text)          # 단위가 g로 바뀌지 않는다
        self.assertIn('건조: 30분', text)            # 휴지 종류가 그대로 들어간다
        self.assertIn('바깥 날씨(기상청 실외 값, 실내 온도 아님): 기온 22.5℃, 습도 70%', text)  # 방 온도로 착각하지 않게
        self.assertIn('목표: 매끈한 꼬끄', text)      # 버전 목표가 없으면 페이지 목표
        self.assertIn('실패 증상 태그: 피에 없음', text)
        self.assertIn('- 관련 자료 없음', text)

    def test_user_edited_weather(self):
        self.version.env_source = 'USER'
        self.assertIn('날씨(사용자가 고친 값): 기온 22.5℃', build_analysis_input(self.version, []))

    def test_prompt_says_kma_is_outdoor(self):
        from ai.services.prompts import ANALYSIS_SYSTEM
        self.assertIn('실외 값', ANALYSIS_SYSTEM)
        self.assertIn('망카롱', ANALYSIS_SYSTEM)  # 용어집
        self.assertIn('건조·휴지·발효', ANALYSIS_SYSTEM)  # 변수 목록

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
        result = parse_analysis_result(data)
        self.assertEqual(result['cause'], '머랭이 약했어요')
        self.assertEqual(result['improvements'], ['머랭 3분 → 5분'])  # 예전 모양(글자)도 받는다

    def test_result_v8_shape(self):
        """v8: 개선을 {variable, change, reason}으로 받는다. 화면용 improvements는 change만."""
        data = {'type': 'result', 'cause': '건조가 부족했어요', 'cause_variable': '건조·휴지·발효',
                'improvements': [{'variable': '건조·휴지·발효', 'change': '건조 30분 → 45분', 'reason': '겉막이 덜 생겼어요'}]}
        result = parse_analysis_result(data)
        self.assertEqual(result['cause_variable'], '건조·휴지·발효')
        self.assertEqual(result['improvements'], ['건조 30분 → 45분'])
        self.assertEqual(result['improvement_items'][0]['reason'], '겉막이 덜 생겼어요')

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
            {'type': 'result', 'cause': '원인', 'improvements': [{'variable': '굽기 온도'}]},  # change 없음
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

    def sent_content(self, **kwargs):
        client = self.fake_client('{"type": "result"}')
        with patch('ai.services.llm.get_client', return_value=client):
            chat_json('지시서', '주문서', model='gpt-4o-mini', **kwargs)
        return client.chat.completions.create.call_args.kwargs['messages'][1]['content']

    def test_without_images_sends_plain_text(self):
        self.assertEqual(self.sent_content(), '주문서')
        self.assertEqual(self.sent_content(images=[]), '주문서')

    def test_images_are_sent_in_low_detail(self):
        self.assertEqual(self.sent_content(images=['data:사진1', 'data:사진2']), [
            {'type': 'text', 'text': '주문서'},
            {'type': 'image_url', 'image_url': {'url': 'data:사진1', 'detail': 'low'}},
            {'type': 'image_url', 'image_url': {'url': 'data:사진2', 'detail': 'low'}},
        ])

    def test_not_json(self):
        with patch('ai.services.llm.get_client', return_value=self.fake_client('그냥 글')):
            with self.assertRaises(LLMError):
                chat_json('지시서', '주문서')


class CalcCreditsTests(TestCase):
    """크레딧 계산 (OVENOTE-39)."""

    def test_known_model(self):
        # 1000 × 0.0015 + 100 × 0.006 = 1.5 + 0.6
        self.assertEqual(calc_credits('gpt-4o-mini', 1000, 100), Decimal('2.100'))

    def test_unknown_model_is_zero(self):
        with self.assertLogs('ai.services.usage', 'WARNING'):
            self.assertEqual(calc_credits('처음 보는 모델', 1000, 100), 0)


class RecordUsageTests(TestCase):
    """AI 가계부 자동 기록 (OVENOTE-39). 가짜 GMS라 크레딧을 안 쓴다."""

    def setUp(self):
        self.user = User.objects.create_user(email='use@test.com', password='pw12345!', nickname='가계부')
        self.client_mock = MagicMock()
        patcher = patch('ai.services.llm.get_client', return_value=self.client_mock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, content):
        self.client_mock.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=100),
        )

    def chat(self, **kwargs):
        return chat_json('지시서', '주문서', model='gpt-4o-mini', account=self.user, **kwargs)

    def test_result_is_recorded(self):
        self.answer('{"type": "result"}')
        self.chat()
        row = LlmUsage.objects.get()  # 딱 1줄
        self.assertEqual((row.user, row.feature, row.model), (self.user, 'analysis', 'gpt-4o-mini'))
        self.assertEqual((row.input_tokens, row.output_tokens, row.credits), (1000, 100, Decimal('2.100')))

    def test_question_is_counted_separately(self):
        self.answer('{"type": "question"}')
        self.chat()
        self.assertEqual(LlmUsage.objects.get().feature, 'question')

    def test_other_feature_keeps_its_name(self):
        self.answer('{"type": "question"}')
        self.chat(feature='chat')
        self.assertEqual(LlmUsage.objects.get().feature, 'chat')

    def test_broken_answer_is_still_recorded(self):  # 답이 엉망이어도 크레딧은 나갔다
        self.answer('그냥 글')
        with self.assertRaises(LLMError):
            self.chat()
        self.assertEqual(LlmUsage.objects.get().credits, Decimal('2.100'))

    def test_network_error_is_not_recorded(self):  # 답을 못 받았으면 적을 것이 없다
        self.client_mock.chat.completions.create.side_effect = OSError('끊김')
        with self.assertRaises(LLMError):
            self.chat()
        self.assertEqual(LlmUsage.objects.count(), 0)

    def test_embed_is_recorded(self):
        self.client_mock.embeddings.create.return_value = SimpleNamespace(
            data=[SimpleNamespace(embedding=[1, 0])], usage=SimpleNamespace(prompt_tokens=50))
        with patch.dict('os.environ', {'GMS_EMBED_MODEL': 'text-embedding-3-small'}):
            self.assertEqual(embed('마카롱', account=self.user), [1, 0])
        row = LlmUsage.objects.get()
        self.assertEqual((row.user, row.feature, row.input_tokens, row.output_tokens), (self.user, 'embed', 50, 0))
        self.assertEqual(row.credits, Decimal('0.010'))

    def test_model_names_fall_back_to_gms_chat_model(self):
        from .services.llm import chat_model
        with patch.dict('os.environ', {'GMS_CHAT_MODEL': 'model-a', 'ANALYSIS_MODEL': '', 'CHAT_MODEL': 'model-b'}), \
                patch('ai.services.llm.dotenv_values', return_value={}):
            self.assertEqual(chat_model('ANALYSIS_MODEL'), 'model-a')  # 비어 있으면 공통 값
            self.assertEqual(chat_model('CHAT_MODEL'), 'model-b')      # 따로 적으면 그 값
        with patch.dict('os.environ', {'GMS_CHAT_MODEL': '', 'ANALYSIS_MODEL': ''}), \
                patch('ai.services.llm.dotenv_values', return_value={}):
            self.assertEqual(chat_model('ANALYSIS_MODEL'), 'gpt-4o-mini')

    def test_record_failure_does_not_stop_analysis(self):
        self.answer('{"type": "result"}')
        with patch('ai.services.usage.LlmUsage.objects.create', side_effect=RuntimeError('DB 고장')), \
                self.assertLogs('ai.services.usage', 'WARNING'):
            data, _ = self.chat()
        self.assertEqual(data, {'type': 'result'})


class LlmUsageCommandTests(TestCase):
    """가계부 보기 명령 (OVENOTE-39)."""

    def add(self, feature, credits, days_ago=0):
        row = LlmUsage.objects.create(feature=feature, model='gpt-4o-mini', input_tokens=1000, output_tokens=100,
                                      credits=Decimal(credits))
        # created_at은 저장할 때 자동으로 '지금'이 되므로, 옛날 기록은 나중에 바꿔 적는다
        LlmUsage.objects.filter(pk=row.pk).update(created_at=timezone.now() - timedelta(days=days_ago))

    def run_command(self, *args):
        out = StringIO()
        call_command('llm_usage', *args, stdout=out)
        return out.getvalue()

    def table(self, text, title):
        """[title] 표의 줄들을 {'실패 분석': ['2', '2,000', ...]} 모양으로."""
        block = text.split(f'[{title}', 1)[1].split('\n\n', 1)[0]
        rows = {}
        for row in block.splitlines()[1:]:
            parts = row.rsplit(None, 4)
            if len(parts) == 5:
                rows[parts[0]] = parts[1:]
        return rows

    def test_no_record(self):
        self.assertEqual(self.run_command().strip(), '아직 기록이 없어요')

    def test_sums_by_feature(self):
        self.add('analysis', '4.2')
        self.add('analysis', '3.8', days_ago=10)
        self.add('question', '2')
        text = self.run_command('--budget', '100')
        today, total = self.table(text, '오늘'), self.table(text, '전체')
        self.assertEqual(today['실패 분석'], ['1', '1,000', '100', '4.200'])   # 10일 전 것은 빠진다
        self.assertEqual(today['합계'], ['2', '2,000', '200', '6.200'])
        self.assertEqual(total['실패 분석'], ['2', '2,000', '200', '8.000'])
        self.assertEqual(total['합계'], ['3', '3,000', '300', '10.000'])
        self.assertIn('전체 사용 10.000 / 100 (10.00%)', text)

    def test_days_filter(self):
        self.add('chat', '1')
        self.add('chat', '1', days_ago=2)  # 최근 3일 = 오늘, 어제, 그제
        self.add('chat', '1', days_ago=3)  # 여기부터 빠진다
        text = self.run_command('--days', '3')
        self.assertEqual(self.table(text, '최근 3일')['챗봇'][0], '2')
        self.assertEqual(self.table(text, '전체')['챗봇'][0], '3')
        self.assertNotIn('[최근', self.run_command())  # --days를 안 쓰면 안 나온다

    def test_bad_days(self):
        with self.assertRaises(CommandError):
            self.run_command('--days', '0')


class RagTests(TestCase):
    """참고자료 검색. 진짜 벡터DB·GMS 대신 임시 벡터DB와 가짜 좌표를 쓴다."""

    def setUp(self):
        rag.get_collection.cache_clear()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        col = chromadb.PersistentClient(path=self.tmp).create_collection(
            rag.COLLECTION, metadata={'hnsw:space': 'cosine'})
        # 좌표는 2칸짜리 장난감. 검색어 좌표는 [1, 0]으로 고정한다
        col.add(
            ids=['a', 'b', 'c', 'd'],
            documents=['마카롱 피에 자료', '쿠키 퍼짐 자료', '식빵 자료(실패 아님)', '마카롱 꼬끄 갈라짐 자료'],
            embeddings=[[1, 0.1], [1, 0], [1, 0], [0.2, 1]],
            metadatas=[
                {'menus': '마카롱', 'is_defect': True},
                {'menus': '쿠키', 'is_defect': True},
                {'menus': '식빵', 'is_defect': False},
                {'menus': '마카롱', 'is_defect': True},
            ],
        )
        rag.get_collection.cache_clear()

    def search(self, **kwargs):
        with patch.dict('os.environ', {'CHROMA_DIR': self.tmp}), \
                patch('ai.services.rag.embed', return_value=[1, 0]) as fake_embed:
            hits = rag.search_knowledge('마카롱 피에 없음', **kwargs)
        fake_embed.assert_called_once_with('마카롱 피에 없음', account=None)
        return hits

    def test_only_defect_docs_sorted_by_closeness(self):
        hits = self.search(k=3)
        self.assertNotIn('식빵 자료(실패 아님)', hits)
        self.assertEqual(hits[0], '쿠키 퍼짐 자료')  # 좌표가 똑같아 가장 가깝다

    def test_menu_bonus(self):
        hits = self.search(menu='마카롱', k=1)
        self.assertEqual(hits, ['마카롱 피에 자료'])  # 살짝 멀어도 같은 메뉴 가산점으로 1등

    def test_pinned_seed_first(self):
        # 'd'는 검색어와 가장 멀지만, 증상 태그와 같은 시드라서 무조건 1번
        hits = self.search(k=2, pinned_ids=['d', '없는ID'])
        self.assertEqual(hits, ['마카롱 꼬끄 갈라짐 자료', '쿠키 퍼짐 자료'])

    def test_low_relevance_is_dropped(self):
        """'d'(점수 약 0.2)는 칸이 남아도 넣지 않는다. 증상 태그 시드로 고정하면 점수와 상관없이 남는다."""
        self.assertNotIn('마카롱 꼬끄 갈라짐 자료', self.search(k=5))
        self.assertIn('마카롱 꼬끄 갈라짐 자료', self.search(k=5, pinned_ids=['d']))

    def test_keep_relevant(self):
        hits = [(0.62, 'a'), (0.55, 'b'), (0.45, 'c'), (0.3, 'd')]
        self.assertEqual([d for _, d in rag.keep_relevant(hits)], ['a', 'b'])  # 0.62-0.12=0.50 아래는 뺀다
        with patch.dict('os.environ', {'RAG_MIN_SCORE': '0.6'}):
            self.assertEqual([d for _, d in rag.keep_relevant(hits)], ['a'])
        self.assertEqual(rag.keep_relevant([]), [])

    def test_missing_db(self):
        with patch.dict('os.environ', {'CHROMA_DIR': '/없는/폴더'}):
            with self.assertRaises(rag.KnowledgeUnavailable):
                rag.get_collection()

    def test_build_query(self):
        user = User.objects.create_user(email='q@test.com', password='pw12345!', nickname='q')
        menu = Menu.objects.create(name='마카롱', category=Menu.Category.PASTRY)
        tag = SymptomTag.objects.create(menu=menu, name='피에 없음', description='-')
        page = BakingPage.objects.create(user=user, menu=menu, title='t')
        v = Version.objects.create(page=page, version_no=1, oven_temp=150, bake_minutes=14, symptom_text='속이 빔')
        VersionSymptom.objects.create(version=v, tag=tag)
        self.assertEqual(rag.build_query(v), '마카롱 피에 없음 속이 빔')


class AnalyzeVersionTests(MacaronVersionMixin, TestCase):
    """하나로 묶은 분석 함수. RAG·GMS 둘 다 가짜라 크레딧을 안 쓴다. (마카롱 기록은 MacaronVersionMixin)"""

    usage = {'model': 'gpt-4o-mini', 'input_tokens': 900, 'output_tokens': 60}

    def run_analysis(self, ai_answer, knowledge=('머랭이 약하면 피에가 안 생긴다',), search_error=None):
        search = patch('ai.services.rag.search_knowledge', return_value=list(knowledge), side_effect=search_error)
        chat = patch('ai.services.llm.chat_json', return_value=(ai_answer, self.usage))
        with search as fake_search, chat as fake_chat:
            result = analyze_version(self.version)
        return result, fake_search, fake_chat

    def test_result(self):
        answer = {'type': 'result', 'cause': '머랭이 약했어요', 'improvements': ['머랭 3분 → 5분']}
        result, fake_search, fake_chat = self.run_analysis(answer)
        fake_search.assert_called_once_with('마카롱 피에 없음 피에가 안 생기고 속이 비었음', menu='마카롱',
                                            pinned_ids=[f'seed::{self.tag.menu_id}::{self.tag.id}'], account=self.user)
        self.assertEqual(fake_chat.call_args.kwargs['account'], self.user)  # 가계부에 글 주인이 적힌다
        system, user_msg = fake_chat.call_args.args
        self.assertIn('[역할]', system)                              # 지시서(prompts.py)
        self.assertIn('- 머랭이 약하면 피에가 안 생긴다', user_msg)  # 찾은 자료가 [참고자료]에 들어간다
        self.assertEqual(result['cause'], '머랭이 약했어요')
        self.assertEqual(result['sources'], ['머랭이 약하면 피에가 안 생긴다'])
        self.assertEqual(result['prompt_version'], 'analysis-v9.9')
        self.assertEqual(result['usage']['input_tokens'], 900)

    def test_experience_changes_only_the_way_of_explaining(self):
        from .services.prompts import ANALYSIS_SYSTEM
        answer = {'type': 'result', 'cause': '머랭이 약했어요', 'improvements': ['머랭 3분 → 5분']}
        _, _, before = self.run_analysis(answer)

        # 설문을 건너뛰면(관심 분야만 골라도) 지시서·주문서가 글자 하나까지 그대로
        profile = BakingProfile.objects.create(user=self.user, interests=['쿠키·구움과자'])
        self.user.refresh_from_db()
        _, _, skipped = self.run_analysis(answer)
        self.assertEqual(skipped.call_args.args, before.call_args.args)
        self.assertEqual(skipped.call_args.args[0], ANALYSIS_SYSTEM)

        for experience, label, rule in [
            ('first', '처음이에요', '옆에서 알려 주듯 쉬운 말로'), ('some', '몇 번 해 봤어요', '옆에서 알려 주듯 쉬운 말로'),
            ('regular', '꾸준히 굽고 있어요', '원인은 40자 안으로'), ('confident', '자신 있어요', '원인은 40자 안으로'),
        ]:
            with self.subTest(experience):
                profile.experience = experience
                profile.save()
                self.user.refresh_from_db()
                _, _, chat = self.run_analysis(answer)
                system, user_msg = chat.call_args.args
                self.assertTrue(system.startswith(ANALYSIS_SYSTEM))  # 원래 지시서는 그대로, 뒤에만 붙는다
                self.assertIn(rule, system)
                part = f'[베이킹 경험]\n{label}\n\n'
                self.assertIn(f'실제 약 150℃)\n\n{part}', user_msg)  # [오븐 보정값] 바로 뒤
                self.assertEqual(user_msg.replace(part, ''), before.call_args.args[1])  # 그 칸 말고는 똑같다
                self.assertNotIn('쿠키·구움과자', user_msg)  # 관심 분야는 분석에 넣지 않는다

    def test_easy_words_are_added_only_for_beginners(self):
        answer = {'type': 'result', 'cause': '머랭이 약했어요', 'cause_variable': '반죽·머랭 다루기',
                  'improvements': [{'variable': '반죽·머랭 다루기', 'change': '머랭 휘핑 3분 → 5분', 'reason': '-'}]}
        profile = BakingProfile.objects.create(user=self.user)
        for experience, cause in [('', '머랭이 약했어요'), ('confident', '머랭이 약했어요'),
                                  ('first', '머랭(달걀흰자에 설탕을 넣고 거품 낸 것)이 약했어요')]:
            with self.subTest(experience):
                profile.experience = experience
                profile.save()
                self.user.refresh_from_db()
                result, _, _ = self.run_analysis(answer)
                self.assertEqual(result['cause'], cause)
                self.assertEqual(result['improvements'], ['머랭 휘핑 3분 → 5분'])  # 같은 용어는 한 번만, 숫자는 그대로
                self.assertEqual(result['improvement_items'][0]['change'], '머랭 휘핑 3분 → 5분')

        question = {'type': 'question', 'question': '반죽 휴지는 몇 분 했나요?'}
        result, _, _ = self.run_analysis(question)
        self.assertEqual(result['question'], '반죽 휴지(반죽을 잠시 쉬게 두는 것)는 몇 분 했나요?')

    def test_explain_terms(self):
        from .services.analysis import explain_terms
        for text, expected in [
            ('과혼합됐어요', '과혼합됐어요'),                          # 낱말 가운데에는 끼우지 않는다
            ('분당(슈거파우더)을 늘려요. 분당은', '분당(슈거파우더)을 늘려요. 분당은'),  # 이미 풀이가 있으면 그대로
            ('반죽(머랭 포함)이 묽어요', '반죽(머랭 포함)이 묽어요'),      # 괄호 안에는 붙이지 않는다
            ("'머랭 꺼짐'이 생겼어요", "'머랭 꺼짐'이 생겼어요"),         # 증상 이름은 그대로
            ('1분당 60번', '1분당 60번'),
            ('과휴지', '과휴지'),
            ('2차 발효 온도가 높아요', '2차 발효 온도가 높아요'),        # 뒷말과 한 덩어리
            ('중탕 물 없이 구웠어요', '중탕 물 없이 구웠어요'),
            ('2차 발효 40분 → 60분', '2차 발효(모양을 만든 뒤 한 번 더 부풀리는 시간) 40분 → 60분'),
        ]:
            with self.subTest(text):
                self.assertEqual(explain_terms([text], ['머랭 꺼짐']), [expected])
        many = explain_terms(['머랭, 휴지, 글루텐, 중탕'], [])[0]
        self.assertEqual(many.count('('), 3)  # 최대 3개

    def test_clues_are_passed_through(self):
        answer = {'clues': ['겉이 손에 묻음', 3], 'type': 'result', 'cause': '건조가 부족했어요', 'improvements': []}
        result, _, _ = self.run_analysis(answer)
        self.assertEqual(result['clues'], ['겉이 손에 묻음'])  # 글자가 아닌 것은 버린다

    def test_tag_name_clues_are_dropped(self):
        """v7: 증상 태그 이름만 옮긴 단서는 뺀다. 태그 이름이 들어 있어도 다른 말이 있으면 남긴다."""
        answer = {'clues': ['피에 없음', '"피에없음".', '겉이 손에 묻음', '피에 없음, 건조 10분'],
                  'type': 'result', 'cause': '건조가 부족했어요', 'improvements': []}
        result, _, _ = self.run_analysis(answer)
        self.assertEqual(result['clues'], ['겉이 손에 묻음', '피에 없음, 건조 10분'])

    def test_off_cause_improvement_is_dropped(self):
        """v8 검문소: 원인은 건조 부족인데 굽기 온도를 바꾸자는 줄은 뺀다 (심사에서 지적받은 ver.1 사례)."""
        answer = {'type': 'result', 'cause': '건조가 부족해 겉막이 덜 생겼어요', 'cause_variable': '건조·휴지·발효',
                  'improvements': [
                      {'variable': '굽기 온도', 'change': '굽기 온도 150℃ → 155℃', 'reason': '-'},
                      {'variable': '건조·휴지·발효', 'change': '건조 30분 → 60분', 'reason': '자료: 30~60분 건조'},
                  ]}
        result, _, _ = self.run_analysis(answer, knowledge=('겉이 손에 묻지 않을 때까지 30~60분 건조',))
        self.assertEqual(result['improvements'], ['건조 30분 → 60분'])
        self.assertEqual(result['improvement_items'][0]['reason'], '자료: 30~60분 건조')
        self.assertEqual(result['dropped_improvements'], ['굽기 온도 150℃ → 155℃'])

    def test_cause_label_and_sentence_both_allowed(self):
        """v9.8: AI가 붙인 변수와 원인 문장 짐작을 둘 다 허용한다. 둘 다 아닌 변수만 뺀다."""
        from ai.services.analysis import check_cause_match
        items = [{'variable': '굽기 온도', 'change': '굽기 온도 150℃ → 155℃', 'reason': ''},
                 {'variable': '', 'change': '건조 시간 30분 → 40분', 'reason': ''},  # 이름이 없으면 문장으로 짐작
                 {'variable': '재료·배합', 'change': '설탕 80g → 70g', 'reason': ''}]
        kept, dropped = check_cause_match('건조가 부족했어요', '굽기 온도', items)
        self.assertEqual([i['change'] for i in kept], ['굽기 온도 150℃ → 155℃', '건조 시간 30분 → 40분'])
        self.assertEqual([i['change'] for i in dropped], ['설탕 80g → 70g'])

    def test_short_variable_name_is_accepted(self):
        """실제 시험: AI가 '건조·휴지·발효' 대신 '건조'라고 써도 맞는 제안으로 본다."""
        from ai.services.analysis import canonical_variable, check_cause_match
        self.assertEqual(canonical_variable('건조'), '건조·휴지·발효')
        self.assertEqual(canonical_variable('머랭'), '반죽·머랭 다루기')
        self.assertEqual(canonical_variable('아무말'), '')
        items = [{'variable': '건조', 'change': '건조 시간 30분 → 40분', 'reason': ''}]
        self.assertEqual(check_cause_match('건조가 부족했어요', '건조', items), (items, []))

    def test_unknown_cause_is_not_checked(self):
        from ai.services.analysis import check_cause_match
        items = [{'variable': '', 'change': '오븐 문을 열지 마세요', 'reason': ''}]
        self.assertEqual(check_cause_match('원인을 잘 모르겠어요', '', items), (items, []))

    def test_supported_number_line_is_kept(self):
        answer = {'type': 'result', 'cause': '오븐이 뜨거웠어요', 'improvements': ['굽기 온도 170℃ → 160℃']}
        result, _, _ = self.run_analysis(answer, knowledge=('마카롱은 160℃에서 굽는다',))
        self.assertEqual(result['improvements'], ['굽기 온도 170℃ → 160℃'])
        self.assertEqual(result['dropped_improvements'], [])

    def test_question(self):
        result, _, _ = self.run_analysis({'type': 'question', 'question': '머랭을 몇 분 쳤나요?'})
        self.assertEqual(result['type'], 'question')

    def test_without_vector_db(self):
        answer = {'type': 'question', 'question': '오븐 온도계로 재 보셨나요?'}
        result, _, fake_chat = self.run_analysis(answer, search_error=rag.KnowledgeUnavailable('없음'))
        self.assertIn('- 관련 자료 없음', fake_chat.call_args.args[1])
        self.assertEqual(result['sources'], [])

    def test_bad_answer_is_not_returned(self):
        with self.assertRaises(AnalysisFormatError):
            self.run_analysis({'type': 'result', 'cause': ''})


class PhotoTests(MacaronVersionMixin, TestCase):
    """사진을 글자로 바꿔 AI에게 보내기 (OVENOTE-94). 임시 폴더에 가짜 사진을 저장한다."""

    def setUp(self):
        super().setUp()
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)

    def add_photo(self, order, color='red', size=(1600, 900), data=None):
        if data is None:
            buf = BytesIO()
            Image.new('RGBA', size, color).save(buf, 'PNG')
            data = buf.getvalue()
        photo = VersionPhoto(version=self.version, uploader=self.user, order=order)
        photo.image.save('p.png', ContentFile(data), save=True)
        return photo

    def open_url(self, url):
        head, body = url.split(',', 1)
        self.assertEqual(head, 'data:image/jpeg;base64')
        return Image.open(BytesIO(base64.b64decode(body)))

    def test_first_two_photos_made_small(self):
        self.add_photo(2, 'blue')  # 순서가 3번째라 빠진다
        self.add_photo(0, 'red')
        self.add_photo(1, 'lime')
        urls = encode_photos(self.version)
        self.assertEqual(len(urls), MAX_PHOTOS)
        first, second = (self.open_url(u) for u in urls)
        self.assertEqual(first.size, (PHOTO_SIDE, 288))  # 1600×900의 비율 그대로
        self.assertGreater(first.getpixel((9, 9))[0], 200)   # 첫 장 = 빨강
        self.assertGreater(second.getpixel((9, 9))[1], 200)  # 둘째 장 = 초록

    def test_no_photo(self):
        self.assertEqual(encode_photos(self.version), [])

    def test_broken_or_missing_file_is_skipped(self):
        self.add_photo(0, data=b'not an image')
        self.add_photo(1)
        with self.assertLogs('ai.services.photos', 'WARNING'):
            self.assertEqual(len(encode_photos(self.version)), 1)
        for photo in self.version.photos.all():
            photo.image.storage.delete(photo.image.name)
        with self.assertLogs('ai.services.photos', 'WARNING'):
            self.assertEqual(encode_photos(self.version), [])

    def test_broken_photo_is_not_in_photo_ids(self):
        broken = self.add_photo(0, data=b'not an image')
        ok = self.add_photo(1)
        with self.assertLogs('ai.services.photos', 'WARNING'):
            result, _ = self.analyze()
        self.assertEqual(result['photo_ids'], [ok.pk])
        self.assertNotIn(broken.pk, result['photo_ids'])

    def analyze(self):
        answer = {'type': 'result', 'cause': '원인', 'improvements': []}
        usage = {'model': 'gpt-4o-mini', 'input_tokens': 1, 'output_tokens': 1}
        with patch('ai.services.rag.search_knowledge', return_value=[]), \
                patch('ai.services.llm.chat_json', return_value=(answer, usage)) as fake_chat:
            return analyze_version(self.version), fake_chat

    def test_analysis_sends_photos(self):
        self.add_photo(0)
        self.add_photo(1)
        result, fake_chat = self.analyze()
        self.assertEqual(result['photo_count'], 2)
        self.assertEqual(result['photo_ids'], [p.pk for p in self.version.photos.order_by('order')])
        self.assertEqual(len(fake_chat.call_args.kwargs['images']), 2)
        self.assertIn('[사진]\n2장 첨부', fake_chat.call_args.args[1])

    def test_analysis_without_photo(self):
        result, fake_chat = self.analyze()
        self.assertEqual(result['photo_count'], 0)
        self.assertEqual(result['photo_ids'], [])
        self.assertEqual(fake_chat.call_args.kwargs['images'], [])
        self.assertNotIn('[사진]', fake_chat.call_args.args[1])


class ComparisonTests(TestCase):
    """버전 비교 (OVENOTE-100). 가짜 AI라 크레딧을 안 쓴다."""

    def setUp(self):
        self.user = User.objects.create_user(email='cmp@test.com', password='pw12345!', nickname='비교')
        OvenProfile.objects.create(user=self.user, temp_offset=10)
        self.menu = Menu.objects.create(name='마카롱', category=Menu.Category.PASTRY)
        self.page = BakingPage.objects.create(user=self.user, menu=self.menu, title='마카롱 도전')

    def add(self, no, tags=(), **kwargs):
        values = dict(
            ingredients=[{'name': '아몬드가루', 'amount': 100.0, 'unit': 'g'}], steps=['머랭', '굽기'],
            oven_temp=150, bake_minutes=14, rest_minutes=20, rest_type='건조', temperature=24, humidity=50,
            symptom_text='기록', rating=2,
        )
        version = Version.objects.create(page=self.page, version_no=no, **{**values, **kwargs})
        for name in tags:
            tag, _ = SymptomTag.objects.get_or_create(menu=self.menu, name=name, defaults={'description': '-'})
            VersionSymptom.objects.create(version=version, tag=tag)
        return version

    def diff(self, before, after):
        return diff_rows(version_row(before, 10), version_row(after, 10))

    def test_version_row(self):
        row = version_row(self.add(1, ['피에 없음']), 10)
        self.assertEqual((row['oven_set'], row['oven_real']), (150, 160))  # 실제 = 설정 + 오차
        self.assertEqual(row['ingredients'], {'아몬드가루': '100g'})       # 100.0g이 아니다
        self.assertEqual((row['rest'], row['symptoms']), ('건조 20분', ['피에 없음']))

    def test_only_changed_things(self):
        changes, results = self.diff(self.add(1, ['피에 없음']), self.add(2, ['갈라짐'], rest_minutes=40, rating=4))
        self.assertEqual(changes, ['건조 20분→건조 40분'])
        self.assertEqual(results, ['증상 사라짐: 피에 없음', '증상 새로 생김: 갈라짐', '별점 2→별점 4'])

    def test_every_kind_of_change(self):
        changes, results = self.diff(
            self.add(1, ['갈라짐'], ingredients=[{'name': '설탕', 'amount': 75, 'unit': 'g'},
                                                {'name': '달걀', 'amount': 2, 'unit': '개'}]),
            self.add(2, ['갈라짐'], ingredients=[{'name': '설탕', 'amount': 80.5, 'unit': 'g'},
                                                {'name': '소금', 'amount': None, 'unit': ''}],
                     steps=['머랭 5분', '굽기'], oven_temp=145, bake_minutes=16, rest_minutes=None, rest_type='',
                     temperature=28, humidity=70, rating=None),
        )
        self.assertEqual(changes, [
            '재료 설탕 75g→80.5g', '재료 빠짐: 달걀 2개', '재료 추가: 소금 양 모름', '과정 바뀜: 머랭→머랭 5분',
            '오븐 설정 150→145℃', '굽기 시간 14→16분', '건조 20분→휴지 없음', '방 기온 24→28℃', '방 습도 50→70%',
        ])
        self.assertEqual(results, ['증상 그대로: 갈라짐', '별점 2→별점 없음'])

    def test_small_weather_change_is_ignored(self):
        changes, results = self.diff(self.add(1), self.add(2, temperature=25.5, humidity=55))
        self.assertEqual((changes, results), ([], ['별점 2 그대로']))

    def test_judge(self):
        def row(rating, *symptoms):
            return {'rating': rating, 'symptoms': list(symptoms)}

        cases = [
            ('좋아짐', row(2, '피에 없음'), row(4, '갈라짐')),  # 새 증상이 생겼어도 별점이 먼저
            ('나빠짐', row(4, '갈라짐'), row(3)),
            ('좋아짐', row(None, 'a', 'b'), row(None, 'a')),    # 별점이 없으면 증상으로
            ('좋아짐', row(3, 'a'), row(3)),                    # 별점이 같아도 증상으로
            ('나빠짐', row(3), row(None, 'a')),                 # 한쪽만 별점이 있으면 비교할 수 없다
            ('섞임', row(3, 'a'), row(3, 'b')),
            ('그대로', row(3, 'a'), row(3, 'a')),
            ('그대로', row(None), row(None)),
        ]
        for expected, before, after in cases:
            with self.subTest(before=before, after=after):
                self.assertEqual(judge(before, after), expected)

    def test_changed_together_is_marked(self):
        versions = [self.add(1, ['갈라짐']), self.add(2, oven_temp=145, bake_minutes=16, rating=5)]
        self.assertIn('  판정: 좋아짐 (함께 바뀜 2개)', build_comparison_input(self.page, versions))

    def test_step_added_only(self):
        changes, _ = self.diff(self.add(1), self.add(2, steps=['머랭', '건조', '굽기']))
        self.assertEqual(changes, ['과정 추가: 건조'])

    def test_one_version_is_not_enough(self):
        self.add(1)
        with patch('ai.services.llm.chat_json') as fake_chat, self.assertRaises(NotEnoughVersions):
            compare_page(self.page)
        fake_chat.assert_not_called()  # 비교할 수 없으면 크레딧도 쓰지 않는다

    def test_parse(self):
        data = {'effective_changes': ['a', ' ', 'b', 'c', 'd'], 'ineffective_changes': [], 'next_suggestion': [' e ']}
        self.assertEqual(parse_comparison_result(data), {
            'effective_changes': ['a', 'b', 'c'], 'ineffective_changes': [], 'next_suggestion': ['e'],
        })
        for bad in [[], {}, {**data, 'next_suggestion': '글자'}, {**data, 'effective_changes': [1]}]:
            with self.subTest(bad=bad), self.assertRaises(ComparisonFormatError):
                parse_comparison_result(bad)

    def test_compare_page(self):
        second = self.add(2, rest_minutes=40, rating=4)  # 나중 것을 먼저 만들어도 번호 순서로 비교한다
        first = self.add(1, ['피에 없음'])
        answer = {'effective_changes': ['건조를 늘려 좋아졌어요'], 'ineffective_changes': [], 'next_suggestion': []}
        usage = {'model': 'gpt-4o-mini', 'input_tokens': 500, 'output_tokens': 50}
        with patch('ai.services.llm.chat_json', return_value=(answer, usage)) as fake_chat:
            result = compare_page(self.page)
        self.assertEqual(result, {
            **answer, 'version_ids': [first.id, second.id], 'covered_version_count': 2,
            'model': 'gpt-4o-mini', 'prompt_version': 'comparison-v2', 'usage': usage,
        })
        self.assertEqual(fake_chat.call_args.kwargs, {'feature': 'comparison', 'account': self.user})
        system, text = fake_chat.call_args.args
        self.assertEqual(text, build_comparison_input(self.page, [first, second]))
        self.assertIn('ver1→ver2\n  바꾼 것: 건조 20분→건조 40분\n  결과: 증상 사라짐: 피에 없음 / 별점 2→별점 4\n  판정: 좋아짐', text)
        self.assertNotIn('함께 바뀜', text)  # 하나만 바꿨다
        for label in ['[버전별 기록]', '[바뀐 점]']:  # 지시서와 주문서의 칸 이름이 같아야 한다
            self.assertIn(label, system)
            self.assertIn(label, text)


class ChatToolTests(TestCase):
    """챗봇 도구 (OVENOTE-107). 가짜 검색·가짜 날씨라 GMS와 기상청을 부르지 않는다."""

    def setUp(self):
        self.me = User.objects.create_user(email='me@test.com', password='pw12345!', nickname='나')
        self.other = User.objects.create_user(email='other@test.com', password='pw12345!', nickname='남')
        self.macaron = Menu.objects.create(name='마카롱', category=Menu.Category.PASTRY)
        self.cookie = Menu.objects.create(name='쿠키', category=Menu.Category.PASTRY)
        self.mine = self.add(self.me, self.macaron, 1, ['피에 없음'], rating=2)
        self.mine2 = self.add(self.me, self.cookie, 1, ['퍼짐'], rating=4)
        self.others_public = self.add(self.other, self.macaron, 1, ['피에 없음'], is_public=True)
        self.others_private = self.add(self.other, self.macaron, 2, ['피에 없음'], is_public=False)

    def add(self, user, menu, no, tags, **kwargs):
        page, _ = BakingPage.objects.get_or_create(user=user, menu=menu, defaults={'title': f'{menu.name} 도전'})
        version = Version.objects.create(page=page, version_no=no, oven_temp=150, bake_minutes=14,
                                         rest_minutes=20, rest_type='건조', symptom_text='기록', **kwargs)
        for name in tags:
            tag, _ = SymptomTag.objects.get_or_create(menu=menu, name=name, defaults={'description': '-'})
            VersionSymptom.objects.create(version=version, tag=tag)
        return version

    def ids(self, result):
        return [v['version_id'] for v in result['versions']]

    def test_tool_list(self):
        names = [t['function']['name'] for t in TOOLS]
        self.assertEqual(names, ['search_baking_knowledge', 'get_my_bake_history', 'get_my_version_detail',
                                 'calculate_ingredient_amounts', 'get_current_weather'])

    def test_history_is_only_mine(self):
        result = run_tool('get_my_bake_history', {'limit': 5}, self.me)
        self.assertCountEqual(self.ids(result), [self.mine.id, self.mine2.id])  # 남의 공개·비공개 글 둘 다 없다
        self.assertEqual(self.ids(run_tool('get_my_bake_history', '{"menu": "마카롱"}', self.me)), [self.mine.id])
        self.assertEqual(self.ids(run_tool('get_my_bake_history', {'symptom': '퍼짐'}, self.me)), [self.mine2.id])
        self.assertEqual(run_tool('get_my_bake_history', {'menu': '식빵'}, self.me)['versions'], [])

    def test_history_summary(self):
        AIAnalysis.objects.create(version=self.mine, cause='건조 부족', improvements=['건조 20분 → 30분'],
                                  content_hash='x')
        item = run_tool('get_my_bake_history', {'menu': '마카롱'}, self.me)['versions'][0]
        self.assertEqual((item['version'], item['bake'], item['rest']), ('ver1', '설정 150℃, 14분', '건조 20분'))
        self.assertEqual((item['symptoms'], item['rating'], item['ai_cause']), (['피에 없음'], 2, '건조 부족'))
        self.assertEqual(item['symptom_text'], '기록')

    def test_history_symptom_text_is_short(self):
        self.mine.symptom_text = '비 오는 날 건조 15분만 하고 구웠어요. ' * 10
        self.mine.save()
        self.mine2.symptom_text = '  '
        self.mine2.save()
        items = {v['menu']: v for v in run_tool('get_my_bake_history', {}, self.me)['versions']}
        self.assertTrue(items['마카롱']['symptom_text'].startswith('비 오는 날 건조 15분만'))
        self.assertEqual(len(items['마카롱']['symptom_text']), 81)  # 80자 + '…'
        self.assertNotIn('symptom_text', items['쿠키'])  # 비어 있으면 넣지 않는다
        detail = run_tool('get_my_version_detail', {'version_id': self.mine.id}, self.me)
        self.assertEqual(len(detail['symptom_text']), 201)  # 자세히 보기는 그대로 200자

    def test_detail_is_only_mine(self):
        self.assertEqual(run_tool('get_my_version_detail', {'version_id': self.mine.id}, self.me)['menu'], '마카롱')
        for version_id in [self.others_public.id, self.others_private.id, 999999]:
            with self.subTest(version_id=version_id):
                self.assertEqual(run_tool('get_my_version_detail', {'version_id': version_id}, self.me),
                                 {'error': NOT_MINE})

    def test_bad_calls(self):
        bad = [('없는도구', {}), ('get_my_version_detail', {}), ('get_my_version_detail', {'version_id': '삼'}),
               ('get_my_bake_history', '{깨진 JSON'), ('get_my_bake_history', {'모르는': 1}),
               ('search_baking_knowledge', {'query': ' '}), ('search_baking_knowledge', {'query': 'a', 'source': 'x'})]
        for name, args in bad:
            with self.subTest(name=name, args=args):
                self.assertIn('error', run_tool(name, args, self.me))

    def test_search(self):
        docs = [{'id': f'd{i}', 'title': f'자료{i}', 'text': '가' * 1000} for i in range(4)]
        with patch('ai.services.rag.search_documents', return_value=docs) as fake_search:
            result = run_tool('search_baking_knowledge', {'query': '피에', 'source': 'seed'}, self.me)
        fake_search.assert_called_once_with('피에', k=4, source='팀 시드', account=self.me)  # 임베딩도 가계부에 적힌다
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), MAX_RESULT_CHARS)  # 길면 덜어 낸다
        self.assertEqual(result['documents'][0]['id'], 'd0')
        self.assertTrue(result['documents'][0]['text'].endswith('…'))

    def test_search_without_vector_db(self):
        with patch('ai.services.rag.search_documents', side_effect=rag.KnowledgeUnavailable('없음')):
            self.assertIn('error', run_tool('search_baking_knowledge', {'query': '피에'}, self.me))

    def test_weather(self):
        data = {'temperature': 3.5, 'humidity': 40, 'baseTime': 'x', 'source': 'KMA'}
        with patch('bakings.weather.current_weather', return_value=data):
            self.assertEqual(run_tool('get_current_weather', {}, self.me),
                             {'location': '서울(기본 지역)', 'temperature': 3.5, 'humidity': 40})
        from bakings.weather import WeatherUnavailable
        with patch('bakings.weather.current_weather', side_effect=WeatherUnavailable('x')):
            self.assertIn('error', run_tool('get_current_weather', {}, self.me))

    def test_search_documents_titles(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        col = chromadb.PersistentClient(path=tmp).create_collection(rag.COLLECTION, metadata={'hnsw:space': 'cosine'})
        col.add(ids=['seed::1::1', 'ncs::a::25::0', 'tb::1'],
                documents=['[마카롱] 증상: 피에 없음 - 프릴이 안 생김', 'NCS 본문', '교재 본문'],
                embeddings=[[1, 0], [0.9, 0.1], [0.8, 0.2]],
                metadatas=[{'source': '팀 시드'}, {'source': 'NCS 학습모듈', 'file': '제과_LM01_과자류제품+개발.pdf',
                                                    'page_start': 25}, {'source': '재료 교재', 'heading': '감미료'}])
        rag.get_collection.cache_clear()
        self.addCleanup(rag.get_collection.cache_clear)
        with patch.dict('os.environ', {'CHROMA_DIR': tmp}), patch('ai.services.rag.embed', return_value=[1, 0]):
            docs = rag.search_documents('피에', k=3)
            only_ncs = rag.search_documents('피에', k=3, source='NCS 학습모듈')
        self.assertEqual([d['title'] for d in docs], ['[마카롱] 피에 없음', 'NCS 과자류제품 개발 p.25', '재료 교재 · 감미료'])
        self.assertEqual([d['id'] for d in only_ncs], ['ncs::a::25::0'])


class SourceCardTests(TestCase):
    """근거 표시: 잘린 제목 대신 이 기록과 관련된 핵심 한 줄 (serializers._source_items)."""

    seed = '[마카롱] 증상: 피에 없음 - 꼬끄 아래 주름이 안 생김\n주요 원인: 머랭이 약함; 건조 부족으로 겉막이 안 생김\n개선 방법: 머랭을 단단하게; 겉이 손에 묻지 않을 때까지 건조'

    def test_seed_title_and_snippet(self):
        from ai.serializers import _source_items
        item = _source_items([self.seed], focus='건조가 부족해 겉막이 덜 생겼어요')[0]
        self.assertEqual(item['title'], '[마카롱] 피에 없음')
        self.assertEqual(item['snippet'], '원인: 건조 부족으로 겉막이 안 생김')

    def test_without_focus_first_piece(self):
        from ai.serializers import _source_items
        self.assertEqual(_source_items(['짧은 자료입니다. 둘째 문장'])[0]['snippet'], '짧은 자료입니다.')


class AnalysisV9Tests(MacaronVersionMixin, TestCase):
    """배포 후 테스트에서 찾은 문제 (v9): 직전 버전 diff, 재료 확인, 거의 성공, 참고자료 정리."""

    def add_version(self, **kw):
        fields = dict(page=self.version.page, version_no=2, ingredients=self.version.ingredients,
                      steps=self.version.steps, oven_temp=150, bake_minutes=14, rest_minutes=30,
                      rest_type=Version.RestType.DRY, symptom_text='바닥이 탐')
        fields.update(kw)
        return Version.objects.create(**fields)

    def test_previous_diff_marks_big_oven_change(self):
        from ai.services.analysis import build_analysis_input
        v2 = self.add_version(oven_temp=170)
        text = build_analysis_input(v2, [])
        self.assertIn('[직전 버전과 달라진 점]', text)
        self.assertIn('ver1 → ver2', text)
        self.assertIn('오븐 설정 150→170℃ ← 크게 바뀜', text)

    def test_big_rest_change_is_marked(self):
        from ai.services.analysis import build_analysis_input
        v2 = self.add_version(rest_minutes=60)
        self.assertIn('건조 30분→건조 60분 ← 크게 바뀜', build_analysis_input(v2, []))

    def test_previous_value_is_number_evidence(self):
        """ver1 150℃ → ver2 170℃로 올려서 탔으면 "170℃ → 160℃"는 참고자료에 160이 없어도 남는다 (시험 B)."""
        v2 = self.add_version(oven_temp=170)
        answer = {'type': 'result', 'cause': '굽는 온도가 높아 바닥이 탔어요', 'cause_variable': '굽기 온도',
                  'improvements': [{'variable': '굽기 온도', 'change': '굽기 온도 170℃ → 160℃', 'reason': '-'}]}
        with patch('ai.services.rag.search_knowledge', return_value=['자료에 숫자 없음']), \
                patch('ai.services.llm.chat_json', return_value=(answer, {'model': 'm', 'input_tokens': 1, 'output_tokens': 1})):
            result = analyze_version(v2)
        self.assertEqual(result['improvements'], ['굽기 온도 170℃ → 160℃'])
        self.assertEqual(result['dropped_improvements'], [])

    def test_first_version_has_no_diff(self):
        from ai.services.analysis import build_analysis_input
        self.assertNotIn('[직전 버전과 달라진 점]', build_analysis_input(self.version, []))

    def test_unusual_ingredients(self):
        from ai.services.analysis import build_analysis_input, unusual_ingredients
        from recipes.models import Recipe
        Recipe.objects.create(menu=self.version.page.menu, title='기본 마카롱', source_type='seed', source_name='팀',
                              ingredients=[{'name': '아몬드가루'}, {'name': '슈가파우더'}, {'name': '흰자'}, {'name': '설탕'}])
        self.version.ingredients = [{'name': '고구마', 'amount': 100, 'unit': 'g'}, {'name': '달걀흰자', 'amount': 2, 'unit': '개'},
                                    {'name': '슈거 파우더', 'amount': 90, 'unit': 'g'}]
        self.assertEqual(unusual_ingredients(self.version), ['고구마 100g'])  # 달걀흰자·슈거 파우더는 같은 재료로 본다
        self.assertIn('[재료 확인]\n이 메뉴 기본 레시피에 없는 재료: 고구마 100g', build_analysis_input(self.version, []))

    def test_no_recipe_no_ingredient_check(self):
        from ai.services.analysis import unusual_ingredients
        self.assertEqual(unusual_ingredients(self.version), [])

    def test_near_success_drops_big_temperature_change(self):
        from ai.services.analysis import check_near_success
        items = [{'variable': '굽기 온도', 'change': '굽기 온도 160℃ → 140℃', 'reason': ''},
                 {'variable': '굽기 온도', 'change': '굽기 온도 160℃ → 155℃', 'reason': ''}]
        self.version.rating = 4
        kept, dropped = check_near_success(self.version, items)
        self.assertEqual([i['change'] for i in kept], ['굽기 온도 160℃ → 155℃'])
        self.version.rating = 2
        self.assertEqual(check_near_success(self.version, items), (items, []))

    def test_uneven_heat_needs_pan_position(self):
        """원인이 열 치우침이면 온도 변경은 빠지고 팬 위치 제안만 남는다 (테스트 ver.4)."""
        from ai.services.analysis import check_cause_match
        items = [{'variable': '굽기 온도', 'change': '굽기 온도 160℃ → 150℃', 'reason': ''},
                 {'variable': '팬 위치·오븐 다루기', 'change': '굽는 중간에 팬을 180도 돌리기', 'reason': ''}]
        kept, _ = check_cause_match('열이 한쪽으로 치우쳐 한쪽만 진하게 구워졌어요', '팬 위치·오븐 다루기', items)
        self.assertEqual([i['change'] for i in kept], ['굽는 중간에 팬을 180도 돌리기'])

    def test_photo_rule_in_prompt(self):
        from ai.services.prompts import ANALYSIS_SYSTEM
        self.assertIn('태그와 상관없이 사진에 보이는 증상', ANALYSIS_SYSTEM)
        self.assertIn('사진과 글이 충돌하면 글(태그·증상 설명)을 우선해', ANALYSIS_SYSTEM)  # 사용자 결정(12/21)
        self.assertIn('충돌이 없으면 글과 사진을 함께 분석해', ANALYSIS_SYSTEM)

    def test_rating_line(self):
        from ai.services.analysis import build_version_info
        self.version.rating = 4
        self.assertIn('별점(사용자 자기평가): 4/5 ← 거의 성공', build_version_info(self.version))


class RagCleanupTests(TestCase):
    def test_clean_text(self):
        self.assertEqual(rag.clean_text('머랭\uf0b7  을\ufffd 친다\x07\n둘째 줄'), '머랭 을 친다\n둘째 줄')

    def test_other_seeds_limited_when_pinned(self):
        rag.get_collection.cache_clear()
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self.addCleanup(rag.get_collection.cache_clear)
        col = chromadb.PersistentClient(path=tmp).create_collection(rag.COLLECTION, metadata={'hnsw:space': 'cosine'})
        col.add(ids=['p', 's1', 's2', 's3', 'n'],
                documents=['고정 시드', '다른 시드1', '다른 시드2', '다른 시드3', 'NCS \uf0b7본문'],
                embeddings=[[0, 1], [1, 0], [1, 0.01], [1, 0.02], [1, 0.03]],
                metadatas=[{'source': '팀 시드', 'is_defect': True}] * 4 + [{'source': 'NCS 학습모듈', 'is_defect': True}])
        rag.get_collection.cache_clear()
        with patch.dict('os.environ', {'CHROMA_DIR': tmp}), patch('ai.services.rag.embed', return_value=[1, 0]):
            hits = rag.search_knowledge('q', k=5, pinned_ids=['p'])
        self.assertEqual(hits, ['고정 시드', '다른 시드1', 'NCS 본문'])  # 다른 시드는 1개만, 깨진 글자는 정리


class AnalysisV92Tests(MacaronVersionMixin, TestCase):
    """배포 사이트 재시험(12/21): 사진엔 윗면 갈라짐이 보이는데 태그가 없으면 답에서 빠졌다 (v9.2)."""

    USAGE = {'model': 'm', 'input_tokens': 1, 'output_tokens': 1}

    def setUp(self):
        super().setUp()
        menu = self.version.page.menu
        SymptomTag.objects.create(menu=menu, name='윗면 갈라짐', description='윗면이 갈라짐')
        SymptomTag.objects.create(menu=menu, name='기울어짐', description='피에가 한쪽으로 쏠림')

    def run_with(self, answer, photos=2, knowledge=('자료',), version=None):
        items = [(i, f'data:image/jpeg;base64,{i}') for i in range(photos)]
        with patch('ai.services.rag.search_knowledge', return_value=list(knowledge)), \
                patch('ai.services.photos.encode_photo_items', return_value=items), \
                patch('ai.services.llm.chat_json', return_value=(answer, self.USAGE)):
            return analyze_version(version or self.version)

    def test_photo_only_symptom_is_added_to_cause(self):
        answer = {'clues': [], 'photo_symptoms': ['윗면이 갈라짐', '피에 없음', '없는 증상'], 'type': 'result',
                  'cause': '건조가 부족했어요.', 'cause_variable': '건조·휴지·발효', 'improvements': []}
        result = self.run_with(answer)
        self.assertEqual(result['photo_symptoms'], ['윗면 갈라짐'])  # 태그에 있는 '피에 없음'·없는 이름은 뺀다
        self.assertEqual(result['cause'], "건조가 부족했어요. 사진에서는 태그에 없는 '윗면 갈라짐'도 보여요.")

    def test_none_answer_is_not_a_symptom(self):
        """AI가 "없음"이나 빈 글자를 쓰면 '피에 없음'으로 잘못 붙이지 않는다."""
        self.version.symptoms.clear()
        answer = {'photo_symptoms': ['없음', '', '.'], 'type': 'result',
                  'cause': '건조가 부족했어요.', 'cause_variable': '건조·휴지·발효', 'improvements': []}
        self.assertEqual(self.run_with(answer)['cause'], '건조가 부족했어요.')

    def test_already_in_cause_is_not_repeated(self):
        answer = {'photo_symptoms': ['윗면 갈라짐'], 'type': 'result',
                  'cause': '건조가 부족해 윗면 갈라짐이 생겼어요.', 'cause_variable': '건조·휴지·발효', 'improvements': []}
        self.assertEqual(self.run_with(answer)['cause'], '건조가 부족해 윗면 갈라짐이 생겼어요.')

    def test_no_photos_ignores_photo_symptoms(self):
        answer = {'photo_symptoms': ['윗면 갈라짐'], 'type': 'result',
                  'cause': '건조가 부족했어요.', 'cause_variable': '건조·휴지·발효', 'improvements': []}
        result = self.run_with(answer, photos=0)
        self.assertEqual(result['photo_symptoms'], [])
        self.assertEqual(result['cause'], '건조가 부족했어요.')

    def test_input_lists_menu_symptom_names(self):
        text = build_analysis_input(self.version, [], photo_count=2)
        self.assertIn('photo_symptoms', text)
        self.assertIn('- 윗면 갈라짐: 윗면이 갈라짐', text)  # 이름과 생김새를 같이 준다 (v9.3)
        self.assertIn('- 기울어짐: 피에가 한쪽으로 쏠림', text)

    def test_period_before_photo_sentence(self):
        from ai.services.analysis import add_photo_symptoms
        self.assertEqual(add_photo_symptoms('열이 치우쳤어요', ['윗면 갈라짐']),
                         "열이 치우쳤어요. 사진에서는 태그에 없는 '윗면 갈라짐'도 보여요.")

class AnalysisV94Tests(MacaronVersionMixin, TestCase):
    """시연 데이터 10개 시험(12/21)에서 틀린 답을 고친 것 (v9.4)."""

    def item(self, change, variable=''):
        return {'variable': variable, 'change': change, 'reason': ''}

    def test_zero_rest_is_written(self):
        self.version.rest_type, self.version.rest_minutes = '휴지', 0
        self.assertIn('휴지: 0분 (안 함)', build_analysis_input(self.version, []))
        self.version.rest_minutes = None  # 안 적은 것은 0분이 아니다
        self.assertNotIn('안 함', build_analysis_input(self.version, []))

    def test_user_words_and_causes_in_input(self):
        self.version.symptom_text = '바닥이 하얘요. 밀랍을 두껍게 바른 것 같아요.'
        self.version.additional_info = '바로 구웠어요'
        self.tag.causes = ['건조 부족', '온도 낮음']
        self.tag.save()
        text = build_analysis_input(self.version, [])
        self.assertIn('[사용자가 직접 적은 말]\n- 바닥이 하얘요.\n- 밀랍을 두껍게 바른 것 같아요.\n- 바로 구웠어요', text)
        self.assertIn('[원인 후보]\n- 사용자 짐작: 밀랍을 두껍게 바른 것 같아요.\n- 건조 부족\n- 온도 낮음', text)

    def test_opposite_fix_is_dropped(self):
        from ai.services.analysis import check_reference_fix
        fixes = ['머랭은 뿔이 살짝 휘는 단계까지만', '설탕 10~15% 줄이기', '온도 10℃ 낮추기']
        bad = [self.item('머랭을 단단한 뿔이 서는 단계까지만 휘핑하세요'), self.item('설탕 80g → 100g'),
               self.item('굽기 온도 150℃ → 160℃')]
        good = [self.item('머랭은 뿔이 휘는 정도까지만 치세요'), self.item('밀가루 20g 늘리기'),
                self.item('굽기 온도 150℃ → 140℃')]
        self.assertEqual(check_reference_fix('원인', bad + good, [], fixes), (good, bad))

    def test_fix_for_other_cause_is_dropped(self):
        from ai.services.analysis import check_reference_fix
        causes = ['버터가 반죽에 흡수됨', '버터 양 적음']
        items = [self.item('버터 양 적음 → 10g 내외로 조정하세요'), self.item('차가운 버터를 쓰세요')]
        kept, dropped = check_reference_fix('버터가 반죽에 흡수되어 동굴이 없어요', items, causes, [])
        self.assertEqual((kept, dropped), (items[1:], items[:1]))
        self.assertEqual(check_reference_fix('버터 양이 적었어요', items[:1], causes, []), (items[:1], []))

    def test_label_is_added_to_bare_numbers(self):
        from ai.services.analysis import with_label
        self.version.rest_type = '휴지'
        self.assertEqual(with_label('0분 → 30분', '휴지', self.version), '휴지 시간 0분 → 30분')
        self.assertEqual(with_label('230℃ → 220℃', '굽기 온도', self.version), '굽기 온도 230℃ → 220℃')
        self.assertEqual(with_label('건조 30분 → 50분', '건조', self.version), '건조 30분 → 50분')

    def test_same_unit(self):
        from ai.services.analysis import same_unit
        self.assertEqual(same_unit('휴지 1440분 → 48시간'), '휴지 24시간 → 48시간')
        self.assertEqual(same_unit('휴지 1시간 → 90분'), '휴지 60분 → 90분')
        for same in ['휴지 90분 → 2시간', '건조 30분 → 50분', '1시간 30분 → 2시간', '굽기 온도 150℃ → 140℃']:
            self.assertEqual(same_unit(same), same)


class EvalGradeTests(TestCase):
    def test_grade(self):
        """시험 세트 채점 (manage.py eval_analysis). GMS는 부르지 않는다."""
        from ai.management.commands.eval_analysis import grade
        case = {'expected_keywords': ['휴지'], 'expected_variable': ['건조·휴지·발효']}
        item = {'variable': '휴지', 'change': '휴지 0분 → 30분', 'reason': ''}
        good = {'type': 'result', 'cause': '휴지가 부족했어요.', 'cause_variable': '휴지', 'improvement_items': [item]}
        self.assertTrue(all(grade(case, good).values()))
        bad = grade(case, {'type': 'result', 'cause': '온도가 높음', 'cause_variable': '굽기 온도', 'improvement_items': []})
        self.assertEqual([k for k, ok in bad.items() if ok], ['clean_text'])
        self.assertEqual(grade({'expected_keywords': [], 'expected_variable': []}, {'type': 'question'}), {'cause': True})


class AnalysisV95Tests(MacaronVersionMixin, TestCase):
    """고구마·감자·박력분 마카롱이 "건조 부족"으로 나온 것 고치기 (v9.5, 배포 사이트 versions/41)."""

    def setUp(self):
        super().setUp()
        from recipes.models import Recipe
        for i, extra in enumerate(['물', '바닐라', '색소']):
            Recipe.objects.create(menu=self.version.page.menu, title=f'마카롱 {i}', source_type='seed', source_name='팀',
                                  ingredients=[{'name': '아몬드가루'}, {'name': '슈가파우더'}, {'name': '달걀흰자'},
                                               {'name': '설탕'}, {'name': extra}, {'name': '[크림]버터'}])
        self.version.ingredients = [{'name': '고구마', 'amount': 100, 'unit': 'g'}, {'name': '감자', 'amount': 100, 'unit': 'g'},
                                    {'name': '박력분', 'amount': 80, 'unit': 'g'}]

    def test_missing_core(self):
        from ai.services.analysis import missing_core_ingredients
        self.assertEqual(missing_core_ingredients(self.version), ['달걀흰자', '설탕', '슈가파우더', '아몬드가루'])
        self.version.ingredients = [{'name': '아몬드 분말'}, {'name': '흰자'}, {'name': '설탕'}]  # 1개만 빠짐: 적다 만 것일 수 있다
        self.assertEqual(missing_core_ingredients(self.version), [])
        self.version.ingredients = []  # 재료를 안 적었으면 검사하지 않는다
        self.assertEqual(missing_core_ingredients(self.version), [])

    def test_candidate_goes_first(self):
        self.tag.causes = ['건조 부족']
        self.tag.save()
        text = build_analysis_input(self.version, [])
        self.assertIn('[원인 후보]\n- 재료·배합: 기본 재료(달걀흰자, 설탕, 슈가파우더, 아몬드가루)가 빠짐. '
                      '기본 레시피에 없는 고구마, 감자, 박력분이(가) 들어감\n- 건조 부족', text)
        self.version.ingredients = [{'name': '아몬드가루'}, {'name': '슈가파우더'}, {'name': '흰자'}, {'name': '말차가루'}]
        self.assertIn('- 건조 부족\n- 재료·배합: 기본 레시피에 없는 재료(말차가루)가 들어감', build_analysis_input(self.version, []))

    def test_warning_when_ai_misses_ingredients(self):
        from ai.services.analysis import add_ingredient_warning
        warned = add_ingredient_warning('건조가 부족했어요.', '건조', self.version)
        self.assertTrue(warned.startswith('재료가 이 메뉴와 맞지 않아요(빠진 기본 재료: 달걀흰자, 설탕, 슈가파우더, 아몬드가루). 건조'))
        self.assertEqual(add_ingredient_warning('재료가 달라요.', '재료·배합', self.version), '재료가 달라요.')
        self.version.ingredients = [{'name': '아몬드가루'}]  # 적다 만 기록: 이상한 재료가 없으면 경고하지 않는다
        self.assertEqual(add_ingredient_warning('건조가 부족했어요.', '건조', self.version), '건조가 부족했어요.')

    def test_chiffon_false_alarm(self):
        """배포 시험(12/22): 달걀 4개를 적은 시폰에 '빠진 기본 재료: 노른자, 물, 바닐라, 베이킹파우더, 소금, 흰자'가 붙었다 (v9.7)."""
        from ai.services.analysis import add_ingredient_warning, missing_core_ingredients
        from recipes.models import Recipe
        menu = Menu.objects.create(name='시폰케이크', category=Menu.Category.PASTRY)
        for extra in ['바닐라', '베이킹파우더', '레몬즙']:
            Recipe.objects.create(menu=menu, title=f'시폰 {extra}', source_type='seed', source_name='팀',
                                  ingredients=[{'name': n} for n in ['박력분', '노른자', '흰자', '설탕', '식용유', '물', '소금', extra]])
        page = BakingPage.objects.create(user=self.user, menu=menu, title='시폰')
        v = Version.objects.create(page=page, version_no=1, oven_temp=170, bake_minutes=35, symptom_text='꺼짐',
                                   ingredients=[{'name': n} for n in ['박력분', '달걀', '설탕', '식용유', '우유']])
        self.assertEqual(missing_core_ingredients(v), [])
        self.assertEqual(add_ingredient_warning('뒤집지 않았어요.', '팬 위치·오븐 다루기', v), '뒤집지 않았어요.')


class AnalysisModelTests(TestCase):
    """실패 분석만 gpt-6-luna (v9.6). GMS는 부르지 않는다."""

    def test_analysis_model_ignores_gms_chat_model(self):
        from .services.llm import analysis_model
        with patch.dict('os.environ', {'GMS_CHAT_MODEL': 'gpt-4o-mini', 'ANALYSIS_MODEL': ''}), \
                patch('ai.services.llm.dotenv_values', return_value={}):
            self.assertEqual(analysis_model(), 'gpt-6-luna')
        with patch.dict('os.environ', {'ANALYSIS_MODEL': 'model-x'}):
            self.assertEqual(analysis_model(), 'model-x')

    def test_no_temperature_for_luna(self):
        from .services import llm
        res = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"a": 1}'))],
                              usage=SimpleNamespace(prompt_tokens=10, completion_tokens=2))
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=MagicMock(return_value=res))))
        with patch.object(llm, 'get_client', return_value=client):
            llm.chat_json('s', 'u', 'gpt-6-luna')
            self.assertNotIn('temperature', client.chat.completions.create.call_args.kwargs)
            llm.chat_json('s', 'u', 'gpt-4o-mini')
            self.assertEqual(client.chat.completions.create.call_args.kwargs['temperature'], 0.2)
        self.assertEqual(LlmUsage.objects.filter(model='gpt-6-luna').get().credits, Decimal('0.020'))


class AnalysisV98Tests(MacaronVersionMixin, TestCase):
    """v9.8: 숫자 근거 검사·빈자리 채우기를 빼고, 맞는 제안이 빠지던 검사를 고친 것."""

    def test_number_without_evidence_is_kept(self):
        """gpt-6-luna 시험(12/22)에서 '물 150g → 225g'처럼 맞는 제안이 숫자 근거가 없다고 빠졌다."""
        answer = {'type': 'result', 'cause': '건조가 부족했어요', 'cause_variable': '건조·휴지·발효',
                  'improvements': [{'variable': '건조·휴지·발효', 'change': '건조 30분 → 45분', 'reason': '-'}]}
        with patch('ai.services.rag.search_knowledge', return_value=['자료에 숫자 없음']), \
                patch('ai.services.llm.chat_json', return_value=(answer, {'model': 'm', 'input_tokens': 1, 'output_tokens': 1})):
            result = analyze_version(self.version)
        self.assertEqual(result['improvements'], ['건조 30분 → 45분'])
        self.assertEqual(result['dropped_improvements'], [])

    def test_shaping_fix_is_kept(self):
        """배포 시험: 소금빵 원인 '끝 봉합 부족'의 '끝을 아래로 두고 단단히 말기'가 빠졌다."""
        from ai.services.analysis import check_cause_match
        items = [{'variable': '', 'change': '끝을 아래로 두고 단단히 말기', 'reason': ''},
                 {'variable': '', 'change': '설탕 80g → 70g', 'reason': ''}]
        kept, dropped = check_cause_match('말 때 끝 봉합이 부족했어요', '반죽·머랭 다루기', items)
        self.assertEqual([i['change'] for i in kept], ['끝을 아래로 두고 단단히 말기'])
        kept, _ = check_cause_match('맨 아래 칸에서 구워 탔어요', '팬 위치·오븐 다루기',
                                    [{'variable': '', 'change': '이렇게 해 보세요', 'reason': ''}])
        self.assertEqual(len(kept), 1)  # 변수를 모르는 제안은 남긴다

    def test_question_mentions_photo_symptoms(self):
        SymptomTag.objects.create(menu=self.version.page.menu, name='윗면 갈라짐', description='윗면이 갈라짐')
        answer = {'type': 'question', 'question': '건조는 얼마나 하셨나요?', 'photo_symptoms': ['윗면 갈라짐']}
        with patch('ai.services.rag.search_knowledge', return_value=[]), \
                patch('ai.services.photos.encode_photo_items', return_value=[(1, 'data:image/jpeg;base64,AA')]), \
                patch('ai.services.llm.chat_json', return_value=(answer, {'model': 'm', 'input_tokens': 1, 'output_tokens': 1})):
            result = analyze_version(self.version)
        self.assertEqual(result['question'], "사진에서는 태그에 없는 '윗면 갈라짐'도 보여요. 건조는 얼마나 하셨나요?")
