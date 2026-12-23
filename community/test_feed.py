"""피드·하트·댓글 API (OVENOTE-123, API 명세 10장)"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Follow
from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionSymptom

from .models import Bookmark, Comment, Like

User = get_user_model()
FEED_URL = reverse('community:feed')


def likes_url(version_id):
    return reverse('community:version-likes', args=[version_id])


def comments_url(version_id):
    return reverse('community:version-comments', args=[version_id])


def comment_url(comment_id):
    return reverse('community:comment-detail', args=[comment_id])


def version_url(version_id):
    return reverse('bakings:version-detail', args=[version_id])


class FeedFixture(TestCase):
    def setUp(self):
        cache.clear()
        self.cookie = Menu.objects.create(name='초코칩 쿠키', category='제과')
        self.macaron = Menu.objects.create(name='마카롱', category='제과')
        self.spread = SymptomTag.objects.create(menu=self.cookie, name='너무 퍼짐')
        self.hard = SymptomTag.objects.create(menu=self.cookie, name='딱딱함')
        self.hollow = SymptomTag.objects.create(menu=self.macaron, name='속 빔')

        self.me = User.objects.create_user(email='me@example.com', password='pw', nickname='도연')
        self.other = User.objects.create_user(email='o@example.com', password='pw', nickname='유정')
        self.third = User.objects.create_user(email='t@example.com', password='pw', nickname='세번째')
        self.client = APIClient()
        self.base = timezone.now() - timedelta(days=1)

    def login(self, user):
        self.client.force_authenticate(user)

    def page(self, user, menu, title):
        return BakingPage.objects.create(user=user, menu=menu, title=title)

    def version(self, page, no, *, minutes=0, is_public=True, rating=None, temp=180, symptoms=(),
                text='결과 설명', ingredients=None):
        version = Version.objects.create(
            page=page, version_no=no, oven_temp=temp, bake_minutes=12, symptom_text=text,
            is_public=is_public, rating=rating, ingredients=ingredients or [],
        )
        Version.objects.filter(pk=version.pk).update(created_at=self.base + timedelta(minutes=minutes))
        for tag in symptoms:
            VersionSymptom.objects.create(version=version, tag=tag)
        version.refresh_from_db()
        return version


class FeedTests(FeedFixture):
    def setUp(self):
        super().setUp()
        self.cookie_page = self.page(self.other, self.cookie, '조금 덜 달게, 초코칩 쿠키')
        self.c1 = self.version(self.cookie_page, 1, minutes=1, temp=180,
                               ingredients=[{'name': '설탕', 'amount': 80, 'unit': 'g'}])
        # 비공개 ver2는 피드에도, '바꾼 점' 비교 대상에도 들어가지 않는다
        self.c2 = self.version(self.cookie_page, 2, minutes=2, is_public=False, temp=170)
        self.c3 = self.version(self.cookie_page, 3, minutes=3, temp=175, symptoms=[self.hard, self.spread],
                               text='단맛이 더 편안해졌어요',
                               ingredients=[{'name': '설탕', 'amount': 70, 'unit': 'g'}])
        self.macaron_page = self.page(self.third, self.macaron, '속이 꽉 찬 바닐라 마카롱')
        self.m1 = self.version(self.macaron_page, 1, minutes=4, rating=5, symptoms=[self.hollow])
        self.mine_page = self.page(self.me, self.cookie, '내 쿠키')
        self.mine = self.version(self.mine_page, 1, minutes=5)

    def ids(self, response):
        return [item['versionId'] for item in response.data['items']]

    def test_anonymous_sees_public_versions_latest_first(self):
        response = self.client.get(FEED_URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.ids(response), [self.mine.id, self.m1.id, self.c3.id, self.c1.id])
        self.assertEqual(response.data['total'], 4)

    def test_logged_in_feed_excludes_my_versions(self):
        self.login(self.me)
        response = self.client.get(FEED_URL)
        self.assertEqual(self.ids(response), [self.m1.id, self.c3.id, self.c1.id])

    def test_item_fields(self):
        response = self.client.get(FEED_URL)
        item = next(i for i in response.data['items'] if i['versionId'] == self.c3.id)
        self.assertEqual(item['pageId'], self.cookie_page.id)
        self.assertEqual(item['versionNo'], 3)
        self.assertEqual(item['pageTitle'], '조금 덜 달게, 초코칩 쿠키')
        self.assertEqual(item['menuId'], self.cookie.id)
        self.assertEqual(item['menuName'], '초코칩 쿠키')
        self.assertEqual(item['author']['nickname'], '유정')
        self.assertIn('/static/menus/', item['thumbnailUrl'])  # 사진 없음 → 메뉴 기본 이미지
        self.assertEqual(item['symptoms'], ['딱딱함', '너무 퍼짐'])  # 고른 순서
        self.assertEqual(item['resultText'], '단맛이 더 편안해졌어요')
        # 비공개 ver2(170℃)를 건너뛰고 공개 ver1과 비교
        self.assertEqual(
            [(c['label'], c['before'], c['after']) for c in item['changes']],
            [('온도', 180, 175), ('설탕', 80, 70)],
        )
        self.assertEqual((item['likeCount'], item['commentCount']), (0, 0))
        self.assertFalse(item['isLiked'])
        self.assertFalse(item['isBookmarked'])
        self.assertFalse(item['overcomeBadge'])

        first = next(i for i in response.data['items'] if i['versionId'] == self.c1.id)
        self.assertEqual(first['changes'], [])
        macaron = next(i for i in response.data['items'] if i['versionId'] == self.m1.id)
        self.assertTrue(macaron['overcomeBadge'])

    def test_counts_and_my_state(self):
        Like.objects.create(user=self.me, version=self.c3)
        Like.objects.create(user=self.third, version=self.c3)
        Comment.objects.create(user=self.third, version=self.c3, content='좋아요')
        Bookmark.objects.create(user=self.me, page=self.cookie_page)
        self.login(self.me)
        response = self.client.get(FEED_URL)
        items = {i['versionId']: i for i in response.data['items']}
        self.assertEqual((items[self.c3.id]['likeCount'], items[self.c3.id]['commentCount']), (2, 1))
        self.assertTrue(items[self.c3.id]['isLiked'])
        self.assertFalse(items[self.m1.id]['isLiked'])
        # 북마크는 페이지 단위라 같은 페이지의 ver1에도 표시
        self.assertTrue(items[self.c1.id]['isBookmarked'])
        self.assertFalse(items[self.m1.id]['isBookmarked'])

    def test_menu_filter(self):
        response = self.client.get(FEED_URL, {'menuId': self.macaron.id})
        self.assertEqual(self.ids(response), [self.m1.id])

    def test_category_filter(self):
        bread = Menu.objects.create(name='식빵', category='제빵')
        b1 = self.version(self.page(self.other, bread, '식빵 연습'), 1, minutes=50)
        self.assertEqual(self.ids(self.client.get(FEED_URL, {'category': '제빵'})), [b1.id])
        pastry = self.ids(self.client.get(FEED_URL, {'category': '제과'}))
        self.assertNotIn(b1.id, pastry)
        self.assertIn(self.m1.id, pastry)
        # 메뉴와 함께 오면 둘 다 맞아야 한다 (화면은 메뉴의 분류를 같이 보낸다)
        self.assertEqual(self.ids(self.client.get(FEED_URL, {'category': '제빵', 'menuId': self.macaron.id})), [])
        self.assertEqual(self.client.get(FEED_URL, {'category': '케이크'}).status_code, 400)

    def test_group_filter(self):
        """중분류 (OVENOTE-172)"""
        Menu.objects.filter(pk__in=[self.cookie.pk, self.macaron.pk]).update(group='쿠키·구움과자')
        cake = Menu.objects.create(name='제누와즈', category='제과', group='스펀지·버터 케이크')
        g1 = self.version(self.page(self.other, cake, '제누와즈 연습'), 1, minutes=50)
        cookies = self.ids(self.client.get(FEED_URL, {'group': '쿠키·구움과자'}))
        self.assertIn(self.m1.id, cookies)
        self.assertNotIn(g1.id, cookies)
        self.assertEqual(self.ids(self.client.get(FEED_URL, {'group': '스펀지·버터 케이크'})), [g1.id])
        self.assertEqual(self.ids(self.client.get(FEED_URL, {'category': '제빵', 'group': '스펀지·버터 케이크'})), [])
        self.assertEqual(self.ids(self.client.get(FEED_URL, {'group': '없는 중분류'})), [])
        # 빈 값은 필터 없음
        self.assertIn(g1.id, self.ids(self.client.get(FEED_URL, {'group': ''})))

    def test_other_category(self):
        etc = Menu.objects.create(name='기타', category='기타', group='기타')
        e1 = self.version(self.page(self.other, etc, '약과 만들기'), 1, minutes=50)
        self.assertEqual(self.ids(self.client.get(FEED_URL, {'category': '기타'})), [e1.id])

    def test_symptom_filter_matches_any_without_duplicates(self):
        response = self.client.get(FEED_URL, {'symptomIds': f'{self.spread.id},{self.hard.id}'})
        self.assertEqual(self.ids(response), [self.c3.id])
        self.assertEqual(response.data['total'], 1)

    def test_search_title_tag_and_text(self):
        self.assertEqual(self.ids(self.client.get(FEED_URL, {'q': '바닐라'})), [self.m1.id])
        self.assertEqual(self.ids(self.client.get(FEED_URL, {'q': '퍼짐'})), [self.c3.id])
        self.assertEqual(self.ids(self.client.get(FEED_URL, {'q': '편안'})), [self.c3.id])
        self.assertEqual(self.ids(self.client.get(FEED_URL, {'q': '  마카롱 '})), [self.m1.id])

    def test_popular_sort_by_likes_then_latest(self):
        Like.objects.create(user=self.me, version=self.c1)
        Like.objects.create(user=self.third, version=self.c1)
        Like.objects.create(user=self.me, version=self.m1)
        self.login(self.me)
        response = self.client.get(FEED_URL, {'sort': 'popular'})
        self.assertEqual(self.ids(response), [self.c1.id, self.m1.id, self.c3.id])

    def test_following_requires_login(self):
        response = self.client.get(FEED_URL, {'type': 'following'})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data['code'], 'AUTH_REQUIRED')

    def test_following_shows_only_followed_people(self):
        self.login(self.me)
        self.assertEqual(self.client.get(FEED_URL, {'type': 'following'}).data['items'], [])
        Follow.objects.create(follower=self.me, following=self.third)
        # 남이 팔로우한 관계는 내 팔로잉 피드에 영향 없음
        Follow.objects.create(follower=self.third, following=self.other)
        response = self.client.get(FEED_URL, {'type': 'following'})
        self.assertEqual(self.ids(response), [self.m1.id])

    def test_invalid_query(self):
        too_many = ','.join(str(i) for i in range(1, 32))
        for params in ({'symptomIds': 'a,b'}, {'symptomIds': '0'}, {'symptomIds': too_many},
                       {'sort': 'old'}, {'type': 'x'},
                       {'menuId': 'x'}, {'q': 'x' * 51}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(FEED_URL, params).status_code, 400)

    def test_page_size(self):
        response = self.client.get(FEED_URL, {'size': 2, 'page': 2})
        self.assertEqual(self.ids(response), [self.c3.id, self.c1.id])
        self.assertEqual((response.data['page'], response.data['size'], response.data['total']), (2, 2, 4))

    def test_browse_sizes_up_to_90(self):
        # 탐색 화면의 30·60·90개씩 보기 (OVENOTE-182). 90을 넘기면 90으로 자른다
        for size in (30, 60, 90):
            self.assertEqual(self.client.get(FEED_URL, {'size': size}).data['size'], size)
        self.assertEqual(self.client.get(FEED_URL, {'size': 500}).data['size'], 90)

    def test_query_count_does_not_grow_with_items(self):
        self.login(self.me)
        with CaptureQueriesContext(connection) as before:
            self.client.get(FEED_URL)
        for n in range(5):
            page = self.page(self.third, self.cookie, f'추가 {n}')
            self.version(page, 1, minutes=10 + n, symptoms=[self.spread])
            self.version(page, 2, minutes=20 + n)
        with CaptureQueriesContext(connection) as after:
            self.client.get(FEED_URL)
        self.assertEqual(len(before), len(after))


class SymptomListTests(FeedFixture):
    def test_lists_all_menus_symptoms_without_login(self):
        response = self.client.get(reverse('bakings:symptom-list'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [
            {'symptomId': self.spread.id, 'menuId': self.cookie.id, 'name': '너무 퍼짐'},
            {'symptomId': self.hard.id, 'menuId': self.cookie.id, 'name': '딱딱함'},
            {'symptomId': self.hollow.id, 'menuId': self.macaron.id, 'name': '속 빔'},
        ])


class LikeTests(FeedFixture):
    def setUp(self):
        super().setUp()
        self.page_ = self.page(self.other, self.cookie, '유정 쿠키')
        self.public = self.version(self.page_, 1)
        self.private = self.version(self.page_, 2, is_public=False)

    def test_requires_login(self):
        self.assertEqual(self.client.post(likes_url(self.public.id)).status_code, 401)

    def test_like_twice_is_idempotent(self):
        self.login(self.me)
        for _ in range(2):
            response = self.client.post(likes_url(self.public.id))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, {'isLiked': True, 'likeCount': 1})
        self.login(self.third)
        self.assertEqual(self.client.post(likes_url(self.public.id)).data['likeCount'], 2)

    def test_unlike_twice_is_idempotent(self):
        Like.objects.create(user=self.me, version=self.public)
        self.login(self.me)
        for _ in range(2):
            response = self.client.delete(likes_url(self.public.id))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, {'isLiked': False, 'likeCount': 0})

    def test_hidden_or_missing_version_is_404(self):
        self.login(self.me)
        for version_id in (self.private.id, 99999):
            response = self.client.post(likes_url(version_id))
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.data['code'], 'VERSION_NOT_FOUND')
        # 작성자는 자기 비공개 버전에도 하트를 누를 수 있다
        self.login(self.other)
        self.assertEqual(self.client.post(likes_url(self.private.id)).status_code, 200)

    def test_version_detail_shows_real_counts(self):
        Like.objects.create(user=self.me, version=self.public)
        Like.objects.create(user=self.third, version=self.public)
        Comment.objects.create(user=self.third, version=self.public, content='a')
        self.login(self.me)
        data = self.client.get(version_url(self.public.id)).data
        self.assertEqual((data['likeCount'], data['commentCount'], data['isLiked']), (2, 1, True))
        self.client.force_authenticate(None)
        data = self.client.get(version_url(self.public.id)).data
        self.assertEqual((data['likeCount'], data['isLiked']), (2, False))


class CommentTests(FeedFixture):
    def setUp(self):
        super().setUp()
        self.page_ = self.page(self.other, self.cookie, '유정 쿠키')
        self.public = self.version(self.page_, 1)
        self.private = self.version(self.page_, 2, is_public=False)

    def test_list_is_public_and_oldest_first(self):
        first = Comment.objects.create(user=self.me, version=self.public, content='처음')
        second = Comment.objects.create(user=self.third, version=self.public, content='다음')
        response = self.client.get(comments_url(self.public.id))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([c['commentId'] for c in response.data['items']], [first.id, second.id])
        self.assertEqual(response.data['items'][0]['author']['nickname'], '도연')
        self.assertFalse(response.data['items'][0]['isMine'])
        self.login(self.me)
        response = self.client.get(comments_url(self.public.id))
        self.assertEqual([c['isMine'] for c in response.data['items']], [True, False])

    def test_create(self):
        self.login(self.me)
        response = self.client.post(comments_url(self.public.id), {'content': '  저도 해 볼게요  '}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['content'], '저도 해 볼게요')
        self.assertEqual(response.data['versionId'], self.public.id)
        self.assertTrue(response.data['isMine'])
        self.assertEqual(Comment.objects.get().user, self.me)

    def test_create_validation(self):
        self.login(self.me)
        for content in ('', '   ', 'x' * 501):
            with self.subTest(length=len(content)):
                response = self.client.post(comments_url(self.public.id), {'content': content}, format='json')
                self.assertEqual(response.status_code, 400)
        self.assertEqual(
            self.client.post(comments_url(self.public.id), {'content': 'x' * 500}, format='json').status_code, 201,
        )

    def test_create_requires_login(self):
        response = self.client.post(comments_url(self.public.id), {'content': 'a'}, format='json')
        self.assertEqual(response.status_code, 401)

    def test_hidden_version_is_404(self):
        self.assertEqual(self.client.get(comments_url(self.private.id)).status_code, 404)
        self.login(self.me)
        response = self.client.post(comments_url(self.private.id), {'content': 'a'}, format='json')
        self.assertEqual(response.status_code, 404)

    def test_update_and_delete_own(self):
        comment = Comment.objects.create(user=self.me, version=self.public, content='처음')
        self.login(self.me)
        response = self.client.patch(comment_url(comment.id), {'content': '고친 내용'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['content'], '고친 내용')
        self.assertEqual(self.client.patch(comment_url(comment.id), {'content': ''}, format='json').status_code, 400)
        self.assertEqual(self.client.delete(comment_url(comment.id)).status_code, 204)
        self.assertFalse(Comment.objects.exists())

    def test_others_comment_is_403(self):
        comment = Comment.objects.create(user=self.third, version=self.public, content='남의 댓글')
        # 버전 작성자도 남의 댓글은 고치거나 지울 수 없다 (명세: 본인만)
        self.login(self.other)
        response = self.client.delete(comment_url(comment.id))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['code'], 'NOT_COMMENT_OWNER')
        self.assertEqual(
            self.client.patch(comment_url(comment.id), {'content': 'x'}, format='json').status_code, 403,
        )

    def test_comment_on_hidden_version_is_404(self):
        comment = Comment.objects.create(user=self.me, version=self.public, content='a')
        Version.objects.filter(pk=self.public.pk).update(is_public=False)
        self.login(self.me)
        response = self.client.delete(comment_url(comment.id))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['code'], 'COMMENT_NOT_FOUND')
        self.assertEqual(self.client.delete(comment_url(99999)).status_code, 404)

    def test_deleting_version_removes_likes_and_comments(self):
        Like.objects.create(user=self.me, version=self.public)
        Comment.objects.create(user=self.me, version=self.public, content='a')
        self.public.delete()
        self.assertFalse(Like.objects.exists())
        self.assertFalse(Comment.objects.exists())
