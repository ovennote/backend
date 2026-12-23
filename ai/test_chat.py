"""베이킹 챗봇 API 테스트 (OVENOTE-108, API 명세 14장).

GMS는 부르지 않는다: LLM_MOCK을 쓰거나, GMS 클라이언트를 가짜 스트림으로 바꾼다.
"""
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import BakingProfile, OvenProfile
from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionSymptom

from .chat import build_messages, day_start
from .models import ChatMessage, ChatSession, LlmUsage

User = get_user_model()
SESSIONS = reverse('ai:chat-sessions')


def session_url(session_id):
    return reverse('ai:chat-session', args=[session_id])


def messages_url(session_id):
    return reverse('ai:chat-messages', args=[session_id])


def read_events(response):
    """SSE 응답을 [(event, data)]로."""
    body = b''.join(response.streaming_content).decode('utf-8')
    events = []
    for block in body.strip().split('\n\n'):
        lines = dict(line.split(': ', 1) for line in block.split('\n'))
        events.append((lines['event'], json.loads(lines['data'])))
    return events


def fake_stream(*texts, usage=(1000, 50)):
    """openai 스트리밍 조각 흉내. 마지막 조각에 토큰 수가 온다."""
    chunks = [SimpleNamespace(usage=None, choices=[SimpleNamespace(delta=SimpleNamespace(content=t))])
              for t in texts]
    chunks.append(SimpleNamespace(usage=SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1]),
                                  choices=[]))
    return iter(chunks)


class ChatTestBase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='b@example.com', password='pw', nickname='유정')
        menu = Menu.objects.create(name='초코칩 쿠키', category='제과')
        tag = SymptomTag.objects.create(menu=menu, name='퍼짐', description='너무 퍼짐')
        self.page = BakingPage.objects.create(user=self.user, menu=menu, title='초코칩 쿠키 연구')
        self.version = Version.objects.create(
            page=self.page, version_no=1, oven_temp=170, bake_minutes=12, symptom_text='많이 퍼졌어요',
            ingredients=[{'name': '버터', 'amount': 100, 'unit': 'g'}], is_public=False,
        )
        VersionSymptom.objects.create(version=self.version, tag=tag)
        other_page = BakingPage.objects.create(user=self.other, menu=menu, title='유정의 쿠키')
        self.other_public = Version.objects.create(
            page=other_page, version_no=1, oven_temp=180, bake_minutes=10, symptom_text='탔어요', is_public=True,
        )
        self.other_private = Version.objects.create(
            page=other_page, version_no=2, oven_temp=180, bake_minutes=10, symptom_text='탔어요', is_public=False,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def start(self, **body):
        res = self.client.post(SESSIONS, body, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        return res.json()['sessionId']

    def send(self, session_id, content='반죽이 너무 부드러운데 지금 구워도 될까?', **headers):
        return self.client.post(messages_url(session_id), {'content': content}, format='json', **headers)


class SessionTests(ChatTestBase):
    def test_start_without_version(self):
        res = self.client.post(SESSIONS, {}, format='json')
        self.assertEqual(res.status_code, 201)
        self.assertEqual(set(res.json()), {'sessionId', 'versionId', 'createdAt'})
        self.assertIsNone(res.json()['versionId'])

    def test_start_with_own_private_version(self):
        res = self.client.post(SESSIONS, {'versionId': self.version.pk}, format='json')
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()['versionId'], self.version.pk)

    def test_others_version_is_403_and_hidden_one_is_404(self):
        res = self.client.post(SESSIONS, {'versionId': self.other_public.pk}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.json()['code'], 'NOT_VERSION_OWNER')
        for version_id in (self.other_private.pk, 99999):
            res = self.client.post(SESSIONS, {'versionId': version_id}, format='json')
            self.assertEqual(res.status_code, 404)
            self.assertEqual(res.json()['code'], 'VERSION_NOT_FOUND')
        self.assertFalse(ChatSession.objects.exists())

    def test_login_required(self):
        anon = APIClient()
        self.assertEqual(anon.post(SESSIONS, {}, format='json').status_code, 401)
        self.assertEqual(anon.get(SESSIONS).status_code, 401)

    def test_list_is_mine_and_recent_first(self):
        old = ChatSession.objects.create(user=self.user, title='예전 대화',
                                         last_message_at=timezone.now() - timedelta(days=1))
        new = ChatSession.objects.create(user=self.user, title='오늘 대화', version=self.version)
        ChatSession.objects.create(user=self.other, title='남의 대화')
        res = self.client.get(SESSIONS)
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body['total'], 2)
        self.assertEqual([i['sessionId'] for i in body['items']], [new.pk, old.pk])
        self.assertEqual(body['items'][0], {
            'sessionId': new.pk, 'title': '오늘 대화', 'versionId': self.version.pk,
            'lastMessageAt': body['items'][0]['lastMessageAt'], 'summary': '', 'savedAt': None,
        })

    def test_delete_own_session_only(self):
        mine = ChatSession.objects.create(user=self.user)
        ChatMessage.objects.create(session=mine, role='user', content='안녕')
        theirs = ChatSession.objects.create(user=self.other)
        self.assertEqual(self.client.delete(session_url(theirs.pk)).status_code, 404)
        self.assertEqual(self.client.delete(session_url(mine.pk)).status_code, 204)
        self.assertFalse(ChatSession.objects.filter(pk=mine.pk).exists())
        self.assertFalse(ChatMessage.objects.exists())
        self.assertTrue(ChatSession.objects.filter(pk=theirs.pk).exists())

    def test_version_delete_keeps_session(self):
        session_id = self.start(versionId=self.version.pk)
        self.version.delete()
        session = ChatSession.objects.get(pk=session_id)
        self.assertIsNone(session.version_id)


@override_settings(LLM_MOCK='result')
class MessageStreamTests(ChatTestBase):
    def test_stream_saves_question_and_answer(self):
        session_id = self.start(versionId=self.version.pk)
        res = self.send(session_id)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res['Content-Type'].startswith('text/event-stream'))
        self.assertEqual(res['Cache-Control'], 'no-cache')
        events = read_events(res)
        kinds = [e for e, _ in events]
        self.assertGreater(kinds.count('delta'), 1)
        self.assertEqual(kinds[-2:], ['meta', 'done'])
        answer = ''.join(d['text'] for e, d in events if e == 'delta')
        self.assertIn('[테스트 응답]', answer)
        self.assertIn('초코칩 쿠키 연구 ver.1', answer)  # 굽는 중 모드: 보고 있는 기록을 안다

        meta = events[-2][1]
        self.assertEqual(meta['sources'], [])
        self.assertEqual(meta['usedTools'], [])
        user_msg, reply = ChatMessage.objects.filter(session_id=session_id)
        self.assertEqual((user_msg.role, user_msg.content), ('user', '반죽이 너무 부드러운데 지금 구워도 될까?'))
        self.assertEqual((reply.role, reply.content, reply.pk), ('assistant', answer, meta['messageId']))
        session = ChatSession.objects.get(pk=session_id)
        self.assertEqual(session.title, '반죽이 너무 부드러운데 지금 구워도 될까?')
        self.assertEqual(session.last_message_at, reply.created_at)

    def test_browser_accept_header(self):
        # 브라우저 fetch는 Accept: text/event-stream으로 보낸다 → 406이 아니라 스트림
        session_id = self.start()
        res = self.send(session_id, HTTP_ACCEPT='text/event-stream')
        self.assertEqual(res.status_code, 200)
        self.assertEqual([e for e, _ in read_events(res)][-2:], ['meta', 'done'])

    @override_settings(CHAT_DAILY_LIMIT=0)
    def test_error_before_stream_is_json_even_for_sse_accept(self):
        session_id = self.start()
        res = self.send(session_id, HTTP_ACCEPT='text/event-stream')
        self.assertEqual(res.status_code, 429)
        self.assertEqual(json.loads(res.content)['code'], 'CHAT_LIMIT_EXCEEDED')
        res = self.send(session_id, '', HTTP_ACCEPT='text/event-stream')
        self.assertEqual(res.status_code, 400)
        self.assertIn('content', json.loads(res.content))

    def test_title_is_first_question_trimmed(self):
        session_id = self.start()
        read_events(self.send(session_id, '가' * 60))
        read_events(self.send(session_id, '두 번째 질문'))
        title = ChatSession.objects.get(pk=session_id).title
        self.assertEqual(title, '가' * 40 + '…')

    def test_history_in_order(self):
        session_id = self.start()
        read_events(self.send(session_id, '첫 질문'))
        read_events(self.send(session_id, '두 번째 질문'))
        res = self.client.get(messages_url(session_id))
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body['total'], 4)
        self.assertEqual([m['role'] for m in body['items']], ['user', 'assistant', 'user', 'assistant'])
        self.assertEqual(body['items'][2]['content'], '두 번째 질문')
        self.assertEqual(set(body['items'][0]), {'messageId', 'role', 'content', 'sources', 'createdAt'})

    def test_others_session_is_404(self):
        theirs = ChatSession.objects.create(user=self.other)
        self.assertEqual(self.send(theirs.pk).status_code, 404)
        self.assertEqual(self.client.get(messages_url(theirs.pk)).status_code, 404)
        self.assertEqual(self.client.get(messages_url(99999)).status_code, 404)

    def test_content_validation(self):
        session_id = self.start()
        for content in ('', '   ', 'a' * 1001):
            res = self.send(session_id, content)
            self.assertEqual(res.status_code, 400, content)
            self.assertIn('content', res.json())
        self.assertFalse(ChatMessage.objects.exists())

    @override_settings(CHAT_DAILY_LIMIT=2)
    def test_daily_limit_counts_answers_today(self):
        session_id = self.start()
        other_session = ChatSession.objects.create(user=self.other)
        ChatMessage.objects.create(session=other_session, role='assistant', content='남의 답')  # 남의 답은 안 셈
        yesterday = ChatSession.objects.create(user=self.user)
        ChatMessage.objects.create(session=yesterday, role='assistant', content='어제 답',
                                   created_at=day_start() - timedelta(minutes=1))
        read_events(self.send(session_id))
        read_events(self.send(session_id))
        res = self.send(session_id)
        self.assertEqual(res.status_code, 429)
        body = res.json()
        self.assertEqual(body['code'], 'CHAT_LIMIT_EXCEEDED')
        self.assertEqual(body['limit'], 2)
        self.assertIn('resetAt', body)

    def test_in_progress_lock(self):
        session_id = self.start()
        cache.add(f'ai-chat:{session_id}', 1, 60)
        res = self.send(session_id)
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['code'], 'CHAT_IN_PROGRESS')

    def test_lock_released_after_stream(self):
        session_id = self.start()
        read_events(self.send(session_id))
        self.assertEqual(self.send(session_id).status_code, 200)


@override_settings(LLM_MOCK='')
class GmsStreamTests(ChatTestBase):
    """실제 호출 경로: 가짜 GMS 클라이언트로 스트림·사용량 기록·실패를 본다."""

    def fake_client(self, create):
        client = mock.MagicMock()
        client.chat.completions.create.side_effect = create
        return mock.patch('ai.services.llm.get_client', return_value=client), client

    def test_stream_records_usage(self):
        patcher, client = self.fake_client(lambda **kw: fake_stream('지금은 ', '냉장 30분 휴지 후 구우세요.'))
        session_id = self.start()
        with patcher:
            events = read_events(self.send(session_id))
        self.assertEqual([d['text'] for e, d in events if e == 'delta'], ['지금은 ', '냉장 30분 휴지 후 구우세요.'])
        kwargs = client.chat.completions.create.call_args.kwargs
        self.assertTrue(kwargs['stream'])
        self.assertEqual(kwargs['max_tokens'], 500)
        usage = LlmUsage.objects.get()
        self.assertEqual((usage.feature, usage.user, usage.input_tokens, usage.output_tokens),
                         ('chat', self.user, 1000, 50))

    def test_failure_sends_error_and_saves_nothing(self):
        def boom(**kw):
            raise RuntimeError('network down')

        patcher, _ = self.fake_client(boom)
        session_id = self.start()
        with patcher:
            events = read_events(self.send(session_id))
        self.assertEqual(events, [('error', {'code': 'LLM_ERROR',
                                             'message': '몽실이가 답하지 못했어요. 잠시 뒤 다시 보내 주세요.'})])
        self.assertFalse(ChatMessage.objects.exists())
        self.assertFalse(LlmUsage.objects.exists())
        self.assertEqual(ChatSession.objects.get(pk=session_id).title, '')

    def test_failure_mid_stream_saves_nothing(self):
        def broken(**kw):
            yield SimpleNamespace(usage=None, choices=[SimpleNamespace(delta=SimpleNamespace(content='지금은 '))])
            raise RuntimeError('cut')

        patcher, _ = self.fake_client(broken)
        session_id = self.start()
        with patcher:
            events = read_events(self.send(session_id))
        self.assertEqual([e for e, _ in events], ['delta', 'error'])
        self.assertFalse(ChatMessage.objects.exists())

    def test_empty_answer_is_error(self):
        patcher, _ = self.fake_client(lambda **kw: fake_stream('  '))
        session_id = self.start()
        with patcher:
            events = read_events(self.send(session_id))
        self.assertEqual([e for e, _ in events], ['delta', 'error'])
        self.assertFalse(ChatMessage.objects.exists())


class ContextTests(ChatTestBase):
    """GMS에 보내는 메시지: 오븐 메모 · 내 버전 · 최근 6턴"""

    def test_context_has_oven_and_own_version(self):
        OvenProfile.objects.create(user=self.user, oven_type='컨벡션', temp_offset=10, memo='뒤쪽이 더 탐')
        session = ChatSession.objects.create(user=self.user, version=self.version)
        session = ChatSession.objects.select_related('user__oven').get(pk=session.pk)
        messages = build_messages(session, '지금 구워도 돼?')
        self.assertEqual([m['role'] for m in messages], ['system', 'system', 'user'])
        context = messages[1]['content']
        self.assertIn('오븐 종류: 컨벡션', context)
        self.assertIn('온도 차이: +10℃', context)
        self.assertIn('메모: 뒤쪽이 더 탐', context)
        self.assertIn('초코칩 쿠키 연구 ver.1', context)
        self.assertIn('굽기: 170℃', context)
        self.assertIn('[지금 굽는 중]', context)
        self.assertEqual(messages[-1], {'role': 'user', 'content': '지금 구워도 돼?'})

    def test_no_oven_no_version(self):
        session = ChatSession.objects.create(user=self.user)
        context = build_messages(session, '안녕')[1]['content']
        self.assertIn('오븐 메모 없음', context)
        self.assertNotIn('[지금 보고 있는 기록]', context)
        self.assertNotIn('[지금 굽는 중]', context)

    def survey_messages(self, **answers):
        BakingProfile.objects.update_or_create(user=self.user, defaults={'experience': '', 'interests': [], **answers})
        session = ChatSession.objects.create(user=User.objects.get(pk=self.user.pk), version=self.version)
        return build_messages(session, '뭐 구워 볼까?')

    def test_skipped_survey_changes_nothing(self):
        session = ChatSession.objects.create(user=self.user, version=self.version)
        before = build_messages(session, '뭐 구워 볼까?')
        self.assertEqual(self.survey_messages(), before)
        self.assertNotIn('[베이커 정보]', before[1]['content'])

    def test_baker_info_after_oven_memo(self):
        messages = self.survey_messages(experience='first', interests=['쿠키·구움과자', '식사빵'])
        context = messages[1]['content']
        self.assertIn('오븐 메모 없음\n\n[베이커 정보]\n베이킹 경험: 처음이에요\n관심 베이킹: 쿠키·구움과자, 식사빵\n\n', context)
        # 규칙은 질문 바로 앞에 따로 넣는다
        self.assertEqual([m['role'] for m in messages], ['system', 'system', 'system', 'user'])
        self.assertIn('쉬운 말로 풀어', messages[2]['content'])
        self.assertIn('열린 질문에서만', messages[2]['content'])
        self.assertNotIn(self.user.email, context)
        self.assertNotIn(self.user.nickname, context)

    def test_tone_follows_experience_and_unanswered_part_is_left_out(self):
        for experience, easy in [('first', True), ('some', True), ('regular', False), ('confident', False)]:
            with self.subTest(experience):
                messages = self.survey_messages(experience=experience)
                rules = messages[2]['content']
                self.assertEqual('쉬운 말로 풀어' in rules, easy)
                self.assertEqual('3문장 이내' in rules, not easy)
                self.assertNotIn('관심 베이킹', messages[1]['content'] + rules)
        messages = self.survey_messages(interests=['식사빵'])
        self.assertIn('[베이커 정보]\n관심 베이킹: 식사빵', messages[1]['content'])
        self.assertNotIn('베이킹이 익숙', messages[2]['content'])

    def test_glossary_and_saved_analysis(self):
        """용어집은 항상, 저장된 AI 분석(원인·개선·참고자료 핵심 한 줄)은 그 버전을 보고 있을 때 넣는다."""
        from .models import AIAnalysis
        AIAnalysis.objects.create(
            version=self.version, cause='버터가 너무 녹았어요', improvements=['냉장 휴지 0분 → 30분'],
            sources=['[초코칩 쿠키] 증상: 퍼짐 - 많이 퍼짐\n주요 원인: 버터가 녹음; 설탕 과다'], content_hash='x',
        )
        session = ChatSession.objects.create(user=self.user, version=self.version)
        messages = build_messages(session, '망카롱이 뭐야?')
        self.assertIn('망카롱: 모양이나 식감이 실패한 마카롱', messages[0]['content'])
        context = messages[1]['content']
        self.assertIn('[이 기록의 AI 분석]', context)
        self.assertIn('개선: 냉장 휴지 0분 → 30분', context)
        self.assertIn('참고자료: [초코칩 쿠키] 퍼짐 · 원인: 버터가 녹음', context)

    def test_never_includes_others_version(self):
        # API로는 만들 수 없지만, 혹시 남의 버전이 붙어 있어도 넣지 않는다
        session = ChatSession.objects.create(user=self.user, version=self.other_public)
        context = build_messages(session, '안녕')[1]['content']
        self.assertNotIn('유정의 쿠키', context)

    def test_recent_six_turns_only(self):
        session = ChatSession.objects.create(user=self.user)
        base = timezone.now() - timedelta(hours=1)
        for n in range(8):
            ChatMessage.objects.create(session=session, role='user', content=f'질문{n}',
                                       created_at=base + timedelta(minutes=2 * n))
            ChatMessage.objects.create(session=session, role='assistant', content=f'답{n}',
                                       created_at=base + timedelta(minutes=2 * n + 1))
        messages = build_messages(session, '새 질문')
        history = messages[2:-1]
        self.assertEqual(len(history), 12)
        self.assertEqual(history[0], {'role': 'user', 'content': '질문2'})
        self.assertEqual(history[-1], {'role': 'assistant', 'content': '답7'})


def fake_tool_call(name, arguments, call_id='call_1', usage=(800, 20)):
    """AI가 글 대신 '이 도구를 써 줘'라고 답하는 스트림 흉내. 이름과 인자가 조각나서 온다."""
    def part(**kw):
        tool = SimpleNamespace(index=0, id=kw.get('id'), function=SimpleNamespace(name=kw.get('name'),
                                                                                  arguments=kw.get('arguments')))
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(delta=SimpleNamespace(content=None,
                                                                                          tool_calls=[tool]))])
    half = len(arguments) // 2
    chunks = [part(id=call_id, name=name, arguments=arguments[:half]), part(arguments=arguments[half:])]
    chunks.append(SimpleNamespace(usage=SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1]),
                                  choices=[]))
    return iter(chunks)


@override_settings(LLM_MOCK='')
class ToolCallTests(ChatTestBase):
    """도구 연결 (OVENOTE-106). 가짜 GMS가 차례대로 답한다."""

    def run_chat(self, *replies, content='질문'):
        client = mock.MagicMock()
        client.chat.completions.create.side_effect = list(replies)
        session_id = self.start()
        with mock.patch('ai.services.llm.get_client', return_value=client):
            events = read_events(self.send(session_id, content=content))
        return events, client.chat.completions.create.call_args_list

    def test_answer_without_tools_is_one_call(self):
        events, calls = self.run_chat(fake_stream('버터가 ', '부드러워야 공기를 품어요.'))
        self.assertEqual(len(calls), 1)  # 도구가 필요 없으면 호출 1번
        self.assertEqual(calls[0].kwargs['tool_choice'], 'auto')
        self.assertIn('[도구 쓰는 법]', calls[0].kwargs['messages'][0]['content'])
        meta = dict(events)['meta']
        self.assertEqual((meta['sources'], meta['usedTools']), ([], []))

    def test_search_then_answer(self):
        docs = [{'id': 'seed::1::1', 'title': '[마카롱] 피에 없음', 'text': '건조 부족'},
                {'id': 'seed::1::1', 'title': '[마카롱] 피에 없음', 'text': '건조 부족'}]
        with mock.patch('ai.services.rag.search_documents', return_value=docs):
            events, calls = self.run_chat(fake_tool_call('search_baking_knowledge', '{"query": "피에"}'),
                                          fake_stream('건조가 부족했을 수 있어요.'))
        self.assertEqual(len(calls), 2)
        sent = calls[1].kwargs['messages']
        self.assertEqual(sent[-2]['tool_calls'][0]['function'],
                         {'name': 'search_baking_knowledge', 'arguments': '{"query": "피에"}'})
        self.assertEqual((sent[-1]['role'], sent[-1]['tool_call_id']), ('tool', 'call_1'))
        meta = dict(events)['meta']
        self.assertEqual(meta['usedTools'], ['search_baking_knowledge'])
        self.assertEqual(meta['sources'], [{'id': 'seed::1::1', 'title': '[마카롱] 피에 없음', 'snippet': '건조 부족'}])  # 중복 없이
        reply = ChatMessage.objects.get(role='assistant')
        self.assertEqual((reply.used_tools, reply.sources), (meta['usedTools'], meta['sources']))
        self.assertEqual(list(LlmUsage.objects.values_list('feature', flat=True)), ['chat', 'chat'])  # 호출마다 1줄

    def test_history_is_mine_only(self):
        events, calls = self.run_chat(fake_tool_call('get_my_bake_history', '{"limit": 5}'),
                                      fake_stream('지난번엔 많이 퍼졌어요.'))
        result = json.loads(calls[1].kwargs['messages'][-1]['content'])
        self.assertEqual([v['version_id'] for v in result['versions']], [self.version.id])  # 남의 글 없음

    def test_others_version_detail_is_error(self):
        args = json.dumps({'version_id': self.other_public.id})
        events, calls = self.run_chat(fake_tool_call('get_my_version_detail', args), fake_stream('찾을 수 없어요.'))
        self.assertEqual(json.loads(calls[1].kwargs['messages'][-1]['content']), {'error': '내 기록에서 찾을 수 없어요'})
        self.assertNotIn('탔어요', calls[1].kwargs['messages'][-1]['content'])

    def test_tool_rounds_are_limited(self):
        ask = lambda: fake_tool_call('get_my_bake_history', '{}')  # noqa: E731
        events, calls = self.run_chat(ask(), ask(), fake_stream('도구 없이 답할게요.'))
        self.assertEqual([c.kwargs['tool_choice'] for c in calls], ['auto', 'auto', 'none'])
        self.assertEqual(dict(events)['meta']['usedTools'], ['get_my_bake_history'])

    def test_failure_after_tool_sends_error(self):
        events, calls = self.run_chat(fake_tool_call('get_my_bake_history', '{}'), RuntimeError('network down'))
        self.assertEqual([e for e, _ in events], ['error'])
        self.assertFalse(ChatMessage.objects.exists())
        self.assertEqual(LlmUsage.objects.count(), 1)  # 첫 호출은 답을 받았으니 크레딧이 나갔다 → 적는다
