from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import AIAnalysis, AIComparison
from .recommendations import hydrate_recommendations

SOURCE_TITLE_LENGTH = 40


class AnalysisSourceSerializer(serializers.Serializer):
    id = serializers.CharField()
    title = serializers.CharField()


class AnalysisRecommendationSerializer(serializers.Serializer):
    """같은 실패를 극복한 공개 글 (OVENOTE-119)"""

    versionId = serializers.IntegerField(help_text='비슷한 실패를 적은 버전')
    versionNo = serializers.IntegerField()
    pageId = serializers.IntegerField()
    pageTitle = serializers.CharField()
    authorNickname = serializers.CharField()
    menuName = serializers.CharField()
    symptoms = serializers.ListField(child=serializers.CharField())
    similarity = serializers.FloatField(help_text='0~1. 증상 태그 겹침 70% + 증상 설명 글자 유사도 30%')
    solvedInVersionId = serializers.IntegerField(help_text='그 페이지에서 별 5개로 극복한 버전')


class AnalysisPhotoSerializer(serializers.Serializer):
    """AI가 분석할 때 함께 본 사진 (OVENOTE-92). 버전 사진(VersionImage)과 같은 모양"""

    imageId = serializers.IntegerField()
    url = serializers.CharField()


def _source_items(sources):
    """참고자료 본문 목록을 화면용 칩 {id, title}로. 본문이 길어서 앞부분만 제목으로 쓴다."""
    items = []
    for n, source in enumerate(sources, start=1):
        if isinstance(source, dict):
            items.append({'id': str(source.get('id', f'R{n}')), 'title': str(source.get('title', ''))})
            continue
        text = ' '.join(str(source).split())
        title = text if len(text) <= SOURCE_TITLE_LENGTH else f'{text[:SOURCE_TITLE_LENGTH]}…'
        items.append({'id': f'R{n}', 'title': title})
    return items


class AnalysisResultSerializer(serializers.ModelSerializer):
    """저장된 버전 분석 (API 명세 8-1 AnalysisResult)"""

    analysisId = serializers.IntegerField(source='id')
    versionId = serializers.IntegerField(source='version_id')
    type = serializers.SerializerMethodField()
    isGuess = serializers.BooleanField(source='is_guess')
    sources = serializers.SerializerMethodField()
    recommendations = serializers.SerializerMethodField()
    photos = serializers.SerializerMethodField()
    promptVersion = serializers.CharField(source='prompt_version')
    createdAt = serializers.DateTimeField(source='created_at')

    class Meta:
        model = AIAnalysis
        fields = [
            'analysisId', 'versionId', 'type', 'cause', 'improvements', 'isGuess',
            'sources', 'recommendations', 'photos', 'model', 'promptVersion', 'createdAt',
        ]

    def get_type(self, obj) -> str:
        return 'result'

    @extend_schema_field(AnalysisSourceSerializer(many=True))
    def get_sources(self, obj):
        return _source_items(obj.sources)

    # 저장된 스냅샷을 지금도 공개인 글만 최신 정보로 채운다 (OVENOTE-119)
    @extend_schema_field(AnalysisRecommendationSerializer(many=True))
    def get_recommendations(self, obj):
        return hydrate_recommendations(obj.recommendations)

    @extend_schema_field(AnalysisPhotoSerializer(many=True))
    def get_photos(self, obj):
        """AI가 본 사진 중 지금도 글에 남아 있는 것만, 보낸 순서대로. 이 기능 전에 한 분석은 빈 목록"""
        if not obj.photo_ids:
            return []
        current = {photo.pk: photo for photo in obj.version.photos.all()}
        request = self.context.get('request')
        items = []
        for pk in obj.photo_ids:
            photo = current.get(pk)
            if photo is None:
                continue
            url = photo.image.url
            items.append({'imageId': pk, 'url': request.build_absolute_uri(url) if request else url})
        return items


class AnalysisQuestionSerializer(serializers.Serializer):
    """되묻기 (저장 안 함)"""

    type = serializers.ChoiceField(choices=['question'])
    questions = serializers.ListField(child=serializers.CharField())


class AnalysisConflictSerializer(serializers.Serializer):
    code = serializers.CharField()
    message = serializers.CharField()
    analysis = AnalysisResultSerializer()


class AnalysisAnswersSerializer(serializers.Serializer):
    answers = serializers.ListField(
        child=serializers.CharField(max_length=300, trim_whitespace=True),
        min_length=1, max_length=3,
    )


# ---- 베이킹 챗봇 (OVENOTE-108, API 명세 14장) ----

CHAT_CONTENT_MAX = 1000


class ChatSessionCreateSerializer(serializers.Serializer):
    versionId = serializers.IntegerField(required=False, allow_null=True, min_value=1,
                                         help_text='내 버전 화면에서 열 때 → "굽는 중" 모드')


class ChatSessionSerializer(serializers.Serializer):
    sessionId = serializers.IntegerField(source='id')
    versionId = serializers.IntegerField(source='version_id', allow_null=True)
    createdAt = serializers.DateTimeField(source='created_at')


class ChatSessionItemSerializer(serializers.Serializer):
    sessionId = serializers.IntegerField(source='id')
    title = serializers.CharField(help_text='첫 질문 앞부분(저장하면 AI가 정한 주제). 아직 질문이 없으면 빈 문자열')
    versionId = serializers.IntegerField(source='version_id', allow_null=True)
    lastMessageAt = serializers.DateTimeField(source='last_message_at')
    summary = serializers.CharField(help_text='저장한 대화의 요약 (OVENOTE-161). 저장 안 했으면 빈 문자열')
    savedAt = serializers.DateTimeField(source='saved_at', allow_null=True, help_text='저장 안 했으면 null')


class ChatSessionListQuerySerializer(serializers.Serializer):
    saved = serializers.BooleanField(required=False, help_text='true면 저장한 대화만 (저장한 순)')


class ChatSavedSerializer(serializers.Serializer):
    """저장한 대화 (OVENOTE-161). 대시보드 savedChats와 같은 모양"""

    sessionId = serializers.IntegerField(source='id')
    title = serializers.CharField()
    summary = serializers.CharField()
    versionId = serializers.IntegerField(source='version_id', allow_null=True)
    messageCount = serializers.IntegerField(source='message_count')
    savedAt = serializers.DateTimeField(source='saved_at')


class ChatDraftRequestSerializer(serializers.Serializer):
    """기록할 페이지. 빼면 대화가 보던 버전을 기준으로 삼는다"""

    pageId = serializers.IntegerField(required=False, allow_null=True, min_value=1)


class ChatDraftSuggestionSerializer(serializers.Serializer):
    """제안 1개. kind=bake면 field는 ovenTemp·bakeMinutes·restMinutes·restType, ingredient면 재료 이름"""

    kind = serializers.ChoiceField(choices=['bake', 'ingredient'])
    field = serializers.CharField()
    label = serializers.CharField()
    unit = serializers.CharField(allow_blank=True)
    before = serializers.JSONField(allow_null=True, help_text='기준 버전의 값. 없으면 null(새 재료·첫 기록)')
    beforeUnit = serializers.CharField(allow_blank=True)
    after = serializers.JSONField(help_text='바꿀 값. 숫자(restType만 글자)')
    reason = serializers.CharField(allow_blank=True)


class ChatDraftSerializer(serializers.Serializer):
    """POST /chat/sessions/{id}/record-draft/ 응답 (OVENOTE-164)"""

    sessionId = serializers.IntegerField()
    baseVersionId = serializers.IntegerField(allow_null=True)
    baseVersionNo = serializers.IntegerField(allow_null=True)
    suggestions = ChatDraftSuggestionSerializer(many=True)


class ChatMessageSerializer(serializers.Serializer):
    messageId = serializers.IntegerField(source='id')
    role = serializers.ChoiceField(choices=['user', 'assistant'])
    content = serializers.CharField()
    sources = AnalysisSourceSerializer(many=True)
    createdAt = serializers.DateTimeField(source='created_at')


class ChatMessageCreateSerializer(serializers.Serializer):
    content = serializers.CharField(max_length=CHAT_CONTENT_MAX, trim_whitespace=True)


class ChatLimitSerializer(serializers.Serializer):
    code = serializers.CharField()
    message = serializers.CharField()
    limit = serializers.IntegerField()
    resetAt = serializers.DateTimeField(help_text='제한이 풀리는 시각(내일 0시, KST)')


# ---- 비교 분석 (OVENOTE-158, API 명세 8-2) ----

class ComparisonSerializer(serializers.ModelSerializer):
    """저장된 비교 분석 (API 명세 8-2 Comparison)

    canRecompare는 페이지 주인에게만 의미가 있어서 남에게는 늘 false (비공개 버전이 새로 생겼는지 드러내지 않게).
    """

    comparisonId = serializers.IntegerField(source='id')
    pageId = serializers.IntegerField(source='page_id')
    versionIds = serializers.ListField(source='version_ids', child=serializers.IntegerField())
    coveredVersionCount = serializers.IntegerField(source='covered_version_count')
    canRecompare = serializers.SerializerMethodField()
    effectiveChanges = serializers.ListField(source='effective_changes', child=serializers.CharField())
    ineffectiveChanges = serializers.ListField(source='ineffective_changes', child=serializers.CharField())
    nextSuggestion = serializers.ListField(source='next_suggestion', child=serializers.CharField())
    isPublic = serializers.BooleanField(source='is_public')
    promptVersion = serializers.CharField(source='prompt_version')
    createdAt = serializers.DateTimeField(source='created_at')

    class Meta:
        model = AIComparison
        fields = [
            'comparisonId', 'pageId', 'versionIds', 'coveredVersionCount', 'canRecompare',
            'effectiveChanges', 'ineffectiveChanges', 'nextSuggestion', 'isPublic', 'model',
            'promptVersion', 'createdAt',
        ]

    def get_canRecompare(self, obj) -> bool:
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if user is None or user.id != obj.page.user_id:
            return False
        current = list(obj.page.versions.values_list('id', flat=True))
        return len(current) >= 2 and obj.is_outdated(current)


class ComparisonRequestSerializer(serializers.Serializer):
    isPublic = serializers.BooleanField(
        required=False, help_text='비교 결과 공개 여부. 비공개 버전이 섞여 있으면 필수, 아니면 생략 시 공개',
    )


class ComparisonVisibilitySerializer(serializers.Serializer):
    isPublic = serializers.BooleanField()


class ComparisonConflictSerializer(serializers.Serializer):
    code = serializers.CharField()
    message = serializers.CharField()
    comparison = ComparisonSerializer()
