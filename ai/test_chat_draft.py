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

from .chat_draft import (
    DRAFT_MAX_SUGGESTIONS, DRAFT_REASON_MAX, MOCK_STEPS, build_draft_input, parse_draft, parse_steps, split_by_ratio,
)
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

    def sugar(self, dialogue, *items, ingredients=None):
        """초코칩쿠키 기본 레시피(황설탕 80g + 설탕 30g)에서 제안된 재료 {이름: 양}"""
        ingredients = ingredients or [{'name': n, 'amount': a, 'unit': 'g'}
                                      for n, a in [('버터', 100), ('황설탕', 80), ('설탕', 30)]]
        data = {'ingredients': [{'name': n, 'amount': a, 'unit': 'g', 'reason': '덜 묽어져요'} for n, a in items]}
        return parse_draft(data, version(ingredients=ingredients), dialogue)

    def amounts(self, *args, **kwargs):
        return {s['field']: s['after'] for s in self.sugar(*args, **kwargs)}

    def test_sugar_total_is_split_by_ratio(self):
        split = {'황설탕': 68, '설탕': 26}
        for dialogue, name in [
            ('설탕류를 110g에서 94g으로 줄여 보세요.', '설탕'),     # 실제로 생긴 버그: 설탕만 94g이 됐다
            ('설탕류를 94g으로 줄여 보세요.', '설탕'),
            ('설탕을 110g → 94g으로 줄여 보세요.', '설탕'),
            ('설탕류(황설탕+설탕)를 110g에서 94g으로 줄여요.', '황설탕'),
            ('설탕류 110g(황설탕 80g + 설탕 30g)을 94g으로 줄여요.', '설탕'),
            ('황설탕과 설탕을 합쳐 94g으로 줄여요.', '설탕'),
            ('', '설탕류'),
        ]:
            with self.subTest(dialogue=dialogue, name=name):
                self.assertEqual(self.amounts(dialogue, (name, 94)), split)
        got = self.sugar('설탕류를 110g에서 94g으로, 버터는 90g으로', ('설탕', 94), ('버터', 90))
        self.assertEqual([(s['field'], s['before'], s['after']) for s in got],
                         [('버터', 100, 90), ('황설탕', 80, 68), ('설탕', 30, 26)])
        self.assertEqual(got[1]['reason'], '설탕 합계 110g → 94g. 덜 묽어져요')

    def test_single_sugar_is_not_split(self):
        self.assertEqual(self.amounts('설탕을 30g에서 20g으로 줄여요.', ('설탕', 20)), {'설탕': 20})
        self.assertEqual(self.amounts('설탕류 중 황설탕을 60g으로 줄여요.', ('황설탕', 60)), {'황설탕': 60})
        # 처음엔 합계로 말했어도 마지막에 정한 말이 먼저
        self.assertEqual(self.amounts('설탕류를 20g으로.\n황설탕은 두고 설탕만 20g으로 해요.', ('설탕', 20)), {'설탕': 20})
        # 종류별로 정한 값이 있으면 합계는 쓰지 않는다
        self.assertEqual(self.amounts('', ('설탕류', 94), ('황설탕', 64)), {'황설탕': 64})

    def test_sugar_total_edges(self):
        one = [{'name': '설탕', 'amount': 80, 'unit': 'g'}]
        self.assertEqual(self.amounts('', ('설탕류', 70), ingredients=one), {'설탕': 70})
        self.assertEqual(self.amounts('', ('설탕류', 70), ingredients=[{'name': '버터', 'amount': 1, 'unit': 'g'}]), {})
        self.assertEqual(self.amounts('', ('설탕류', 110)), {})  # 지금과 같은 합계
        for total in range(1, 200):
            self.assertEqual(sum(split_by_ratio(total, {'황설탕': 80, '설탕': 30, '슈가파우더': 7}).values()), total)
        self.assertEqual(split_by_ratio(9.5, {'황설탕': 8, '설탕': 3}), {'황설탕': 6.9, '설탕': 2.6})

    def test_values_not_in_dialogue_are_dropped(self):
        """진짜 AI 시험에서 나온 답: 설탕 이야기만 했는데 지시서 예시의 165℃를 베꼈다"""
        base = version(ingredients=[{'name': '황설탕', 'amount': 80, 'unit': 'g'}, {'name': '설탕', 'amount': 30, 'unit': 'g'}])
        answer = {'bake': {'ovenTemp': {'value': 165}, 'bakeMinutes': {'value': 11}, 'restMinutes': {'value': 0},
                           'restType': {'value': '휴지'}},
                  'ingredients': [{'name': '설탕류', 'amount': 94, 'unit': 'g'}, {'name': '버터', 'amount': 90, 'unit': 'g'}]}
        got = parse_draft(answer, base, '너무 달고 퍼져요.\n설탕류를 110g에서 94g으로 줄여 보세요.')
        self.assertEqual([(s['field'], s['after']) for s in got], [('황설탕', 68), ('설탕', 26)])
        self.assertEqual(parse_draft({'ingredients': [{'name': '설탕류', 'amount': 90, 'unit': 'g'}]}, base, '설탕류를 94g으로'), [])

    def test_change_is_not_used_as_new_amount(self):
        """진짜 AI 시험: "총 20g 줄이면"을 "설탕류 20g"으로 뽑아 황설탕 15g, 설탕 5g이 됐다"""
        real = '설탕류를 총 20g 줄이면 됩니다.\n- 황설탕 80g → 65g\n- 설탕 30g → 25g\n이렇게 조정해 보세요!'
        want = {'황설탕': 65, '설탕': 25}
        for name, amount in [('설탕류', 20), ('설탕류', 90), ('설탕', 20)]:
            with self.subTest(name=name, amount=amount):
                self.assertEqual(self.amounts(real, (name, amount)), want)
        self.assertEqual(self.amounts(real, ('황설탕', 65), ('설탕', 25)), want)
        # 몽실이가 비율과 다르게 나눠 말했으면 그 값을 따른다
        self.assertEqual(self.amounts('설탕류를 20g 줄여요. 황설탕: 70g, 설탕: 20g', ('설탕류', 20)), {'황설탕': 70, '설탕': 20})
        # 나중에 합계를 다시 정했으면 예전 종류별 값은 쓰지 않는다
        self.assertEqual(self.amounts(real + '\n그럼 설탕류를 94g으로 해요.', ('설탕류', 94)), {'황설탕': 68, '설탕': 26})
        self.assertEqual(self.amounts('설탕류를 20g으로 줄여요.', ('설탕류', 20)), {'황설탕': 15, '설탕': 5})
        self.assertEqual(self.amounts('버터를 10g 줄여요.', ('버터', 10)), {'버터': 90})
        self.assertEqual(self.amounts('버터를 10g 더 넣어요.', ('버터', 10)), {'버터': 110})
        got = parse_draft({'bake': {'ovenTemp': {'value': 10}, 'bakeMinutes': {'value': 2}}}, version(), '10℃ 낮추고 2분 더 구워요')
        self.assertEqual([s['after'] for s in got], [165, 14])

    def test_values_said_in_dialogue_are_kept(self):
        for dialogue, field, value in [
            ('165℃로 낮춰요', 'ovenTemp', 165), ('175 → 165℃', 'ovenTemp', 165), ('165도로 구워요', 'ovenTemp', 165),
            ('10℃ 낮춰 보세요', 'ovenTemp', 165), ('5~10℃ 낮춰 보세요', 'ovenTemp', 170), ('온도는 165로', 'ovenTemp', 165),
            ('11분만 구워요', 'bakeMinutes', 11), ('2분 줄여요', 'bakeMinutes', 10),
            ('1시간 휴지', 'restMinutes', 60), ('한 시간 반 휴지', 'restMinutes', 90), ('1시간 20분 휴지', 'restMinutes', 80),
        ]:
            with self.subTest(dialogue=dialogue):
                got = parse_draft({'bake': {field: {'value': value}}}, version(), dialogue)
                self.assertEqual([(s['field'], s['after']) for s in got], [(field, value)])
        for dialogue, field in [('설탕을 10g 줄여요', 'ovenTemp'), ('10분 더 구워요', 'ovenTemp'), ('165g', 'ovenTemp')]:
            with self.subTest(dialogue=dialogue):
                self.assertEqual(parse_draft({'bake': {field: {'value': 165}}}, version(), dialogue), [])
        for dialogue in ['버터를 90g으로', '버터를 10g 줄여요', '버터를 10% 줄여요', '버터 90그램']:
            with self.subTest(dialogue=dialogue):
                got = parse_draft({'ingredients': [{'name': '버터', 'amount': 90, 'unit': 'g'}]}, version(), dialogue)
                self.assertEqual([(s['field'], s['after']) for s in got], [('버터', 90)])
        rest = {'bake': {'restType': {'value': '건조'}}}
        self.assertEqual(len(parse_draft(rest, version(), '30분 말려 주세요')), 1)
        self.assertEqual(parse_draft(rest, version(), '냉장 휴지해요'), [])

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


class DraftStepsTests(SimpleTestCase):
    """대화에 나온 만드는 순서 → 과정 칸 (OVENOTE-202)"""

    DIALOGUE = ('나: 마카롱 만드는 순서 알려 주세요\n'
                '몽실이: 1. 아몬드가루와 슈가파우더를 체 쳐요 2. 흰자에 설탕을 세 번 나눠 넣고 머랭을 올려요 '
                '3. 가루를 넣고 마카로나주해요 4. 짜서 30분 말린 뒤 150℃에서 14분 구워요')

    def test_steps_from_dialogue(self):
        data = {'steps': ['1. 아몬드가루와 슈가파우더를 체 쳐요', '2) 흰자에 설탕을 세 번 나눠 넣고 머랭을 올려요',
                          '- 가루를 넣고 마카로나주해요', '짜서 30분 말린 뒤 150℃에서 14분 구워요', '  ']}
        self.assertEqual(parse_steps(data, None, self.DIALOGUE), [
            '아몬드가루와 슈가파우더를 체 쳐요', '흰자에 설탕을 세 번 나눠 넣고 머랭을 올려요',
            '가루를 넣고 마카로나주해요', '짜서 30분 말린 뒤 150℃에서 14분 구워요',
        ])

    def test_made_up_steps_are_dropped(self):
        data = {'steps': ['아몬드가루와 슈가파우더를 체 쳐요', '버터를 실온에 두어 부드럽게 풀어요',
                          '가루를 넣고 마카로나주해요', '완성된 쿠키를 식힘망에서 식혀요']}
        self.assertEqual(parse_steps(data, None, self.DIALOGUE), ['아몬드가루와 슈가파우더를 체 쳐요', '가루를 넣고 마카로나주해요'])
        # 대화에 순서가 없으면 지어낸 단계가 하나만 남아도 순서로 보지 않는다
        self.assertEqual(parse_steps({'steps': ['버터와 설탕을 섞어요', '아몬드가루와 슈가파우더를 체 쳐요']},
                                     None, '쿠키가 퍼져요. 아몬드가루와 슈가파우더를 체 쳐요'), [])

    def test_current_steps_count_as_source(self):
        base = version(steps=['버터와 설탕을 크림처럼 섞어요', '달걀을 나눠 넣어요', '가루를 넣고 반죽해요'])
        data = {'steps': ['버터와 설탕을 크림처럼 섞어요', '달걀을 나눠 넣어요', '반죽을 냉장고에서 30분 휴지해요', '가루를 넣고 반죽해요']}
        got = parse_steps(data, base, '반죽을 냉장고에서 30분 휴지해 보세요')
        self.assertEqual(len(got), 4)
        self.assertIn('과정: 1) 버터와 설탕을 크림처럼 섞어요 / 2) 달걀을 나눠 넣어요', build_draft_input([], base))

    def test_bad_shapes_give_no_steps(self):
        for data in [{}, {'steps': None}, {'steps': '섞어요'}, {'steps': [1, None, {'a': 1}]}, [], None]:
            self.assertEqual(parse_steps(data, None, self.DIALOGUE), [])
        long = {'steps': ['아몬드가루와 슈가파우더를 체 쳐요' * 20, '가루를 넣고 마카로나주해요', '가루를 넣고 마카로나주해요']}
        got = parse_steps(long, None, self.DIALOGUE * 20)
        self.assertEqual((len(got), len(got[0])), (2, 200))
        self.assertEqual(parse_steps({'steps': MOCK_STEPS}, None), MOCK_STEPS)  # 대화가 없으면(LLM_MOCK) 검사하지 않는다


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
        self.say('쿠키가 퍼져요', '165℃로 낮추고 30분 휴지, 버터는 90g으로 해 보세요')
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

    def test_sugar_total_in_dialogue_is_split(self):
        self.latest.ingredients = [{'name': '황설탕', 'amount': 80, 'unit': 'g'}, {'name': '설탕', 'amount': 30, 'unit': 'g'}]
        self.latest.save()
        self.say('반죽이 너무 묽어요', '설탕류를 110g에서 94g으로 줄여 보세요.')
        res, _ = self.post({'pageId': self.page.pk}, answer={'ingredients': [{'name': '설탕', 'amount': 94, 'unit': 'g'}]})
        self.assertEqual([(s['field'], s['before'], s['after']) for s in res.json()['suggestions']],
                         [('황설탕', 80, 68), ('설탕', 30, 26)])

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

    def test_steps_in_response(self):
        self.say('만드는 순서도 알려 주세요', '버터와 설탕을 섞고, 달걀을 넣은 뒤, 가루를 넣어 반죽해요')
        answer = {**ANSWER, 'steps': ['버터와 설탕을 섞어요', '달걀을 넣어요', '가루를 넣어 반죽해요']}
        res, chat = self.post({'pageId': self.page.pk}, answer=answer)
        self.assertEqual(res.json()['steps'], ['버터와 설탕을 섞어요', '달걀을 넣어요', '가루를 넣어 반죽해요'])
        self.assertIn('과정: 없음', chat.call_args.args[1])
        # 과정이 없는 답(예전 모양)도 그대로 받는다
        cache.clear()
        res, _ = self.post({'pageId': self.page.pk})
        self.assertEqual((res.status_code, res.json()['steps']), (200, []))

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
        self.assertEqual(res.json()['steps'], MOCK_STEPS)
