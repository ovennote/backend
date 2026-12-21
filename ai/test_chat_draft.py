"""챗봇 대화 → 기록 초안 값 제안 테스트 (OVENOTE-164).

GMS는 부르지 않는다: ai.services.llm.chat_json을 가짜로 바꾸거나 LLM_MOCK을 쓴다.
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from bakings.models import BakingPage, Menu, Version

from .chat_draft import DRAFT_MAX_SUGGESTIONS, DRAFT_REASON_MAX, build_draft_input, parse_draft
from .models import ChatMessage, ChatSession
from .services.llm import LLMError

User = get_user_model()
CHAT_JSON = 'ai.services.llm.chat_json'
USAGE = {'model': 'gpt-4o-mini', 'input_tokens': 500, 'output_tokens': 80}
INGREDIENTS = [{'name': '버터', 'amount': 100, 'unit': 'g'}, {'name': '설탕', 'amount': 80, 'unit': 'g'},
               {'name': '소금', 'amount': None, 'unit': ''}]
ANSWER = {
    'bake': {'ovenTemp': {'value': 165, 'reason': '퍼짐을 줄이려고 낮춰요'},
             'restMinutes': {'value': 30, 'reason': '버터를 굳혀요'},
             'restType': {'value': '휴지', 'reason': '냉장 휴지예요'}},
    'ingredients': [{'name': '버터', 'amount': 90, 'unit': 'g', 'reason': '조금 줄여요'}],
}


def url(session_id):
    return reverse('ai:chat-record-draft', args=[session_id])


def version(**fields):
    defaults = {'version_no': 2, 'oven_temp': 175, 'bake_minutes': 12, 'rest_minutes': None, 'rest_type': '',
                'ingredients': INGREDIENTS}
    defaults.update(fields)
    return Version(**defaults)


class DraftHelperTests(SimpleTestCase):
    def test_input_has_record_and_dialogue(self):
        messages = [ChatMessage(role='user', content='쿠키가  퍼져요'), ChatMessage(role='assistant', content='165℃로')]
        text = build_draft_input(messages, version())
        self.assertIn('[지금 기록]\nver.2\n굽기: 설정 175℃ · 12분 · 휴지 없음\n재료: 버터 100g, 설탕 80g, 소금', text)
        self.assertTrue(text.endswith('[대화]\n나: 쿠키가 퍼져요\n몽실이: 165℃로'))
        self.assertIn('없음 (첫 기록)', build_draft_input(messages, None))

    def test_parse_compares_with_base(self):
        got = parse_draft(ANSWER, version())
        self.assertEqual([(s['field'], s['before'], s['after']) for s in got], [
            ('ovenTemp', 175, 165), ('restMinutes', None, 30), ('restType', None, '휴지'), ('버터', 100, 90),
        ])
        self.assertEqual(got[0], {'kind': 'bake', 'field': 'ovenTemp', 'label': '굽기 온도', 'unit': '℃',
                                  'before': 175, 'beforeUnit': '℃', 'after': 165, 'reason': '퍼짐을 줄이려고 낮춰요'})
        self.assertEqual(got[3]['kind'], 'ingredient')

    def test_parse_drops_bad_or_same_items(self):
        data = {
            'bake': {'ovenTemp': {'value': 175}, 'bakeMinutes': {'value': 0}, 'restMinutes': {'value': 'abc'},
                     'restType': {'value': '냉동'}},
            'ingredients': [
                {'name': '설탕', 'amount': 80, 'unit': 'g'},           # 그대로
                {'name': '', 'amount': 3}, {'name': '물', 'amount': -1}, {'name': '우유'},
                {'name': '가' * 51, 'amount': 1}, 'x',
                {'name': '버터', 'amount': '95'},                       # 단위 빠짐 → 지금 단위
                {'name': '버터', 'amount': 80, 'unit': 'g'},             # 같은 재료 두 번 → 앞의 것
                {'name': '바닐라', 'amount': 2, 'unit': 'ml'},           # 새 재료
            ],
        }
        got = parse_draft(data, version())
        self.assertEqual([(s['field'], s['before'], s['after'], s['unit']) for s in got],
                         [('버터', 100, 95, 'g'), ('바닐라', None, 2, 'ml')])
        self.assertEqual(got[1]['beforeUnit'], '')

    def test_parse_limits_and_shape(self):
        many = {'ingredients': [{'name': f'재료{i}', 'amount': i, 'reason': '가' * 200} for i in range(20)]}
        got = parse_draft(many, None)
        self.assertEqual(len(got), DRAFT_MAX_SUGGESTIONS)
        self.assertEqual(len(got[0]['reason']), DRAFT_REASON_MAX)
        self.assertEqual(parse_draft({'bake': {}, 'ingredients': []}, None), [])
        self.assertEqual(parse_draft({'bake': {'ovenTemp': {'value': 160.0}}}, None)[0]['after'], 160)
        for bad in [None, [], {'bake': []}, {'ingredients': {}}]:
            with self.assertRaises(ValueError):
                parse_draft(bad, None)


@override_settings(LLM_MOCK='')
class ChatDraftApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='b@example.com', password='pw', nickname='유정')
        menu = Menu.objects.create(name='쿠키', category='제과')
        self.page = BakingPage.objects.create(user=self.user, menu=menu, title='쿠키 연습')
        for no, temp in [(1, 180), (2, 175)]:
            Version.objects.create(page=self.page, version_no=no, oven_temp=temp, bake_minutes=12,
                                   ingredients=INGREDIENTS)
        self.latest = self.page.versions.get(version_no=2)
        self.session = ChatSession.objects.create(user=self.user, title='쿠키가 퍼져요')
        self.say('쿠키가 퍼져요', '165℃로 낮추고 30분 휴지해 보세요')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def say(self, question, answer, session=None):
        session = session or self.session
        ChatMessage.objects.create(session=session, role='user', content=question)
        return ChatMessage.objects.create(session=session, role='assistant', content=answer)

    def post(self, body=None, answer=ANSWER, session=None, **patch):
        patch = patch or {'return_value': (answer, USAGE)}
        with mock.patch(CHAT_JSON, **patch) as chat:
            res = self.client.post(url((session or self.session).pk), body or {}, format='json')
        return res, chat

    def test_suggests_against_latest_version_of_page(self):
        res, chat = self.post({'pageId': self.page.pk})
        self.assertEqual(res.status_code, 200)
        chat.assert_called_once()
        self.assertEqual(chat.call_args.kwargs['feature'], 'draft')
        self.assertIn('ver.2', chat.call_args.args[1])
        self.assertIn('나: 쿠키가 퍼져요', chat.call_args.args[1])
        body = res.json()
        self.assertEqual((body['sessionId'], body['baseVersionId'], body['baseVersionNo']),
                         (self.session.pk, self.latest.pk, 2))
        self.assertEqual([(s['field'], s['before'], s['after']) for s in body['suggestions']],
                         [('ovenTemp', 175, 165), ('restMinutes', None, 30), ('restType', None, '휴지'),
                          ('버터', 100, 90)])

    def test_without_page_uses_session_version_or_none(self):
        res, _ = self.post()
        self.assertEqual((res.json()['baseVersionId'], res.json()['suggestions'][0]['before']), (None, None))
        self.session.version = self.page.versions.get(version_no=1)
        self.session.save()
        cache.clear()
        res, _ = self.post()
        self.assertEqual((res.json()['baseVersionNo'], res.json()['suggestions'][0]['before']), (1, 180))

    def test_new_page_without_versions(self):
        empty = BakingPage.objects.create(user=self.user, menu=self.page.menu, title='새 페이지')
        res, chat = self.post({'pageId': empty.pk})
        self.assertEqual((res.status_code, res.json()['baseVersionId']), (200, None))
        self.assertIn('없음 (첫 기록)', chat.call_args.args[1])

    def test_cached_until_new_message_or_version_edit(self):
        self.post({'pageId': self.page.pk})
        _, chat = self.post({'pageId': self.page.pk})
        chat.assert_not_called()
        self.say('버터도 줄일까요?', '90g으로 줄여 보세요')
        _, chat = self.post({'pageId': self.page.pk})
        chat.assert_called_once()
        self.latest.oven_temp = 170
        self.latest.save()
        res, chat = self.post({'pageId': self.page.pk})
        chat.assert_called_once()
        self.assertEqual(res.json()['suggestions'][0]['before'], 170)

    def test_retry_then_502(self):
        res, chat = self.post({'pageId': self.page.pk}, side_effect=[LLMError('x'), (ANSWER, USAGE)])
        self.assertEqual((res.status_code, chat.call_count), (200, 2))
        cache.clear()
        res, chat = self.post({'pageId': self.page.pk}, return_value=({'bake': []}, USAGE))
        self.assertEqual((res.status_code, res.json()['code'], chat.call_count), (502, 'LLM_ERROR', 2))

    def test_empty_conversation(self):
        empty = ChatSession.objects.create(user=self.user)
        res, chat = self.post(session=empty)
        self.assertEqual((res.status_code, res.json()['code']), (400, 'CHAT_EMPTY'))
        chat.assert_not_called()

    def test_others_session_and_page(self):
        others = ChatSession.objects.create(user=self.other)
        self.say('남의 대화', '답', session=others)
        res, _ = self.post(session=others)
        self.assertEqual((res.status_code, res.json()['code']), (404, 'CHAT_SESSION_NOT_FOUND'))
        their_page = BakingPage.objects.create(user=self.other, menu=self.page.menu, title='남의 페이지')
        res, chat = self.post({'pageId': their_page.pk})
        self.assertEqual((res.status_code, res.json()['code']), (403, 'NOT_PAGE_OWNER'))
        res, _ = self.post({'pageId': 999999})
        self.assertEqual((res.status_code, res.json()['code']), (404, 'PAGE_NOT_FOUND'))
        chat.assert_not_called()

    def test_lock_conflict(self):
        cache.add(f'chat-draft-lock:{self.session.pk}', 1, 60)
        res, chat = self.post({'pageId': self.page.pk})
        self.assertEqual((res.status_code, res.json()['code']), (409, 'CHAT_DRAFT_IN_PROGRESS'))
        chat.assert_not_called()

    def test_get_one_session(self):
        self.session.summary = '온도를 낮추기로 했어요.'
        self.session.save()
        res = self.client.get(reverse('ai:chat-session', args=[self.session.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertEqual((res.json()['sessionId'], res.json()['summary']), (self.session.pk, '온도를 낮추기로 했어요.'))
        others = ChatSession.objects.create(user=self.other)
        res = self.client.get(reverse('ai:chat-session', args=[others.pk]))
        self.assertEqual((res.status_code, res.json()['code']), (404, 'CHAT_SESSION_NOT_FOUND'))

    def test_login_required(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post(url(self.session.pk), {}, format='json').status_code, 401)

    @override_settings(LLM_MOCK='result')
    def test_mock_mode_makes_test_suggestions(self):
        res, chat = self.post({'pageId': self.page.pk})
        chat.assert_not_called()
        got = [(s['field'], s['before'], s['after']) for s in res.json()['suggestions']]
        self.assertEqual(got, [('ovenTemp', 175, 165), ('restMinutes', None, 30), ('restType', None, '휴지'),
                               ('버터', 100, 90)])
        self.assertTrue(res.json()['suggestions'][0]['reason'].startswith('[테스트 제안]'))
