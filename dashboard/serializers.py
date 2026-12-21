"""대시보드 응답 형식 (스키마 문서용). 값은 views에서 dict로 만든다."""
from rest_framework import serializers

from bakings.serializers import MenuBriefSerializer
from community.serializers import RecipeChangeSerializer


class DashboardQuerySerializer(serializers.Serializer):
    pageId = serializers.IntegerField(required=False, min_value=1)


class DashboardStatsSerializer(serializers.Serializer):
    pageCount = serializers.IntegerField(help_text='내 베이킹 페이지 수')
    versionCount = serializers.IntegerField(help_text='누적 버전 수 (비공개 포함)')
    overcomeCount = serializers.IntegerField(help_text='극복 완료 페이지 수 (별 5개 버전이 있는 페이지)')
    versionsThisMonth = serializers.IntegerField(help_text='이번 달에 쓴 버전 수 (KST)')
    versionsLastMonth = serializers.IntegerField(help_text='지난달에 쓴 버전 수 (KST)')


class DashboardPageSerializer(serializers.Serializer):
    pageId = serializers.IntegerField()
    title = serializers.CharField()
    menu = MenuBriefSerializer()
    status = serializers.CharField()
    versionCount = serializers.IntegerField()
    overcome = serializers.BooleanField()
    lastBakedAt = serializers.DateTimeField(help_text='마지막 버전 작성 시각, 버전이 없으면 페이지 생성 시각')


class RatingPointSerializer(serializers.Serializer):
    versionId = serializers.IntegerField()
    versionNo = serializers.IntegerField()
    rating = serializers.IntegerField(allow_null=True)


class IngredientValueSerializer(serializers.Serializer):
    amount = serializers.FloatField(allow_null=True)
    unit = serializers.CharField(allow_blank=True)
    delta = serializers.FloatField(allow_null=True, help_text='바로 앞 버전 대비 증감 (단위가 같을 때만)')


class IngredientRowSerializer(serializers.Serializer):
    name = serializers.CharField()
    values = IngredientValueSerializer(many=True, allow_null=True,
                                       help_text='versionNos와 같은 순서. 그 버전에 없는 재료는 null')


class IngredientChangesSerializer(serializers.Serializer):
    versionNos = serializers.ListField(child=serializers.IntegerField())
    rows = IngredientRowSerializer(many=True)


class DashboardFocusSerializer(serializers.Serializer):
    pageId = serializers.IntegerField()
    title = serializers.CharField()
    menu = MenuBriefSerializer()
    goal = serializers.CharField(allow_blank=True)
    ratings = RatingPointSerializer(many=True, help_text='목표 달성도 그래프 (사용자 별점)')
    ingredientChanges = IngredientChangesSerializer()


class DashboardRecentVersionSerializer(serializers.Serializer):
    """메인 홈 '최근 남긴 기록' 카드 (OVENOTE-154)"""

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


class DashboardSerializer(serializers.Serializer):
    stats = DashboardStatsSerializer()
    pages = DashboardPageSerializer(many=True)
    focus = DashboardFocusSerializer(allow_null=True, help_text='그래프·배합표를 보여 줄 페이지. 페이지가 없으면 null')
    recentVersion = DashboardRecentVersionSerializer(allow_null=True, help_text='가장 최근에 쓴 내 버전. 없으면 null')
    savedChats = DashboardSavedChatSerializer(many=True, help_text='최근 저장한 대화 3개 (OVENOTE-161)')
    savedChatCount = serializers.IntegerField(help_text='저장한 대화 전체 수')
