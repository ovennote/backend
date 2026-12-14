from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import AIAnalysis

SOURCE_TITLE_LENGTH = 40


class AnalysisSourceSerializer(serializers.Serializer):
    id = serializers.CharField()
    title = serializers.CharField()


class AnalysisRecommendationSerializer(serializers.Serializer):
    versionId = serializers.IntegerField()
    pageId = serializers.IntegerField()
    authorNickname = serializers.CharField()
    menuName = serializers.CharField()
    similarity = serializers.FloatField()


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
    promptVersion = serializers.CharField(source='prompt_version')
    createdAt = serializers.DateTimeField(source='created_at')

    class Meta:
        model = AIAnalysis
        fields = [
            'analysisId', 'versionId', 'type', 'cause', 'improvements', 'isGuess',
            'sources', 'recommendations', 'model', 'promptVersion', 'createdAt',
        ]

    def get_type(self, obj) -> str:
        return 'result'

    @extend_schema_field(AnalysisSourceSerializer(many=True))
    def get_sources(self, obj):
        return _source_items(obj.sources)

    # 같은 실패를 극복한 글 추천은 OVENOTE-119(극복 글 추천 API)에서 채운다
    @extend_schema_field(AnalysisRecommendationSerializer(many=True))
    def get_recommendations(self, obj):
        return []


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
