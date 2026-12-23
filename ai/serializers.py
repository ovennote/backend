import re

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from bakings.models import Menu

from .models import AIAnalysis, AIComparison
from .paragraph import analysis_summary
from .recommendations import hydrate_recommendations

SOURCE_TITLE_LENGTH = 40


class AnalysisSourceSerializer(serializers.Serializer):
    id = serializers.CharField()
    title = serializers.CharField()
    snippet = serializers.CharField(required=False, help_text='이 기록과 가장 관련 있는 한 줄 (펼치지 않아도 무슨 내용인지 알 수 있게)')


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


SNIPPET_LENGTH = 80


def _bigrams(text: str) -> set[str]:
    plain = re.sub(r'[\W_]+', '', text)
    return {plain[i:i + 2] for i in range(len(plain) - 1)}


def _source_title(text: str) -> str:
    """팀 시드 자료("[마카롱] 증상: 피에 없음 - …")는 "[마카롱] 피에 없음"으로, 나머지는 앞부분을 제목으로."""
    head = text.split('\n', 1)[0]
    if head.startswith('[') and ' - ' in head:
        head = head.split(' - ', 1)[0].replace(' 증상:', '')
    return head if len(head) <= SOURCE_TITLE_LENGTH else f'{head[:SOURCE_TITLE_LENGTH]}…'


def _source_snippet(text: str, focus: str) -> str:
    """자료를 짧은 조각(줄·문장·'; ' 단위)으로 나눠, focus(분석 원인·개선)와 글자가 가장 많이 겹치는 한 조각.
    팀 시드는 "원인: …" / "개선: …"처럼 어느 칸에서 왔는지 붙인다. focus가 없으면 첫 조각."""
    pieces = []
    for line in text.split('\n'):
        label = ''
        for name, short in (('주요 원인:', '원인'), ('개선 방법:', '개선')):
            if line.startswith(name):
                label, line = short, line[len(name):]
        for piece in re.split(r';\s*|(?<=[.!?다요])\s+', line):
            piece = piece.strip()
            if len(piece) >= 4:
                pieces.append(f'{label}: {piece}' if label else piece)
    if not pieces:
        return ''
    best = pieces[0]
    if focus:
        want = _bigrams(focus)
        best = max(pieces, key=lambda p: len(_bigrams(p) & want))
    return best if len(best) <= SNIPPET_LENGTH else f'{best[:SNIPPET_LENGTH]}…'


def _source_items(sources, focus: str = ''):
    """참고자료 본문 목록을 화면용 칩 {id, title, snippet}으로.
    제목만 잘라 보이면 "주요 원…"처럼 뜻을 알 수 없어서, 이 기록과 관련된 핵심 한 줄(snippet)을 함께 준다."""
    items = []
    for n, source in enumerate(sources, start=1):
        if isinstance(source, dict):
            text = str(source.get('text') or source.get('title', ''))
            items.append({'id': str(source.get('id', f'R{n}')), 'title': str(source.get('title', '')),
                          'snippet': _source_snippet(text, focus)})
            continue
        text = str(source)
        items.append({'id': f'R{n}', 'title': _source_title(text),
                      'snippet': _source_snippet(text, focus)})
    return items


class AnalysisResultSerializer(serializers.ModelSerializer):
    """저장된 버전 분석 (API 명세 8-1 AnalysisResult)"""

    analysisId = serializers.IntegerField(source='id')
    versionId = serializers.IntegerField(source='version_id')
    type = serializers.SerializerMethodField()
    summary = serializers.SerializerMethodField()
    isGuess = serializers.BooleanField(source='is_guess')
    sources = serializers.SerializerMethodField()
    recommendations = serializers.SerializerMethodField()
    photos = serializers.SerializerMethodField()
    # 사진에서만 보인 증상(태그에 없는 것, 메뉴 증상 이름). 이 기능 전에 한 분석·사진 없는 분석은 빈 목록 (OVENOTE-195)
    photoSymptoms = serializers.ListField(source='photo_symptoms', child=serializers.CharField())
    promptVersion = serializers.CharField(source='prompt_version')
    createdAt = serializers.DateTimeField(source='created_at')

    class Meta:
        model = AIAnalysis
        fields = [
            'analysisId', 'versionId', 'type', 'summary', 'cause', 'improvements', 'isGuess',
            'sources', 'recommendations', 'photos', 'photoSymptoms', 'model', 'promptVersion', 'createdAt',
        ]

    def get_type(self, obj) -> str:
        return 'result'

    # 원인 + 다음 시도 제안을 이어 쓴 한 문단 (OVENOTE-170). 화면은 이것만 크게 보여 준다
    def get_summary(self, obj) -> str:
        return analysis_summary(obj.cause, obj.improvements, obj.is_guess)

    @extend_schema_field(AnalysisSourceSerializer(many=True))
    def get_sources(self, obj):
        focus = ' '.join([obj.cause, *[str(i) for i in obj.improvements or []]])
        return _source_items(obj.sources, focus)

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
    steps = serializers.ListField(
        child=serializers.CharField(),
        help_text='대화에서 고른 만드는 순서(한 줄에 한 단계). 대화에 순서가 없으면 [] (OVENOTE-202)',
    )


class ChatRecordPageRequestSerializer(serializers.Serializer):
    """기록할 메뉴. 빼면 대화에서 메뉴를 찾는다"""

    menuId = serializers.PrimaryKeyRelatedField(
        source='menu', queryset=Menu.objects.all(), required=False, allow_null=True,
    )


class ChatRecordMenuSerializer(serializers.Serializer):
    menuId = serializers.IntegerField(source='id')
    name = serializers.CharField()


class ChatRecordPageItemSerializer(serializers.Serializer):
    pageId = serializers.IntegerField(source='id')
    title = serializers.CharField()
    menu = ChatRecordMenuSerializer()


class ChatRecordPageSerializer(serializers.Serializer):
    """POST /chat/sessions/{id}/record-page/ 응답 (OVENOTE-200)"""

    sessionId = serializers.IntegerField()
    page = ChatRecordPageItemSerializer(allow_null=True, help_text='기록할 페이지. 메뉴를 정하지 못했으면 null')
    created = serializers.BooleanField(help_text='이번에 새로 만든 페이지인지')
    candidates = ChatRecordMenuSerializer(many=True, help_text='page가 null일 때 대화에 나온 메뉴(많이 나온 순). 없으면 []')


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
