"""대시보드 응답 형식 (스키마 문서용). 값은 views에서 dict로 만든다."""
from rest_framework import serializers

from accounts.serializers import UserSummarySerializer
from bakings.serializers import IngredientChangesSerializer, MenuBriefSerializer
from community.serializers import RecipeChangeSerializer


class DashboardQuerySerializer(serializers.Serializer):
    pageId = serializers.IntegerField(required=False, min_value=1)


class DashboardStatsSerializer(serializers.Serializer):
    pageCount = serializers.IntegerField(help_text='내 베이킹 페이지 수')
    versionCount = serializers.IntegerField(help_text='누적 버전 수 (비공개 포함)')
    overcomeCount = serializers.IntegerField(
        help_text='성공한 페이지 수 (결과 만족 또는 별 5개 기록이 있는 페이지, 한 번에 성공 포함)')
    firstTryCount = serializers.IntegerField(help_text='그중 첫 기록부터 성공한(한 번에 성공) 페이지 수')
    versionsThisMonth = serializers.IntegerField(help_text='이번 달에 쓴 버전 수 (KST)')
    versionsLastMonth = serializers.IntegerField(help_text='지난달에 쓴 버전 수 (KST)')


class DashboardPageSerializer(serializers.Serializer):
    pageId = serializers.IntegerField()
    title = serializers.CharField()
    menu = MenuBriefSerializer()
    status = serializers.CharField()
    versionCount = serializers.IntegerField()
    overcome = serializers.BooleanField(help_text='성공한 기록이 있는 페이지 (극복 또는 한 번에 성공)')
    firstTry = serializers.BooleanField(help_text='첫 기록부터 성공 (한 번에 성공)')
    lastBakedAt = serializers.DateTimeField(help_text='마지막 버전 작성 시각, 버전이 없으면 페이지 생성 시각')
    latestVersionId = serializers.IntegerField(allow_null=True, help_text='가장 최근 버전 (OVENOTE-168). 버전이 없으면 null')
    latestRating = serializers.IntegerField(allow_null=True, help_text='가장 최근 버전의 별점. 없으면 null')


class RatingPointSerializer(serializers.Serializer):
    versionId = serializers.IntegerField()
    versionNo = serializers.IntegerField()
    rating = serializers.IntegerField(allow_null=True)


class DashboardFocusSerializer(serializers.Serializer):
    pageId = serializers.IntegerField()
    title = serializers.CharField()
    menu = MenuBriefSerializer()
    goal = serializers.CharField(allow_blank=True)
    ratings = RatingPointSerializer(many=True, help_text='목표 달성도 그래프 (사용자 별점)')
    ingredientChanges = IngredientChangesSerializer()


class DashboardRecentVersionSerializer(serializers.Serializer):
    """메인 홈 '최근 남긴 기록' 카드 (OVENOTE-154), 나의 연구실 '최근 베이킹 기록' 한 줄 (OVENOTE-196)"""

    versionId = serializers.IntegerField()
    versionNo = serializers.IntegerField()
    pageId = serializers.IntegerField()
    pageTitle = serializers.CharField()
    menu = MenuBriefSerializer()
    thumbnailUrl = serializers.CharField(allow_null=True, help_text='버전 첫 사진, 없으면 null')
    resultText = serializers.CharField(help_text='결과 메모(증상 설명)')
    changes = RecipeChangeSerializer(many=True, help_text='같은 페이지 바로 앞 버전(비공개 포함) 대비 바뀐 값')
    isPublic = serializers.BooleanField()
    hasAnalysis = serializers.BooleanField(help_text='저장된 AI 분석이 있으면 true')
    createdAt = serializers.DateTimeField()


class DashboardSavedChatSerializer(serializers.Serializer):
    """저장한 몽실이 대화 (OVENOTE-161, API 명세 14장 ChatSaved와 같은 모양)"""

    sessionId = serializers.IntegerField()
    title = serializers.CharField(help_text='대화 주제 (저장할 때 AI가 정함)')
    summary = serializers.CharField(help_text='2~3문장 요약')
    versionId = serializers.IntegerField(allow_null=True, help_text='"굽는 중" 모드로 보던 내 버전')
    messageCount = serializers.IntegerField()
    savedAt = serializers.DateTimeField()


class MonthActivitySerializer(serializers.Serializer):
    month = serializers.CharField(help_text='YYYY-MM (KST)')
    versionCount = serializers.IntegerField()
    averageRating = serializers.FloatField(allow_null=True, help_text='그 달 버전 별점 평균(소수 첫째 자리). 별점이 없으면 null')


class SymptomCountSerializer(serializers.Serializer):
    symptomId = serializers.IntegerField()
    name = serializers.CharField()
    menuName = serializers.CharField()
    count = serializers.IntegerField(help_text='그 증상을 고른 내 버전 수')
    resolved = serializers.BooleanField(help_text='나온 페이지마다 가장 최근 버전에는 더 이상 없으면 true')


class ChangeCountSerializer(serializers.Serializer):
    field = serializers.ChoiceField(choices=['ovenTemp', 'bakeMinutes', 'restMinutes', 'ingredient'])
    label = serializers.CharField()
    count = serializers.IntegerField(help_text='이 조건을 바꾼 버전 쌍 수')


class ChangeSummarySerializer(serializers.Serializer):
    comparedCount = serializers.IntegerField(help_text='같은 페이지 안 이웃한 버전 쌍 수')
    items = ChangeCountSerializer(many=True)


class ReactionsSerializer(serializers.Serializer):
    publicVersionCount = serializers.IntegerField()
    likesReceived = serializers.IntegerField(help_text='내 버전이 받은 좋아요 (내가 누른 것 제외)')
    commentsReceived = serializers.IntegerField(help_text='내 버전에 달린 남의 댓글')
    bookmarksReceived = serializers.IntegerField(help_text='내 페이지를 레시피북에 담은 수')
    followerCount = serializers.IntegerField()
    followingCount = serializers.IntegerField()


class DashboardRecipeBookItemSerializer(serializers.Serializer):
    pageId = serializers.IntegerField()
    title = serializers.CharField()
    menu = MenuBriefSerializer()
    author = UserSummarySerializer()


class RecipeBookSummarySerializer(serializers.Serializer):
    count = serializers.IntegerField(help_text='레시피북에 담은 페이지 수 (지금 볼 수 있는 것만)')
    recent = DashboardRecipeBookItemSerializer(many=True, help_text='최근 담은 3개')


class DashboardOverviewSerializer(serializers.Serializer):
    """사용자 전체 현황 (OVENOTE-168)"""

    inProgressCount = serializers.IntegerField(help_text='진행 중 페이지 수')
    doneCount = serializers.IntegerField(help_text='완료 페이지 수')
    averageRating = serializers.FloatField(allow_null=True, help_text='내 모든 버전 별점 평균. 없으면 null')
    ratedCount = serializers.IntegerField(help_text='별점을 준 버전 수')
    analyzedVersionCount = serializers.IntegerField(help_text='AI 분석을 받은 버전 수')
    activity = MonthActivitySerializer(many=True, help_text='이번 달 포함 최근 6개월, 오래된 달부터')
    symptoms = SymptomCountSerializer(many=True, help_text='자주 만난 증상 5개')
    changes = ChangeSummarySerializer(help_text='내가 자주 바꾼 조건')
    reactions = ReactionsSerializer()
    recipeBook = RecipeBookSummarySerializer()


class DashboardSerializer(serializers.Serializer):
    stats = DashboardStatsSerializer()
    pages = DashboardPageSerializer(many=True)
    focus = DashboardFocusSerializer(allow_null=True, help_text='그래프·배합표를 보여 줄 페이지. 페이지가 없으면 null')
    overview = DashboardOverviewSerializer()
    recentVersion = DashboardRecentVersionSerializer(allow_null=True, help_text='가장 최근에 쓴 내 버전. 없으면 null')
    savedChats = DashboardSavedChatSerializer(many=True, help_text='최근 저장한 대화 3개 (OVENOTE-161)')
    savedChatCount = serializers.IntegerField(help_text='저장한 대화 전체 수')
