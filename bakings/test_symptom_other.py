"""증상 태그 보강 + 메뉴마다 '기타' (OVENOTE-177)"""
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from ai.recommendations import find_recommendations
from ai.services.analysis import build_version_info, menu_symptom_names
from bakings.models import OTHER_SYMPTOM, BakingPage, Menu, SymptomTag, Version, VersionSymptom

User = get_user_model()


class SeedTests(TestCase):
    def setUp(self):
        call_command('load_menus', stdout=StringIO())

    def test_every_menu_has_enough_tags_and_other_last(self):
        client = APIClient()
        for menu in Menu.objects.all():
            names = [s['name'] for s in client.get(reverse('bakings:menu-symptoms', args=[menu.pk])).data]
            self.assertGreaterEqual(len(names), 7, menu.name)
            self.assertEqual(names.count(OTHER_SYMPTOM), 1, menu.name)
            self.assertEqual(names[-1], OTHER_SYMPTOM, menu.name)

    def test_only_other_tags_have_no_causes(self):
        for tag in SymptomTag.objects.all():
            if tag.is_other:
                self.assertEqual((tag.causes, tag.fixes), ([], []))
            else:
                self.assertTrue(tag.causes and tag.fixes, tag)


class DisplayOrderTests(TestCase):
    def setUp(self):
        self.menu = Menu.objects.create(name='마카롱', category='제과')
        self.a = SymptomTag.objects.create(menu=self.menu, name='피에 없음', description='-')
        self.other = SymptomTag.objects.create(menu=self.menu, name=OTHER_SYMPTOM, description='-')
        # '기타'보다 나중에 더한 증상도 '기타' 앞에 온다
        self.later = SymptomTag.objects.create(menu=self.menu, name='속 빔', description='-')

    def test_menu_symptoms_put_other_last(self):
        res = APIClient().get(reverse('bakings:menu-symptoms', args=[self.menu.pk]))
        self.assertEqual([s['name'] for s in res.data], ['피에 없음', '속 빔', OTHER_SYMPTOM])

    def test_all_symptoms_put_other_last_per_menu(self):
        madeleine = Menu.objects.create(name='마들렌', category='제과')
        SymptomTag.objects.create(menu=madeleine, name=OTHER_SYMPTOM, description='-')
        SymptomTag.objects.create(menu=madeleine, name='배꼽 없음', description='-')
        res = APIClient().get(reverse('bakings:symptom-list'))
        self.assertEqual([s['name'] for s in res.data],
                         ['피에 없음', '속 빔', OTHER_SYMPTOM, '배꼽 없음', OTHER_SYMPTOM])


class OtherTagInAiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.menu = Menu.objects.create(name='마카롱', category='제과')
        self.no_feet = SymptomTag.objects.create(menu=self.menu, name='피에 없음', description='프릴이 안 생김')
        self.other = SymptomTag.objects.create(menu=self.menu, name=OTHER_SYMPTOM, description='목록에 없음')
        self.me = User.objects.create_user(email='me@example.com', password='pw', nickname='도연')
        self.page = BakingPage.objects.create(user=self.me, menu=self.menu, title='내 마카롱')

    def version(self, page, tags, rating=None):
        v = Version.objects.create(page=page, version_no=page.versions.count() + 1, oven_temp=150,
                                   bake_minutes=14, symptom_text='꼬끄 바닥이 젖었어요', rating=rating, is_public=True)
        for tag in tags:
            VersionSymptom.objects.create(version=v, tag=tag)
        return v

    def test_order_text_says_other_instead_of_tag_name(self):
        info = build_version_info(self.version(self.page, [self.other]))
        self.assertIn('실패 증상 태그: 없음 (+ 목록에 없는 증상: 증상 설명 참고)', info)
        info = build_version_info(self.version(self.page, [self.no_feet, self.other]))
        self.assertIn('실패 증상 태그: 피에 없음 (+ 목록에 없는 증상: 증상 설명 참고)', info)

    def test_photo_symptom_names_skip_other(self):
        self.assertEqual(menu_symptom_names(self.version(self.page, [self.no_feet])), ['피에 없음'])

    def test_other_does_not_count_as_same_failure(self):
        mine = self.version(self.page, [self.other])
        someone = User.objects.create_user(email='o@example.com', password='pw', nickname='유정')
        their = BakingPage.objects.create(user=someone, menu=self.menu, title='유정 마카롱')
        self.version(their, [self.other], rating=2)
        self.version(their, [], rating=5)  # 극복
        self.assertEqual(find_recommendations(mine), [])

        both = self.version(self.page, [self.no_feet, self.other])
        match = self.version(their, [self.no_feet, self.other], rating=3)
        recs = find_recommendations(both)
        self.assertEqual([r['versionId'] for r in recs], [match.id])

    def test_dashboard_top_symptoms_skip_other(self):
        self.version(self.page, [self.no_feet, self.other])
        client = APIClient()
        client.force_authenticate(self.me)
        res = client.get(reverse('dashboard:dashboard'))
        self.assertEqual([s['name'] for s in res.data['overview']['symptoms']], ['피에 없음'])
