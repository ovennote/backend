"""챗봇 대화 저장·요약 테스트 (OVENOTE-161).

GMS는 부르지 않는다: ai.services.llm.chat_json을 가짜로 바꾸거나 LLM_MOCK을 쓴다.
"""
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from config.test_security import rates

from .chat_summary import SUMMARY_MAX_LENGTH, build_summary_input, parse_summary
from .models import ChatMessage, ChatSession, LlmUsage
from .services.llm import LLMError

User = get_user_model()
CHAT_JSON = 'ai.services.llm.chat_json'
USAGE = {'model': 'gpt-4o-mini', 'input_tokens': 500, 'output_tokens': 60}
ANSWER = {'title': '마카롱 피에가 안 생길 때', 'summary': '건조를 30분에서 50분으로 늘려 보라고 했어요.'}
DASHBOARD = reverse('dashboard:dashboard')
SESSIONS = reverse('ai:chat-sessions')


def save_url(session_id):
    return reverse('ai:chat-session-save', args=[session_id])


class SummaryHelperTests(SimpleTestCase):
    def test_input_keeps_order_and_speakers(self):
        messages = [ChatMessage(role='user', content='피에가  안 생겨요'), ChatMessage(role='assistant', content='건조를\n늘려요')]
        self.assertEqual(build_summary_input(messages), '[대화]\n나: 피에가 안 생겨요\n몽실이: 건조를 늘려요')

    def test_input_keeps_last_30(self):
        messages = [ChatMessage(role='user', content=f'질문{i}') for i in range(35)]
        lines = build_summary_input(messages).split('\n')
        self.assertEqual((len(lines), lines[1]), (31, '나: 질문5'))

    def test_parse(self):
        self.assertEqual(parse_summary(ANSWER), ANSWER)
        self.assertEqual(parse_summary({'summary': ' 요약 '}), {'summary': '요약', 'title': ''})
        self.assertEqual(len(parse_summary({'summary': '가' * 500})['summary']), SUMMARY_MAX_LENGTH)
        for bad in [None, [], {'summary': ' '}, {'title': 'x'}, {'summary': 3}]:
            with self.assertRaises(ValueError):
                parse_summary(bad)


@override_settings(LLM_MOCK='')
class ChatSaveApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='b@example.com', password='pw', nickname='유정')
        self.session = self.make_session(self.user, '마카롱 피에가 안 생겨요')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def make_session(self, user, question, answers=1):
        session = ChatSession.objects.create(user=user, title=question[:20])
        for _ in range(answers):
            ChatMessage.objects.create(session=session, role='user', content=question)
            ChatMessage.objects.create(session=session, role='assistant', content='건조를 늘려 보세요')
        return session

    def save(self, session=None, answer=ANSWER):
        with mock.patch(CHAT_JSON, return_value=(answer, USAGE)) as chat:
            res = self.client.post(save_url((session or self.session).pk))
        return res, chat

    def test_save_summarizes_and_stores(self):
        res, chat = self.save()
        self.assertEqual(res.status_code, 200)
        chat.assert_called_once()
        self.assertEqual(chat.call_args.kwargs['feature'], 'summary')
        self.assertIn('나: 마카롱 피에가 안 생겨요', chat.call_args.args[1])
        body = res.json()
        self.assertEqual((body['sessionId'], body['title'], body['summary']),
                         (self.session.pk, ANSWER['title'], ANSWER['summary']))
        self.assertEqual(body['messageCount'], 2)
        self.session.refresh_from_db()
        self.assertIsNotNone(self.session.saved_at)

    def test_saving_again_without_new_messages_reuses_summary(self):
        self.save()
        res, chat = self.save()
        self.assertEqual(res.status_code, 200)
        chat.assert_not_called()

    def test_new_messages_after_saving_resummarize(self):
        self.save()
        later = timezone.now() + timedelta(minutes=1)
        ChatMessage.objects.create(session=self.session, role='user', content='온도는요?', created_at=later)
        res, chat = self.save(answer={**ANSWER, 'summary': '온도도 물었어요.'})
        chat.assert_called_once()
        self.assertEqual(res.json()['summary'], '온도도 물었어요.')

    def test_empty_session(self):
        empty = ChatSession.objects.create(user=self.user)
        res, chat = self.save(empty)
        self.assertEqual((res.status_code, res.json()['code']), (400, 'CHAT_EMPTY'))
        chat.assert_not_called()

    def test_others_session_is_404(self):
        theirs = self.make_session(self.other, '남의 질문')
        res, chat = self.save(theirs)
        self.assertEqual((res.status_code, res.json()['code']), (404, 'CHAT_SESSION_NOT_FOUND'))
        chat.assert_not_called()
        self.assertEqual(APIClient().post(save_url(self.session.pk)).status_code, 401)

    def test_llm_retries_once_then_502(self):
        with mock.patch(CHAT_JSON, side_effect=[LLMError('timeout'), (ANSWER, USAGE)]) as chat:
            res = self.client.post(save_url(self.session.pk))
        self.assertEqual((res.status_code, chat.call_count), (200, 2))

        ChatSession.objects.filter(pk=self.session.pk).update(saved_at=None, summary='')
        with mock.patch(CHAT_JSON, return_value=({'summary': ''}, USAGE)) as chat:
            res = self.client.post(save_url(self.session.pk))
        self.assertEqual((res.status_code, res.json()['code'], chat.call_count), (502, 'LLM_ERROR', 2))
        self.session.refresh_from_db()
        self.assertIsNone(self.session.saved_at)

    def test_in_progress_lock(self):
        cache.add(f'chat-save:{self.session.pk}', 1, 60)
        res, chat = self.save()
        self.assertEqual((res.status_code, res.json()['code']), (409, 'CHAT_SAVE_IN_PROGRESS'))
        chat.assert_not_called()

    @rates(ai_analysis='1/min')
    def test_throttled(self):
        self.save()
        other = self.make_session(self.user, '두 번째')
        res, _ = self.save(other)
        self.assertEqual(res.status_code, 429)

    def test_unsave_keeps_conversation(self):
        self.save()
        res = self.client.delete(save_url(self.session.pk))
        self.assertEqual(res.status_code, 204)
        self.session.refresh_from_db()
        self.assertEqual((self.session.saved_at, self.session.summary), (None, ''))
        self.assertEqual(self.session.messages.count(), 2)  # 대화는 그대로

    def test_list_saved_only(self):
        unsaved = self.make_session(self.user, '저장 안 한 대화')
        self.save()
        items = self.client.get(SESSIONS, {'saved': 'true'}).json()['items']
        self.assertEqual([i['sessionId'] for i in items], [self.session.pk])
        self.assertEqual(items[0]['summary'], ANSWER['summary'])
        everything = self.client.get(SESSIONS).json()['items']
        self.assertEqual({i['sessionId'] for i in everything}, {self.session.pk, unsaved.pk})
        self.assertIsNone(next(i for i in everything if i['sessionId'] == unsaved.pk)['savedAt'])

    def test_dashboard_shows_latest_three(self):
        self.assertEqual(self.client.get(DASHBOARD).json()['savedChats'], [])
        sessions = [self.session] + [self.make_session(self.user, f'질문 {n}') for n in range(3)]
        for n, session in enumerate(sessions):
            self.save(session, answer={'title': f'주제 {n}', 'summary': f'요약 {n}'})
            ChatSession.objects.filter(pk=session.pk).update(saved_at=timezone.now() + timedelta(minutes=n))
        self.make_session(self.user, '저장 안 함')
        self.make_session(self.other, '남의 대화')  # 남의 것은 세지 않음
        body = self.client.get(DASHBOARD).json()
        self.assertEqual(body['savedChatCount'], 4)
        self.assertEqual([c['title'] for c in body['savedChats']], ['주제 3', '주제 2', '주제 1'])
        self.assertEqual(body['savedChats'][0]['messageCount'], 2)


@override_settings(LLM_MOCK='result')
class ChatSaveMockTests(TestCase):
    def test_mock_summary_costs_nothing(self):
        user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        session = ChatSession.objects.create(user=user)
        ChatMessage.objects.create(session=session, role='user', content='쿠키가 퍼져요')
        ChatMessage.objects.create(session=session, role='assistant', content='버터를 차갑게')
        client = APIClient()
        client.force_authenticate(user)
        with mock.patch(CHAT_JSON) as chat:
            res = client.post(save_url(session.pk))
        chat.assert_not_called()
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['summary'].startswith('[테스트 요약]'))
        self.assertEqual(res.json()['title'], '쿠키가 퍼져요')
        self.assertFalse(LlmUsage.objects.exists())
