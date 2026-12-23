"""베이킹 기록 결과 3단계(실패·아쉬움·만족) + 한 번에 성공 배지 (OVENOTE-179)"""
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from ai.services.analysis import build_version_info
from ai.services.similar import _searchable
from ai.similar_failures import _candidates
from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionSymptom

User = get_user_model()


def body(**extra):
    data = {'bake': {'ovenTemp': 150, 'bakeMinutes': 14}, 'symptomText': '', 'symptomIds': []}
    data.update(extra)
    return data


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.menu = Menu.objects.create(name='마카롱', category='제과')
        self.tag = SymptomTag.objects.create(menu=self.menu, name='피에 없음', description='프릴이 안 생김')
        self.me = User.objects.create_user(email='me@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='other@example.com', password='pw', nickname='남')
        self.page = BakingPage.objects.create(user=self.me, menu=self.menu, title='내 마카롱')
        self.client = APIClient()
        self.client.force_authenticate(self.me)

    def create(self, **extra):
        return self.client.post(reverse('bakings:version-create', args=[self.page.pk]), body(**extra), format='json')

    def version(self, page, outcome='fail', rating=None, is_public=True, tags=()):
        v = Version.objects.create(page=page, version_no=page.versions.count() + 1, oven_temp=150, bake_minutes=14,
                                   outcome=outcome, rating=rating, is_public=is_public, symptom_text='메모')
        for tag in tags:
            VersionSymptom.objects.create(version=v, tag=tag)
        return v


class WriteRuleTests(Base):
    def test_default_is_fail_and_needs_tag_and_text(self):
        res = self.create()
        self.assertEqual(res.status_code, 400)
        self.assertEqual(str(res.data['symptomIds'][0]), '증상 태그를 하나 이상 골라 주세요.')
        self.assertEqual(str(res.data['symptomText'][0]), '어떤 결과가 나왔는지 적어 주세요.')

        res = self.create(symptomIds=[self.tag.pk], symptomText='피에가 안 올라왔어요')
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data['outcome'], 'fail')

    def test_partial_tags_optional_text_required(self):
        res = self.create(outcome='partial')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(set(res.data), {'symptomText'})
        self.assertEqual(str(res.data['symptomText'][0]), '어떤 점이 아쉬웠는지 적어 주세요.')

        res = self.create(outcome='partial', symptomText='맛은 좋은데 살짝 퍼졌어요')
        self.assertEqual(res.status_code, 201)
        self.assertEqual((res.data['outcome'], res.data['symptomIds']), ('partial', []))

    def test_success_needs_nothing_and_rejects_tags(self):
        res = self.create(outcome='success')
        self.assertEqual(res.status_code, 201)
        self.assertEqual((res.data['outcome'], res.data['symptomText']), ('success', ''))

        res = self.create(outcome='success', symptomIds=[self.tag.pk])
        self.assertEqual(res.status_code, 400)
        self.assertIn('증상 태그는 빼 주세요', str(res.data['symptomIds'][0]))

    def test_put_can_change_outcome(self):
        version_id = self.create(symptomIds=[self.tag.pk], symptomText='피에 없음').data['versionId']
        res = self.client.put(reverse('bakings:version-detail', args=[version_id]),
                              body(outcome='success', symptomText='건조를 늘렸더니 잘 됐어요'), format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual((res.data['outcome'], res.data['symptomIds']), ('success', []))


class BadgeTests(Base):
    def badges(self, data):
        return data['overcomeBadge'], data['firstTryBadge']

    def test_first_try_vs_overcome(self):
        first_try = BakingPage.objects.create(user=self.me, menu=self.menu, title='한 번에')
        self.version(first_try, 'success')
        self.version(self.page, 'fail', tags=[self.tag])
        self.version(self.page, 'success')
        items = {p['pageId']: p for p in self.client.get(reverse('bakings:my-page-list')).data['items']}
        self.assertEqual(self.badges(items[first_try.pk]), (True, True))
        self.assertEqual(self.badges(items[self.page.pk]), (True, False))
        detail = self.client.get(reverse('bakings:page-detail', args=[first_try.pk])).data
        self.assertEqual(self.badges(detail), (True, True))

    def test_partial_alone_is_not_success_but_five_stars_still_is(self):
        self.version(self.page, 'partial')
        item = self.client.get(reverse('bakings:my-page-list')).data['items'][0]
        self.assertEqual(self.badges(item), (False, False))
        self.version(self.page, 'partial', rating=5)
        item = self.client.get(reverse('bakings:my-page-list')).data['items'][0]
        self.assertEqual(self.badges(item), (True, False))

    def test_others_judge_by_public_versions_only(self):
        # 비공개 첫 기록이 실패면 남에게는 공개된 첫 기록(만족)이 첫 기록이다
        self.version(self.page, 'fail', is_public=False, tags=[self.tag])
        self.version(self.page, 'success')
        mine = self.client.get(reverse('bakings:user-page-list', args=[self.me.pk])).data['items'][0]
        self.assertEqual(self.badges(mine), (True, False))
        viewer = APIClient()
        viewer.force_authenticate(self.other)
        theirs = viewer.get(reverse('bakings:user-page-list', args=[self.me.pk])).data['items'][0]
        self.assertEqual(self.badges(theirs), (True, True))
        feed = viewer.get(reverse('community:feed')).data['items'][0]
        self.assertEqual((feed['outcome'], feed['overcomeBadge'], feed['firstTryBadge']), ('success', True, True))

    def test_dashboard_counts(self):
        first_try = BakingPage.objects.create(user=self.me, menu=self.menu, title='한 번에')
        self.version(first_try, 'success')
        self.version(self.page, 'fail', tags=[self.tag])
        self.version(self.page, 'success')
        data = self.client.get(reverse('dashboard:dashboard')).data
        self.assertEqual((data['stats']['overcomeCount'], data['stats']['firstTryCount']), (2, 1))
        flags = {p['pageId']: (p['overcome'], p['firstTry']) for p in data['pages']}
        self.assertEqual(flags, {first_try.pk: (True, True), self.page.pk: (True, False)})

    def test_recipe_book_highlights_success(self):
        self.version(self.page, 'fail', tags=[self.tag])
        win = self.version(self.page, 'success')
        self.version(self.page, 'partial')
        item = self.client.get(reverse('community:recipe-book')).data['items'][0]
        self.assertEqual((item['highlight']['versionId'], item['highlight']['outcome']), (win.pk, 'success'))


class AiTests(Base):
    def test_success_record_is_not_analyzed(self):
        v = self.version(self.page, 'success')
        res = self.client.post(reverse('ai:version-analysis', args=[v.pk]))
        self.assertEqual((res.status_code, res.data['code']), (400, 'OUTCOME_SUCCESS'))

    def test_partial_without_tags_can_be_analyzed(self):
        v = self.version(self.page, 'partial')
        res = self.client.post(reverse('ai:version-analysis', args=[v.pk]))
        self.assertNotEqual(res.status_code, 400, res.data)
        self.assertIn('결과: 대체로 잘 됐지만 아쉬운 점이 있음 (실패 아님)', build_version_info(v))

    def test_fail_without_tags_still_refused(self):
        v = self.version(self.page, 'fail')
        res = self.client.post(reverse('ai:version-analysis', args=[v.pk]))
        self.assertEqual((res.status_code, res.data['code']), (400, 'SYMPTOM_REQUIRED'))

    def test_success_records_left_out_of_failure_search(self):
        fail = self.version(self.page, 'fail', tags=[self.tag])
        win = self.version(self.page, 'success')
        self.assertEqual(set(_candidates()), {fail})
        self.assertTrue(_searchable(fail))
        self.assertFalse(_searchable(win))
