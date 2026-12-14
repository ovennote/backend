from rest_framework import serializers

from accounts.serializers import UserSummarySerializer
from bakings.serializers import MenuBriefSerializer

RECIPE_BOOK_TABS = ['completed', 'bookmarks']


class RecipeBookQuerySerializer(serializers.Serializer):
    tab = serializers.ChoiceField(choices=RECIPE_BOOK_TABS, default='completed', required=False)


# ---- 응답 스키마 (뷰가 dict를 직접 만들고, 문서·검증용으로만 쓴다) ----


class RecipeChangeSerializer(serializers.Serializer):
    field = serializers.ChoiceField(choices=['ovenTemp', 'bakeMinutes', 'restMinutes', 'ingredient'])
    label = serializers.CharField(help_text='온도 / 굽기 / 휴지·발효·건조 / 재료 이름')
    before = serializers.FloatField(allow_null=True)
    after = serializers.FloatField(allow_null=True)
    unit = serializers.CharField(allow_blank=True)


class RecipeHighlightSerializer(serializers.Serializer):
    versionId = serializers.IntegerField()
    versionNo = serializers.IntegerField()
    rating = serializers.IntegerField(allow_null=True)
    thumbnailUrl = serializers.CharField(allow_null=True)
    resultText = serializers.CharField(help_text='대표 버전의 증상·결과 설명')
    createdAt = serializers.DateTimeField()
    changes = RecipeChangeSerializer(many=True, help_text='바로 앞 버전 대비 바뀐 값 (첫 버전이면 빈 목록)')


class RecipeBookItemSerializer(serializers.Serializer):
    pageId = serializers.IntegerField()
    title = serializers.CharField()
    menu = MenuBriefSerializer()
    author = UserSummarySerializer()
    coverImageUrl = serializers.CharField(allow_blank=True)
    status = serializers.CharField()
    versionCount = serializers.IntegerField(help_text='보는 사람에게 보이는 버전 수')
    latestVersionNo = serializers.IntegerField(allow_null=True)
    overcomeBadge = serializers.BooleanField()
    highlight = RecipeHighlightSerializer(allow_null=True, help_text='별 5개 최신 버전, 없으면 최신 버전')
    bookmarkedAt = serializers.DateTimeField(allow_null=True, help_text='북마크 탭에서만 값이 있음')


class RecipeBookSerializer(serializers.Serializer):
    completedCount = serializers.IntegerField()
    bookmarkCount = serializers.IntegerField()
    items = RecipeBookItemSerializer(many=True)
    page = serializers.IntegerField()
    size = serializers.IntegerField()
    total = serializers.IntegerField()


class BookmarkStateSerializer(serializers.Serializer):
    isBookmarked = serializers.BooleanField()
    bookmarkCount = serializers.IntegerField()
