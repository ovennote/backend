"""회원 탈퇴 (OVENOTE-175, API 명세 1장 DELETE /users/me/)

탈퇴 = 비활성(is_active=False). 회원 줄은 남기고(남의 글에 단 댓글이 가리킬 곳) 나머지는 비운다.
- 내 기록(페이지→버전·사진·AI 분석, 거기 달린 남의 댓글·좋아요·저장)은 지운다.
  사진 파일과 '나도 같은 실패' 검색 색인은 각 모델의 삭제 시그널이 정리한다.
- 내가 남긴 좋아요·저장·팔로우(양쪽), AI 대화, 오븐 메모도 지운다.
- 남의 글에 단 댓글은 남기고, 작성자는 '탈퇴한 회원'으로 보인다(UserSummarySerializer).
- 이메일·닉네임은 다른 값으로 바꿔 같은 이메일·닉네임으로 다시 가입할 수 있게 하고,
  소개·프로필 사진·지역도 비운다. 비밀번호는 쓸 수 없게 만든다.
- 발급된 refresh 토큰은 모두 폐기한다. access 토큰은 simplejwt가 비활성 회원을 401로 막는다.
"""

from django.db import transaction
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

WITHDRAWN_NICKNAME = '탈퇴한 회원'
WITHDRAWN_EMAIL_DOMAIN = 'withdrawn.invalid'  # .invalid는 실제로 쓸 수 없는 도메인(RFC 2606)


def withdrawn_email(user_id):
    return f'withdrawn-{user_id}@{WITHDRAWN_EMAIL_DOMAIN}'


def withdrawn_nickname(user_id):
    # 닉네임은 unique라 회원마다 달라야 한다. 화면에는 WITHDRAWN_NICKNAME만 보인다
    return f'탈퇴회원{user_id}'


def withdraw(user):
    from accounts.models import BakingProfile, Follow, OvenProfile
    from ai.models import ChatSession
    from bakings.models import VersionPhoto
    from community.models import Bookmark, Like

    with transaction.atomic():
        user.pages.all().delete()
        # 올렸지만 아직 기록에 붙이지 않은 사진
        VersionPhoto.objects.filter(uploader=user).delete()

        Like.objects.filter(user=user).delete()
        Bookmark.objects.filter(user=user).delete()
        Follow.objects.filter(follower=user).delete()
        Follow.objects.filter(following=user).delete()
        ChatSession.objects.filter(user=user).delete()
        OvenProfile.objects.filter(user=user).delete()
        BakingProfile.objects.filter(user=user).delete()

        for token in OutstandingToken.objects.filter(user=user):
            BlacklistedToken.objects.get_or_create(token=token)

        old_image = user.profile_image.name if user.profile_image else ''
        storage = user.profile_image.storage
        user.email = withdrawn_email(user.pk)
        user.nickname = withdrawn_nickname(user.pk)
        user.bio = ''
        user.profile_image = ''
        user.region_nx = None
        user.region_ny = None
        user.is_active = False
        user.set_unusable_password()
        user.save()
        if old_image:
            transaction.on_commit(lambda: storage.delete(old_image))
