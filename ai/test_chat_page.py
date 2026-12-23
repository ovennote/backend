"""몽실이 대화 → 기록할 베이킹 페이지 찾기·만들기 테스트 (OVENOTE-200). GMS는 부르지 않는다."""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from bakings.models import BakingPage, Menu, Version

from .chat_page import find_menus, guess_menu
from .models import ChatMessage, ChatSession

User = get_user_model()


def url(session_id):
    return reverse('ai:chat-record-page', args=[session_id])


class MenuData(TestCase):
    @classmethod
    def setUpTestData(cls):
        def menu(name, category='제과', aliases=()):
            return Menu.objects.create(name=name, category=category, aliases=list(aliases),
                                       sort_order=Menu.objects.count())
        cls.cookie = menu('초코칩쿠키', aliases=['쿠키'])
        cls.butter_cookie = menu('버터쿠키', aliases=['버터 쿠키'])
        cls.macaron = menu('마카롱', aliases=['꼬끄'])
        cls.basque = menu('바스크 치즈케이크', aliases=['바스크치즈케이크'])
        cls.cheese = menu('치즈케이크')
        cls.pie = menu('파이')
        cls.choux = menu('슈', aliases=['슈크림'])
        cls.brioche = menu('브리오슈', category='제빵')
        cls.bread = menu('식빵', category='제빵', aliases=['우유식빵'])
        cls.etc = menu('기타', category='기타')


class GuessMenuTests(MenuData):
    def msgs(self, *pairs):
        return [ChatMessage(role=role, content=content) for role, content in pairs]

    def test_names_and_aliases_without_spaces(self):
        menus = list(Menu.objects.all())
        self.assertEqual(find_menus(['꼬 끄가 갈라져요'], menus), {self.macaron.id: 1})
        self.assertEqual(find_menus(['우유식빵이 안 부풀어요', '식빵 굽기'], menus), {self.bread.id: 2})

    def test_longer_name_wins(self):
        menus = list(Menu.objects.all())
        self.assertEqual(find_menus(['바스크 치즈케이크 윗면이 안 타요'], menus), {self.basque.id: 1})
        self.assertEqual(find_menus(['버터 쿠키가 퍼져요'], menus), {self.butter_cookie.id: 1})
        self.assertEqual(find_menus(['브리오슈 반죽'], menus), {self.brioche.id: 1})

    def test_words_that_are_not_menus(self):
        menus = list(Menu.objects.all())
        # 한 글자 '슈'는 슈가 안에서 잡지 않고, 파이핑은 파이가 아니다. 기타는 고르지 않는다
        self.assertEqual(find_menus(['슈가파우더로 파이핑했어요', '기타 재료'], menus), {})
        self.assertEqual(find_menus(['슈크림이 꺼져요'], menus), {self.choux.id: 1})

    def test_user_questions_first(self):
        menu, candidates = guess_menu(self.msgs(('user', '꼬끄가 갈라져요'), ('assistant', '쿠키와 달리 마카롱은…')))
        self.assertEqual((menu, candidates), (self.macaron, []))

    def test_assistant_answer_when_question_has_no_menu(self):
        menu, _ = guess_menu(self.msgs(('user', '오븐 온도를 낮추면 돼요?'), ('assistant', '식빵이라면 170℃가 좋아요')))
        self.assertEqual(menu, self.bread)

    def test_two_menus_are_candidates(self):
        menu, candidates = guess_menu(self.msgs(('user', '마카롱이랑 쿠키 중 뭐가 쉬워요? 쿠키부터 할까요')))
        self.assertIsNone(menu)
        self.assertEqual(candidates, [self.cookie, self.macaron])

    def test_no_menu(self):
        self.assertEqual(guess_menu(self.msgs(('user', '오븐 예열은 얼마나?'), ('assistant', '15분이요'))), (None, []))
        self.assertEqual(guess_menu([]), (None, []))


class RecordPageApiTests(MenuData):
    def setUp(self):
        self.user = User.objects.create_user(email='a@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='b@example.com', password='pw', nickname='유정')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def session(self, *contents, user=None, version=None):
        session = ChatSession.objects.create(user=user or self.user, version=version)
        for i, content in enumerate(contents):
            ChatMessage.objects.create(session=session, role='user' if i % 2 == 0 else 'assistant', content=content)
        return session

    def test_creates_page_for_the_one_menu(self):
        session = self.session('마카롱 꼬끄가 갈라져요', '건조를 더 해 보세요')
        res = self.client.post(url(session.pk), {}, format='json')
        self.assertEqual(res.status_code, 201)
        page = BakingPage.objects.get(user=self.user)
        self.assertEqual(res.data, {
            'sessionId': session.pk, 'created': True, 'candidates': [],
            'page': {'pageId': page.pk, 'title': '나의 마카롱 연구', 'menu': {'menuId': self.macaron.pk, 'name': '마카롱'}},
        })
        self.assertEqual((page.menu, page.status, page.goal), (self.macaron, 'ing', ''))

    def test_reuses_latest_in_progress_page_and_twice_is_one_page(self):
        BakingPage.objects.create(user=self.user, menu=self.macaron, title='끝난 연구', status='done')
        older = BakingPage.objects.create(user=self.user, menu=self.macaron, title='예전 연구')
        newer = BakingPage.objects.create(user=self.user, menu=self.macaron, title='지금 연구')
        BakingPage.objects.filter(pk=older.pk).update(updated_at=newer.updated_at.replace(year=2020))
        BakingPage.objects.create(user=self.other, menu=self.macaron, title='남의 연구')
        session = self.session('마카롱이 갈라져요')
        res = self.client.post(url(session.pk), {}, format='json')
        self.assertEqual((res.status_code, res.data['created'], res.data['page']['pageId']), (200, False, newer.pk))

        fresh = self.session('식빵이 안 부풀어요')
        first = self.client.post(url(fresh.pk), {}, format='json')
        again = self.client.post(url(fresh.pk), {}, format='json')
        self.assertEqual((first.status_code, again.status_code), (201, 200))
        self.assertEqual(first.data['page']['pageId'], again.data['page']['pageId'])
        self.assertEqual(BakingPage.objects.filter(user=self.user, menu=self.bread).count(), 1)

    def test_candidates_when_menu_is_unclear(self):
        session = self.session('마카롱이랑 쿠키 중 뭐가 쉬워요?')
        res = self.client.post(url(session.pk), {}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(res.data['page'])
        self.assertEqual(res.data['candidates'], [{'menuId': self.cookie.pk, 'name': '초코칩쿠키'},
                                                  {'menuId': self.macaron.pk, 'name': '마카롱'}])
        self.assertFalse(BakingPage.objects.exists())

        empty = self.session()
        res = self.client.post(url(empty.pk), {}, format='json')
        self.assertEqual((res.status_code, res.data['page'], res.data['candidates']), (200, None, []))

    def test_menu_id_from_body(self):
        session = self.session('마카롱이랑 쿠키 중 뭐가 쉬워요?')
        res = self.client.post(url(session.pk), {'menuId': self.cookie.pk}, format='json')
        self.assertEqual((res.status_code, res.data['page']['menu']['name']), (201, '초코칩쿠키'))
        # 기타도 직접 고르면 된다
        res = self.client.post(url(session.pk), {'menuId': self.etc.pk}, format='json')
        self.assertEqual((res.status_code, res.data['page']['title']), (201, '나의 기타 연구'))
        res = self.client.post(url(session.pk), {'menuId': 9999}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_session_version_page_first(self):
        page = BakingPage.objects.create(user=self.user, menu=self.bread, title='식빵 연구', status='done')
        version = Version.objects.create(page=page, version_no=1, oven_temp=170, bake_minutes=30)
        session = self.session('마카롱이 갈라져요', version=version)
        res = self.client.post(url(session.pk), {}, format='json')
        self.assertEqual((res.status_code, res.data['created'], res.data['page']['pageId']), (200, False, page.pk))

        # 남의 버전을 보며 나눈 대화면 대화 내용으로 정한다
        theirs = BakingPage.objects.create(user=self.other, menu=self.bread, title='남의 식빵')
        their_version = Version.objects.create(page=theirs, version_no=1, oven_temp=170, bake_minutes=30)
        session = self.session('마카롱이 갈라져요', version=their_version)
        res = self.client.post(url(session.pk), {}, format='json')
        self.assertEqual((res.status_code, res.data['page']['menu']['name']), (201, '마카롱'))

    def test_only_my_session(self):
        theirs = self.session('마카롱', user=self.other)
        res = self.client.post(url(theirs.pk), {}, format='json')
        self.assertEqual((res.status_code, res.data['code']), (404, 'CHAT_SESSION_NOT_FOUND'))
        self.assertFalse(BakingPage.objects.exists())

    def test_login_required(self):
        session = self.session('마카롱')
        res = APIClient().post(url(session.pk), {}, format='json')
        self.assertEqual(res.status_code, 401)
