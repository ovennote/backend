"""레시피 포크 API (OVENOTE-126, API 명세 12장)"""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from .models import BakingPage, Menu, Version
from .serializers import fork_title, forked_from

User = get_user_model()


def fork_url(version_id):
    return reverse('bakings:version-fork', args=[version_id])


def forks_url(version_id):
    return reverse('bakings:version-forks', args=[version_id])


def page_url(page_id):
    return reverse('bakings:page-detail', args=[page_id])


class ForkFixture(TestCase):
    def setUp(self):
        self.menu = Menu.objects.create(name='마카롱', category='제과')
        self.minji = User.objects.create_user(email='m@example.com', password='pw', nickname='민지의 오븐')
        self.me = User.objects.create_user(email='me@example.com', password='pw', nickname='도연')
        self.fan = User.objects.create_user(email='f@example.com', password='pw', nickname='버터노트')
        self.page = BakingPage.objects.create(user=self.minji, menu=self.menu, title='속이 꽉 찬 바닐라 마카롱')
        self.public = self.version(1, public=True)
        self.secret = self.version(2, public=False)
        self.client = APIClient()

    def version(self, no, *, public):
        return Version.objects.create(
            page=self.page, version_no=no, oven_temp=150, bake_minutes=14, rest_minutes=50, rest_type='건조',
            ingredients=[{'name': '아몬드 가루', 'amount': 100, 'unit': 'g'}], steps=['체 치기', '머랭'],
            symptom_text='속이 빔', rating=5, is_public=public,
        )

    def fork(self, version, user=None, **body):
        self.client.force_authenticate(user or self.me)
        return self.client.post(fork_url(version.pk), body, format='json')


class ForkCreateTests(ForkFixture):
    def test_fork_creates_my_page_with_source(self):
        res = self.fork(self.public)
        self.assertEqual(res.status_code, 201)
        page = BakingPage.objects.get(pk=res.data['pageId'])
        self.assertEqual((page.user, page.menu, page.title), (self.me, self.menu, '민지의 오븐님 마카롱 따라하기'))
        self.assertEqual(res.data['forkedFrom'], {'versionId': self.public.pk, 'authorNickname': '민지의 오븐'})
        # 페이지만 만든다: 버전·증상·별점·분석은 복사하지 않음
        self.assertEqual(res.data['versions'], [])
        self.assertFalse(res.data['overcomeBadge'])
        self.assertIsNone(res.data['baseRecipe'])

    def test_custom_title_is_trimmed(self):
        res = self.fork(self.public, title='  유정님 마카롱 따라하기  ')
        self.assertEqual(res.data['title'], '유정님 마카롱 따라하기')
        self.assertEqual(self.fork(self.public, title='   ').data['title'], '민지의 오븐님 마카롱 따라하기')

    def test_title_too_long(self):
        self.assertEqual(self.fork(self.public, title='가' * 101).status_code, 400)

    def test_default_title_fits(self):
        self.assertEqual(len(fork_title('닉' * 20, '메' * 100)), 100)

    def test_private_or_missing_version_is_404(self):
        for version_id in (self.secret.pk, 9999):
            self.client.force_authenticate(self.me)
            res = self.client.post(fork_url(version_id), {}, format='json')
            self.assertEqual((res.status_code, res.data['code']), (404, 'VERSION_NOT_FOUND'))
        self.assertFalse(BakingPage.objects.filter(user=self.me).exists())

    def test_cannot_fork_own(self):
        res = self.fork(self.public, user=self.minji)
        self.assertEqual((res.status_code, res.data['code']), (400, 'CANNOT_FORK_OWN'))
        # 본인 비공개 버전도 같은 400 (본인에게는 보이므로)
        self.assertEqual(self.fork(self.secret, user=self.minji).status_code, 400)

    def test_login_required(self):
        res = APIClient().post(fork_url(self.public.pk), {}, format='json')
        self.assertEqual(res.status_code, 401)


class ForkedFromTests(ForkFixture):
    def setUp(self):
        super().setUp()
        self.mine = BakingPage.objects.get(pk=self.fork(self.public).data['pageId'])

    def detail(self, user):
        self.client.force_authenticate(user)
        return self.client.get(page_url(self.mine.pk)).data

    def test_normal_page_has_no_source(self):
        self.client.force_authenticate(self.minji)
        self.assertIsNone(self.client.get(page_url(self.page.pk)).data['forkedFrom'])

    def test_source_link_hidden_when_original_turns_private(self):
        self.public.is_public = False
        self.public.save()
        self.assertEqual(self.detail(self.me)['forkedFrom'], {'versionId': None, 'authorNickname': '민지의 오븐'})
        # 원본 작성자 본인에게는 원본이 여전히 보이므로 링크가 남는다
        request = type('R', (), {'user': self.minji})()
        self.assertEqual(forked_from(self.mine, request)['versionId'], self.public.pk)

    def test_source_kept_when_original_deleted(self):
        self.public.delete()
        self.assertEqual(self.detail(self.me)['forkedFrom'], {'versionId': None, 'authorNickname': '민지의 오븐'})

    def test_nickname_is_snapshot(self):
        self.minji.nickname = '새 닉네임'
        self.minji.save()
        self.assertEqual(self.detail(self.me)['forkedFrom']['authorNickname'], '민지의 오븐')


class ForkListTests(ForkFixture):
    def setUp(self):
        super().setUp()
        self.mine = BakingPage.objects.get(pk=self.fork(self.public).data['pageId'])
        self.fans = BakingPage.objects.get(pk=self.fork(self.public, user=self.fan).data['pageId'])
        # 팬의 페이지에만 공개 버전이 있다 → 남에게는 팬 페이지만 보임
        Version.objects.create(page=self.fans, version_no=1, oven_temp=150, bake_minutes=14, ingredients=[],
                               symptom_text='-', rating=5, is_public=True)

    def ids(self, res):
        return [item['pageId'] for item in res.data['items']]

    def test_anonymous_sees_public_forks_only(self):
        res = APIClient().get(forks_url(self.public.pk))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.ids(res), [self.fans.pk])
        self.assertEqual(res.data['total'], 1)
        self.assertEqual((res.data['items'][0]['versionCount'], res.data['items'][0]['overcomeBadge']), (1, True))

    def test_owner_of_fork_also_sees_own_empty_page(self):
        self.client.force_authenticate(self.me)
        self.assertEqual(self.ids(self.client.get(forks_url(self.public.pk))), [self.fans.pk, self.mine.pk])

    def test_private_version_forks_hidden(self):
        res = APIClient().get(forks_url(self.secret.pk))
        self.assertEqual((res.status_code, res.data['code']), (404, 'VERSION_NOT_FOUND'))
