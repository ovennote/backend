"""내 실패와 실력에 맞춘 레시피 추천 테스트 (OVENOTE-114). AI는 부르지 않는다."""
from django.contrib.auth import get_user_model
from django.test import TestCase

from accounts.models import BakingProfile
from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionSymptom
from recipes.models import Recipe

from .services.recipe_recommend import blend_level, recommend_recipes, skill_level

User = get_user_model()


class RecipeRecommendTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user(email='me@example.com', password='pw', nickname='유정')
        self.macaron = Menu.objects.create(name='마카롱', category='제과')
        self.cookie = Menu.objects.create(name='초코칩쿠키', category='제과')
        self.bread = Menu.objects.create(name='식빵', category='제빵')
        self.madeleine = Menu.objects.create(name='마들렌', category='제과')
        self.no_feet = SymptomTag.objects.create(menu=self.macaron, name='피에 없음', description='-',
                                                 causes=['마카로나주 과다로 반죽이 묽음'])
        # 레시피: (메뉴, 난이도, 기술)
        self.r = {}
        for name, menu, level, skills in [
            ('마카롱 기본', self.macaron, 'hard', ['meringue', 'macaronage']),
            ('마카롱 쉬운', self.macaron, 'normal', ['meringue', 'macaronage']),
            ('마카롱 세 번째', self.macaron, 'hard', ['meringue', 'macaronage']),
            ('머랭 쿠키', None, 'normal', ['meringue']),
            ('초코칩쿠키', self.cookie, 'easy', ['creaming']),
            ('식빵', self.bread, 'normal', ['kneading', 'fermentation']),
            ('마들렌', self.madeleine, 'normal', ['resting']),
            ('쉬운 머핀', None, 'easy', []),
        ]:
            self.r[name] = self.recipe(name, menu, level, skills)

    def recipe(self, title, menu, level, skills, source=Recipe.SourceType.SEED):
        return Recipe.objects.create(title=title, menu=menu, difficulty=level, techniques=skills,
                                     source_type=source, source_name='OVENOTE 제공')

    def page(self, user, menu, tags=(), rating=None, base_recipe=None):
        page = BakingPage.objects.create(user=user, menu=menu, title=menu.name, base_recipe=base_recipe)
        v = Version.objects.create(page=page, version_no=1, oven_temp=150, bake_minutes=14,
                                   symptom_text='증상', rating=rating)
        for tag in tags:
            VersionSymptom.objects.create(version=v, tag=tag)
        return page

    def ids(self, items):
        return [item['recipeId'] for item in items]

    def test_macaron_failure_gets_macaronage_recipes_first(self):
        self.page(self.me, self.macaron, [self.no_feet])
        items = recommend_recipes(self.me)
        self.assertEqual(len(items), 4)
        top = Recipe.objects.get(id=items[0]['recipeId'])
        self.assertIn('macaronage', top.techniques)
        self.assertIn('피에 없음을 줄이는 마카로나주 연습', items[0]['reason'])
        # 실력 0(쉬움)이라 한 단계 위인 '보통' 마카롱이 '어려움' 마카롱보다 먼저
        self.assertEqual(items[0]['recipeId'], self.r['마카롱 쉬운'].id)

    def test_difficulty_follows_overcome_count(self):
        self.assertEqual([skill_level(n) for n in (0, 1, 2, 3, 7)], ['easy', 'normal', 'normal', 'hard', 'hard'])
        for _ in range(3):
            self.page(self.me, self.cookie, rating=5)
        self.page(self.me, self.macaron, [self.no_feet])
        items = recommend_recipes(self.me)
        # 실력 '어려움'이면 어려움 마카롱이 보통 마카롱보다 먼저
        self.assertEqual(items[0]['recipeId'], self.r['마카롱 기본'].id)
        self.assertIn('지금 실력에 맞는 어려움 난이도', items[0]['reason'])

    def test_started_recipes_are_excluded(self):
        self.page(self.me, self.macaron, [self.no_feet], base_recipe=self.r['마카롱 쉬운'])
        self.assertNotIn(self.r['마카롱 쉬운'].id, self.ids(recommend_recipes(self.me, k=10)))

    def test_at_most_two_per_menu(self):
        self.page(self.me, self.macaron, [self.no_feet])
        items = recommend_recipes(self.me, k=10)
        menus = [Recipe.objects.get(id=i).menu_id for i in self.ids(items)]
        self.assertEqual(menus.count(self.macaron.id), 2)  # 마카롱 레시피는 3개지만 2개만

    def test_same_title_shown_once(self):
        self.page(self.me, self.macaron, [self.no_feet])
        twin = self.recipe('마카롱 쉬운', self.macaron, 'normal', ['meringue', 'macaronage'], Recipe.SourceType.YOUTUBE)
        ids = self.ids(recommend_recipes(self.me))
        self.assertIn(self.r['마카롱 쉬운'].id, ids)
        self.assertNotIn(twin.id, ids)

    def test_reason_particle(self):
        from .services.recipe_recommend import _eul_reul
        self.assertEqual([_eul_reul(w) for w in ('피에 없음', '안 부풂', '퍽퍽함', '기울어짐', '배꼽 없음', '수축', '바닥 타')],
                         ['피에 없음을', '안 부풂을', '퍽퍽함을', '기울어짐을', '배꼽 없음을', '수축을', '바닥 타를'])

    def test_new_user_gets_easy_recipes_from_different_menus(self):
        items = recommend_recipes(self.me)
        self.assertEqual(self.ids(items)[:2], [self.r['초코칩쿠키'].id, self.r['쉬운 머핀'].id])
        self.assertTrue(all(item['reason'] == '새로 도전해 볼 쉬운 레시피' for item in items))
        menus = [Recipe.objects.get(id=i).menu_id for i in self.ids(items)]
        self.assertEqual(len(menus), len(set(menus)))  # 메뉴가 겹치지 않는다

    def test_other_users_records_do_not_matter(self):
        before = recommend_recipes(self.me)
        other = User.objects.create_user(email='o@example.com', password='pw', nickname='남')
        self.page(other, self.macaron, [self.no_feet], base_recipe=self.r['초코칩쿠키'])
        for _ in range(3):
            self.page(other, self.bread, rating=5)
        self.assertEqual(recommend_recipes(self.me), before)

    def test_same_result_every_time(self):
        self.page(self.me, self.macaron, [self.no_feet])
        self.assertEqual(recommend_recipes(self.me), recommend_recipes(self.me))

    def test_query_count_does_not_grow_with_records(self):
        for menu in (self.macaron, self.cookie, self.bread, self.madeleine, self.macaron):
            self.page(self.me, menu, [self.no_feet] if menu == self.macaron else [])
        for _ in range(50):
            self.recipe('추가', None, 'easy', [])
        # 극복 수 1 + 시작한 레시피 1 + 최근 페이지·버전·증상 3 + 취향 설문 1 + 레시피 1 = 7 (기록·레시피가 늘어도 그대로)
        with self.assertNumQueries(7):
            recommend_recipes(self.me)

    # ---- 베이킹 취향 설문 (BakingProfile) ----

    def survey(self, experience='', interests=()):
        BakingProfile.objects.update_or_create(
            user=self.me, defaults={'experience': experience, 'interests': list(interests)})
        self.me = User.objects.get(pk=self.me.pk)  # 앞에서 읽어 둔 설문이 남지 않게 새로 읽는다

    def set_groups(self):
        for menu, group in [(self.macaron, '쿠키·구움과자'), (self.cookie, '쿠키·구움과자'),
                            (self.madeleine, '쿠키·구움과자'), (self.bread, '식사빵')]:
            menu.group = group
            menu.save()

    def levels(self, items):
        return [Recipe.objects.get(id=i).difficulty for i in self.ids(items)]

    def test_skipped_survey_changes_nothing(self):
        self.set_groups()
        # 새 사용자일 때도, 기록이 있을 때도 설문 행이 없는 것과 건너뛴 것(빈 값)의 결과가 같다
        new_before = recommend_recipes(self.me, k=10)
        self.survey()
        self.assertEqual(recommend_recipes(self.me, k=10), new_before)
        self.assertTrue(all(item['reason'] == '새로 도전해 볼 쉬운 레시피' for item in new_before))

        self.page(self.me, self.macaron, [self.no_feet])
        items = recommend_recipes(self.me)
        # 점수는 설문이 생기기 전 비율 그대로: 기술 1 × 0.6 + 한 단계 위 0.6 × 0.3 + 같은 메뉴 0.1
        self.assertEqual((items[0]['recipeId'], items[0]['score']), (self.r['마카롱 쉬운'].id, 0.88))

    def test_new_confident_user_gets_harder_recipes(self):
        self.survey('confident')
        items = recommend_recipes(self.me, k=3)
        self.assertEqual(self.levels(items), ['hard', 'normal', 'normal'])
        self.assertEqual(items[0]['reason'], '새로 도전해 볼 어려운 레시피')
        self.assertEqual(items[1]['reason'], '새로 도전해 볼 보통 난이도 레시피')

    def test_new_user_gets_interest_recipes_first(self):
        self.set_groups()
        self.survey('first', ['식사빵'])
        items = recommend_recipes(self.me)
        # 관심 분야(식빵, 보통)가 쉬운 레시피보다 먼저, 남는 자리는 서로 다른 메뉴의 쉬운 레시피부터
        self.assertEqual(self.ids(items)[:3], [self.r['식빵'].id, self.r['초코칩쿠키'].id, self.r['쉬운 머핀'].id])
        self.assertEqual(items[0]['reason'], '관심 있다고 고른 식사빵 · 새로 도전해 볼 보통 난이도 레시피')
        self.assertNotIn('관심', items[1]['reason'])

    def test_empty_group_never_matches_interest(self):
        self.survey('', ['식사빵'])  # 메뉴의 중분류가 모두 비어 있음
        self.assertFalse(any('관심' in item['reason'] for item in recommend_recipes(self.me, k=10)))

    def test_interest_adds_score_and_reason_with_records(self):
        self.set_groups()
        self.page(self.me, self.macaron, [self.no_feet])
        self.survey('', ['쿠키·구움과자'])
        top = recommend_recipes(self.me)[0]
        # 기술 0.55 + 한 단계 위 0.6 × 0.25 + 같은 메뉴 0.1 + 관심 분야 0.1
        self.assertEqual((top['recipeId'], top['score']), (self.r['마카롱 쉬운'].id, 0.9))
        self.assertEqual(top['reason'], '피에 없음을 줄이는 마카로나주 연습 · 관심 있다고 고른 쿠키·구움과자'
                                        ' · 한 단계 위 보통 난이도에 도전')

    def test_survey_level_only_counts_with_few_pages(self):
        self.assertEqual(blend_level('easy', 'regular', 0), 'normal')
        self.assertEqual(blend_level('easy', 'confident', 2), 'hard')
        self.assertEqual(blend_level('normal', 'first', 2), 'normal')  # 설문이 기록 실력을 낮추지는 않는다
        self.assertEqual(blend_level('easy', 'confident', 3), 'easy')
        self.assertEqual(blend_level('easy', '', 0), 'easy')

    def test_three_pages_ignore_survey_experience(self):
        for menu in (self.macaron, self.cookie, self.bread):
            self.page(self.me, menu)
        before = recommend_recipes(self.me, k=10)
        self.survey('confident')
        self.assertEqual(recommend_recipes(self.me, k=10), before)
