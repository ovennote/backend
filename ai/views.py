from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from accounts.serializers import ErrorSerializer
from bakings.models import Version
from bakings.views import NOT_VERSION_OWNER, VERSION_NOT_FOUND

from .models import AIAnalysis
from .recommendations import safe_find_recommendations
from .runner import AnalysisFailed, append_answers, content_hash, guess_from_question, run_analysis
from .serializers import (
    AnalysisAnswersSerializer,
    AnalysisConflictSerializer,
    AnalysisQuestionSerializer,
    AnalysisResultSerializer,
)

SYMPTOM_REQUIRED = {
    'code': 'SYMPTOM_REQUIRED',
    'message': '분석하려면 실패 증상 태그와 증상 설명을 먼저 적어 주세요.',
}
# '만족스러워요' 기록은 고칠 점을 찾는 분석이 필요 없다 (OVENOTE-179)
OUTCOME_SUCCESS = {
    'code': 'OUTCOME_SUCCESS',
    'message': "결과가 '만족스러워요'인 기록은 AI 분석을 하지 않아요.",
}
ANALYSIS_ALREADY_EXISTS = {
    'code': 'ANALYSIS_ALREADY_EXISTS',
    'message': '이 기록은 이미 분석했어요. 글을 고치면 다시 분석할 수 있어요.',
}
ANALYSIS_IN_PROGRESS = {'code': 'ANALYSIS_IN_PROGRESS', 'message': '분석하고 있어요. 잠시만 기다려 주세요.'}
ANALYSIS_NOT_FOUND = {'code': 'ANALYSIS_NOT_FOUND', 'message': '아직 분석 결과가 없어요.'}
LLM_ERROR = {'code': 'LLM_ERROR', 'message': 'AI 분석에 실패했어요. 잠시 뒤 다시 시도해 주세요.'}

# 같은 버전을 동시에 두 번 분석하지 않게(더블클릭 등) 잠깐 잠근다. LLM 1회 호출 시간보다 넉넉하게
LOCK_SECONDS = 120


class AnalysisThrottle(UserRateThrottle):
    scope = 'ai_analysis'


def _version_queryset():
    return Version.objects.select_related('page__menu', 'page__user', 'analysis').prefetch_related(
        'symptoms', 'photos',
    )


def _visible_version(request, version_id):
    return _version_queryset().visible_to(request.user).filter(pk=version_id).first()


def _own_version(request, version_id):
    version = _visible_version(request, version_id)
    if version is None:
        return None, Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
    if version.page.user_id != request.user.id:
        return None, Response(NOT_VERSION_OWNER, status=status.HTTP_403_FORBIDDEN)
    if version.outcome == Version.Outcome.SUCCESS:
        return None, Response(OUTCOME_SUCCESS, status=status.HTTP_400_BAD_REQUEST)
    # 실패는 증상 태그 + 메모, 아쉬움은 메모만 있으면 분석한다
    needs_tags = version.outcome == Version.Outcome.FAIL
    if (needs_tags and not version.symptoms.all()) or not version.symptom_text.strip():
        return None, Response(SYMPTOM_REQUIRED, status=status.HTTP_400_BAD_REQUEST)
    return version, None


def _existing(version):
    try:
        return version.analysis
    except AIAnalysis.DoesNotExist:
        return None


def _save(version, outcome, current_hash):
    analysis, _ = AIAnalysis.objects.update_or_create(
        version=version,
        defaults={
            'cause': outcome['cause'],
            'improvements': outcome['improvements'],
            'is_guess': outcome['is_guess'],
            'sources': outcome['sources'],
            'recommendations': safe_find_recommendations(version),
            'photo_ids': outcome.get('photo_ids', []),
            'photo_symptoms': outcome.get('photo_symptoms', []),
            'content_hash': current_hash,
            'model': outcome['model'],
            'prompt_version': outcome['prompt_version'],
            'input_tokens': outcome['input_tokens'],
            'output_tokens': outcome['output_tokens'],
            'created_at': timezone.now(),
        },
    )
    return analysis


def _result(analysis, request):
    return AnalysisResultSerializer(analysis, context={'request': request}).data


def _analyze(request, version, after_answers=False):
    """LLM 1회(실패 시 재시도 1회) → 결과면 저장해 201, 되묻기면 저장 없이 200."""
    lock = f'ai-analysis:{version.pk}'
    if not cache.add(lock, 1, LOCK_SECONDS):
        return Response(ANALYSIS_IN_PROGRESS, status=status.HTTP_409_CONFLICT)
    try:
        current_hash = content_hash(version)
        outcome = run_analysis(version)
    except AnalysisFailed:
        return Response(LLM_ERROR, status=status.HTTP_502_BAD_GATEWAY)
    finally:
        cache.delete(lock)

    if outcome['type'] == 'question':
        if not after_answers:
            return Response({'type': 'question', 'questions': outcome['questions']})
        # 되묻기는 연속 1회까지: 답변 뒤에 또 물으면 추정 결과로 낸다
        outcome = guess_from_question(outcome)

    with transaction.atomic():
        analysis = _save(version, outcome, current_hash)
    return Response(_result(analysis, request), status=status.HTTP_201_CREATED)


class VersionAnalysisView(APIView):
    """GET·POST /api/v1/versions/{versionId}/analysis/ — 버전 실패 분석 (API 명세 8-1)

    조회는 그 버전을 볼 수 있는 사람(비공개는 본인만), 요청은 본인만.
    """

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_throttles(self):
        if self.request.method == 'POST':
            return [AnalysisThrottle()]
        return []

    @extend_schema(responses={200: AnalysisResultSerializer, 404: ErrorSerializer}, tags=['ai'])
    def get(self, request, version_id):
        version = _visible_version(request, version_id)
        if version is None:
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        analysis = _existing(version)
        if analysis is None:
            return Response(ANALYSIS_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(_result(analysis, request))

    @extend_schema(
        request=None,
        responses={
            201: AnalysisResultSerializer, 200: AnalysisQuestionSerializer, 400: ErrorSerializer,
            403: ErrorSerializer, 404: ErrorSerializer, 409: AnalysisConflictSerializer, 502: ErrorSerializer,
        },
        tags=['ai'],
    )
    def post(self, request, version_id):
        version, error = _own_version(request, version_id)
        if error:
            return error
        analysis = _existing(version)
        if analysis is not None and analysis.content_hash == content_hash(version):
            return Response(
                {**ANALYSIS_ALREADY_EXISTS, 'analysis': _result(analysis, request)},
                status=status.HTTP_409_CONFLICT,
            )
        return _analyze(request, version)


class VersionAnalysisAnswersView(APIView):
    """POST /api/v1/versions/{versionId}/analysis/answers/ — 되묻기 답변 → 추가 정보에 붙이고 바로 재분석"""

    throttle_classes = [AnalysisThrottle]

    @extend_schema(
        request=AnalysisAnswersSerializer,
        responses={
            201: AnalysisResultSerializer, 400: ErrorSerializer, 403: ErrorSerializer,
            404: ErrorSerializer, 409: ErrorSerializer, 502: ErrorSerializer,
        },
        tags=['ai'],
    )
    def post(self, request, version_id):
        version, error = _own_version(request, version_id)
        if error:
            return error
        serializer = AnalysisAnswersSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        answers = [a for a in serializer.validated_data['answers'] if a]
        if not answers:
            return Response({'answers': ['답변을 적어 주세요.']}, status=status.HTTP_400_BAD_REQUEST)

        append_answers(version, answers)
        # 해시·주문서가 새 추가 정보를 쓰도록 다시 읽는다
        version = _version_queryset().get(pk=version.pk)
        return _analyze(request, version, after_answers=True)

