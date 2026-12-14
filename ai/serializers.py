from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import AIAnalysis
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

    # 저장된 스냅샷을 지금도 공개인 글만 최신 정보로 채운다 (OVENOTE-119)
    @extend_schema_field(AnalysisRecommendationSerializer(many=True))
    def get_recommendations(self, obj):
        return hydrate_recommendations(obj.recommendations)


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
