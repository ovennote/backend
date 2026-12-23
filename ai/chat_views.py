"""베이킹 챗봇 API (OVENOTE-108, API 명세 14장).

메시지 전송은 SSE(text/event-stream)로 답한다: delta 여러 번 → meta 1번 → done.
요청이 잘못됐으면(404·400·429 등) 스트림을 열기 전에 보통 JSON 에러로 답한다.
질문과 답은 답이 끝까지 온 뒤에 함께 저장한다 → 실패하거나 중간에 끊기면 아무것도 남지 않는다.
"""
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.http import StreamingHttpResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.serializers import ErrorSerializer
from bakings.models import BakingPage, Version
from bakings.views import NOT_PAGE_OWNER, NOT_VERSION_OWNER, PAGE_NOT_FOUND, VERSION_NOT_FOUND
from config.pagination import ListPagination

from .chat import ChatFailed, ChatTrace, make_title, reset_at, sse, stream_answer, used_today
from .chat_draft import DraftFailed, suggest_draft
from .chat_page import find_or_create_page, guess_menu
from .chat_summary import SummaryFailed, summarize_session
from .models import ChatMessage, ChatSession
from .serializers import (
    ChatDraftRequestSerializer,
    ChatDraftSerializer,
    ChatLimitSerializer,
    ChatMessageCreateSerializer,
    ChatMessageSerializer,
    ChatRecordPageRequestSerializer,
    ChatRecordPageSerializer,
    ChatSavedSerializer,
    ChatSessionCreateSerializer,
    ChatSessionItemSerializer,
    ChatSessionListQuerySerializer,
    ChatSessionSerializer,
)
from .views import AnalysisThrottle

CHAT_SESSION_NOT_FOUND = {'code': 'CHAT_SESSION_NOT_FOUND', 'message': '대화를 찾을 수 없어요.'}
CHAT_IN_PROGRESS = {'code': 'CHAT_IN_PROGRESS', 'message': '앞 질문에 답하고 있어요. 답이 끝나면 다시 보내 주세요.'}
CHAT_LLM_ERROR = {'code': 'LLM_ERROR', 'message': '몽실이가 답하지 못했어요. 잠시 뒤 다시 보내 주세요.'}
CHAT_EMPTY = {'code': 'CHAT_EMPTY', 'message': '저장할 대화가 없어요. 몽실이와 먼저 이야기해 주세요.'}
CHAT_SAVE_IN_PROGRESS = {'code': 'CHAT_SAVE_IN_PROGRESS', 'message': '대화를 정리하고 있어요. 잠시만 기다려 주세요.'}
SUMMARY_LLM_ERROR = {'code': 'LLM_ERROR', 'message': '대화를 요약하지 못했어요. 잠시 뒤 다시 저장해 주세요.'}
DRAFT_EMPTY = {'code': 'CHAT_EMPTY', 'message': '기록으로 옮길 대화가 없어요. 몽실이와 먼저 이야기해 주세요.'}
DRAFT_IN_PROGRESS = {'code': 'CHAT_DRAFT_IN_PROGRESS', 'message': '대화에서 바꿀 값을 고르고 있어요. 잠시만 기다려 주세요.'}
DRAFT_LLM_ERROR = {'code': 'LLM_ERROR', 'message': '몽실이가 바꿀 값을 고르지 못했어요. 직접 적어 주세요.'}

# 같은 대화·같은 기준 버전이면 제안을 다시 만들지 않는다 (기록 화면을 새로고침해도 크레딧이 들지 않게)
DRAFT_CACHE_SECONDS = 60 * 60 * 24

# 같은 대화에 동시에 두 번 보내지 않게 잠근다. 답 하나(최대 500토큰) 스트리밍 시간보다 넉넉하게
LOCK_SECONDS = 120


class EventStreamRenderer(BaseRenderer):
    """브라우저가 `Accept: text/event-stream`으로 보내도 406이 나지 않게 한다.

    답 스트림은 StreamingHttpResponse가 직접 쓰므로, 이 렌더러는 스트림을 열기 전의 에러(400·404·409·429)만 그린다.
    본문은 JSON 그대로라 화면은 res.json()으로 읽는다.
    """

    media_type = 'text/event-stream'
    format = 'sse'
    charset = 'utf-8'

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return JSONRenderer().render(data)


def _limit_error():
    limit = settings.CHAT_DAILY_LIMIT
    return {
        'code': 'CHAT_LIMIT_EXCEEDED',
        'message': f'오늘은 몽실이와 {limit}번 이야기했어요. 내일 다시 만나요.',
        'limit': limit,
        'resetAt': reset_at(),
    }


def _own_session(request, session_id):
    """내 대화만. 남의 대화는 있는지도 알려 주지 않는다(404)."""
    return (
        ChatSession.objects.select_related('user__oven', 'version__page__menu')
        .filter(pk=session_id, user=request.user).first()
    )


class ChatSessionListCreateView(ListAPIView):
    """GET·POST /api/v1/chat/sessions/ — 내 대화 목록(최근 대화 순) · 새 대화 시작"""

    serializer_class = ChatSessionItemSerializer
    pagination_class = ListPagination

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return ChatSession.objects.none()
        sessions = ChatSession.objects.filter(user=self.request.user)
        query = ChatSessionListQuerySerializer(data=self.request.query_params)
        query.is_valid(raise_exception=True)
        if query.validated_data.get('saved'):  # 저장한 대화만, 저장한 순 (OVENOTE-161)
            return sessions.filter(saved_at__isnull=False).order_by('-saved_at', '-id')
        return sessions.order_by('-last_message_at', '-id')

    @extend_schema(parameters=[ChatSessionListQuerySerializer], tags=['chat'])
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(
        request=ChatSessionCreateSerializer,
        responses={201: ChatSessionSerializer, 400: ErrorSerializer, 403: ErrorSerializer, 404: ErrorSerializer},
        tags=['chat'],
    )
    def post(self, request):
        serializer = ChatSessionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        version = None
        version_id = serializer.validated_data.get('versionId')
        if version_id:
            version = Version.objects.visible_to(request.user).select_related('page').filter(pk=version_id).first()
            if version is None:
                return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
            if version.page.user_id != request.user.id:  # 챗봇은 남의 글을 보지 않는다
                return Response(NOT_VERSION_OWNER, status=status.HTTP_403_FORBIDDEN)
        session = ChatSession.objects.create(user=request.user, version=version)
        return Response(ChatSessionSerializer(session).data, status=status.HTTP_201_CREATED)


class ChatSessionDetailView(APIView):
    """GET·DELETE /api/v1/chat/sessions/{sessionId}/ — 대화 1개(목록 한 줄과 같은 모양) · 대화 삭제(메시지도 함께)"""

    @extend_schema(responses={200: ChatSessionItemSerializer, 404: ErrorSerializer}, tags=['chat'])
    def get(self, request, session_id):
        """대화로 기록하기(OVENOTE-165): 기록 화면이 저장한 요약·주제를 다시 읽을 때"""
        session = _own_session(request, session_id)
        if session is None:
            return Response(CHAT_SESSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(ChatSessionItemSerializer(session).data)

    @extend_schema(responses={204: None, 404: ErrorSerializer}, tags=['chat'])
    def delete(self, request, session_id):
        session = _own_session(request, session_id)
        if session is None:
            return Response(CHAT_SESSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        session.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ChatSessionSaveView(APIView):
    """POST·DELETE /api/v1/chat/sessions/{sessionId}/save/ — 대화 저장(AI 요약) · 저장 취소 (OVENOTE-161)

    챗봇 화면을 나가면 대화는 초기화된다. 저장한 대화만 요약과 함께 대시보드에 남는다.
    저장한 뒤 새 메시지가 없으면 AI를 다시 부르지 않고 저장된 요약을 그대로 준다.
    """

    def get_throttles(self):
        if self.request.method == 'POST':
            return [AnalysisThrottle()]
        return []

    @extend_schema(
        request=None,
        responses={200: ChatSavedSerializer, 400: ErrorSerializer, 404: ErrorSerializer,
                   409: ErrorSerializer, 502: ErrorSerializer},
        tags=['chat'],
    )
    def post(self, request, session_id):
        session = _own_session(request, session_id)
        if session is None:
            return Response(CHAT_SESSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        messages = list(session.messages.order_by('created_at', 'id'))
        if not messages:
            return Response(CHAT_EMPTY, status=status.HTTP_400_BAD_REQUEST)
        session.message_count = len(messages)
        if session.saved_at and session.summary and session.saved_at >= messages[-1].created_at:
            return Response(ChatSavedSerializer(session).data)  # 저장 뒤 새 메시지 없음 → AI 안 부름

        lock = f'chat-save:{session.pk}'
        if not cache.add(lock, 1, LOCK_SECONDS):
            return Response(CHAT_SAVE_IN_PROGRESS, status=status.HTTP_409_CONFLICT)
        try:
            result = summarize_session(session, messages)
        except SummaryFailed:
            return Response(SUMMARY_LLM_ERROR, status=status.HTTP_502_BAD_GATEWAY)
        finally:
            cache.delete(lock)

        session.summary = result['summary']
        session.title = result['title'] or session.title
        session.saved_at = timezone.now()
        session.save(update_fields=['summary', 'title', 'saved_at'])
        return Response(ChatSavedSerializer(session).data)

    @extend_schema(responses={204: None, 404: ErrorSerializer}, tags=['chat'])
    def delete(self, request, session_id):
        """대시보드에서 빼기. 대화 자체는 지우지 않는다(지우려면 DELETE /chat/sessions/{id}/)."""
        session = _own_session(request, session_id)
        if session is None:
            return Response(CHAT_SESSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        session.summary = ''
        session.saved_at = None
        session.save(update_fields=['summary', 'saved_at'])
        return Response(status=status.HTTP_204_NO_CONTENT)


class ChatMessageListCreateView(ListAPIView):
    """GET·POST /api/v1/chat/sessions/{sessionId}/messages/ — 대화 기록(오래된 순) · 메시지 전송(SSE)"""

    serializer_class = ChatMessageSerializer
    pagination_class = ListPagination
    renderer_classes = [JSONRenderer, EventStreamRenderer]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return ChatMessage.objects.none()
        return self.session.messages.order_by('created_at', 'id')

    @extend_schema(responses={200: ChatMessageSerializer(many=True), 404: ErrorSerializer}, tags=['chat'])
    def get(self, request, *args, **kwargs):
        self.session = _own_session(request, kwargs['session_id'])
        if self.session is None:
            return Response(CHAT_SESSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return super().get(request, *args, **kwargs)

    @extend_schema(
        request=ChatMessageCreateSerializer,
        responses={
            (200, 'text/event-stream'): OpenApiResponse(
                OpenApiTypes.STR,
                description='SSE: event delta {text} × n → meta {messageId, sources, usedTools} → done {}. '
                            '실패하면 error {code, message}',
            ),
            400: ErrorSerializer, 404: ErrorSerializer, 409: ErrorSerializer, 429: ChatLimitSerializer,
        },
        tags=['chat'],
    )
    def post(self, request, session_id):
        session = _own_session(request, session_id)
        if session is None:
            return Response(CHAT_SESSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = ChatMessageCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if used_today(request.user) >= settings.CHAT_DAILY_LIMIT:
            return Response(_limit_error(), status=status.HTTP_429_TOO_MANY_REQUESTS)
        lock = f'ai-chat:{session.pk}'
        if not cache.add(lock, 1, LOCK_SECONDS):
            return Response(CHAT_IN_PROGRESS, status=status.HTTP_409_CONFLICT)

        content = serializer.validated_data['content']
        response = StreamingHttpResponse(
            _reply_events(session, content, lock, asked_at=timezone.now()),
            content_type='text/event-stream; charset=utf-8',
        )
        response['Cache-Control'] = 'no-cache'
        response['X-Accel-Buffering'] = 'no'  # nginx 같은 프록시가 모아 두지 않고 바로 흘려보내게
        return response


def _reply_events(session, content, lock, asked_at):
    """SSE 이벤트를 차례로 만든다. 끝나면(끊겨도) 잠금을 푼다."""
    try:
        pieces = []
        trace = ChatTrace()
        try:
            for text in stream_answer(session, content, trace):
                pieces.append(text)
                yield sse('delta', {'text': text})
        except ChatFailed:
            yield sse('error', CHAT_LLM_ERROR)
            return
        answer = ''.join(pieces).strip()
        if not answer:
            yield sse('error', CHAT_LLM_ERROR)
            return

        sources, used_tools = trace.sources, trace.used_tools
        with transaction.atomic():
            ChatMessage.objects.create(session=session, role=ChatMessage.Role.USER, content=content,
                                       created_at=asked_at)
            reply = ChatMessage.objects.create(session=session, role=ChatMessage.Role.ASSISTANT, content=answer,
                                               sources=sources, used_tools=used_tools)
            session.last_message_at = reply.created_at
            fields = ['last_message_at']
            if not session.title:
                session.title = make_title(content)
                fields.append('title')
            session.save(update_fields=fields)
        yield sse('meta', {'messageId': reply.pk, 'sources': sources, 'usedTools': used_tools})
        yield sse('done', {})
    finally:
        cache.delete(lock)


class ChatRecordDraftView(APIView):
    """POST /api/v1/chat/sessions/{sessionId}/record-draft/ — 대화 → 다음 기록에 바꿔 볼 값 제안 (OVENOTE-164)

    기준 버전 = pageId 페이지의 최근 버전(내 페이지만). pageId를 빼면 대화가 보던 버전.
    제안은 저장하지 않는다. 화면이 보여 주고, 사용자가 눌러야 입력칸에 들어간다.
    """

    throttle_classes = [AnalysisThrottle]

    @extend_schema(
        request=ChatDraftRequestSerializer,
        responses={200: ChatDraftSerializer, 400: ErrorSerializer, 403: ErrorSerializer, 404: ErrorSerializer,
                   409: ErrorSerializer, 502: ErrorSerializer},
        tags=['chat'],
    )
    def post(self, request, session_id):
        session = _own_session(request, session_id)
        if session is None:
            return Response(CHAT_SESSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = ChatDraftRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        page_id = serializer.validated_data.get('pageId')
        if page_id:
            page = BakingPage.objects.filter(pk=page_id).first()
            if page is None:
                return Response(PAGE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
            if page.user_id != request.user.id:
                return Response(NOT_PAGE_OWNER, status=status.HTTP_403_FORBIDDEN)
            base = page.versions.order_by('-version_no').first()
        else:
            base = session.version if session.version and session.version.page.user_id == request.user.id else None

        messages = list(session.messages.order_by('created_at', 'id'))
        if not messages:
            return Response(DRAFT_EMPTY, status=status.HTTP_400_BAD_REQUEST)

        stamp = f'{base.pk}-{base.updated_at.timestamp()}' if base else 'none'
        key = f'chat-draft-v2:{session.pk}:{messages[-1].pk}:{stamp}'  # v2: 과정(steps)이 더해진 모양 (OVENOTE-202)
        draft = cache.get(key)
        if draft is None:
            lock = f'chat-draft-lock:{session.pk}'
            if not cache.add(lock, 1, LOCK_SECONDS):
                return Response(DRAFT_IN_PROGRESS, status=status.HTTP_409_CONFLICT)
            try:
                draft = suggest_draft(session, messages, base)
            except DraftFailed:
                return Response(DRAFT_LLM_ERROR, status=status.HTTP_502_BAD_GATEWAY)
            finally:
                cache.delete(lock)
            cache.set(key, draft, DRAFT_CACHE_SECONDS)

        return Response(ChatDraftSerializer({
            'sessionId': session.pk,
            'baseVersionId': base.pk if base else None,
            'baseVersionNo': base.version_no if base else None,
            'suggestions': draft['suggestions'],
            'steps': draft['steps'],
        }).data)


class ChatRecordPageView(APIView):
    """POST /api/v1/chat/sessions/{sessionId}/record-page/ — 대화로 기록할 베이킹 페이지 찾기·만들기 (OVENOTE-200)

    menuId를 주면 그 메뉴로, 빼면 대화가 보던 내 버전의 페이지 → 대화에 나온 메뉴(하나일 때만) 순서로 정한다.
    정한 메뉴의 진행 중 페이지가 있으면 거기에 이어 쓰고(200), 없으면 새로 만든다(201).
    메뉴를 정하지 못하면 page=null과 후보 메뉴를 돌려준다(200). 화면은 메뉴만 고르게 한 뒤 다시 부른다.
    """

    @extend_schema(
        request=ChatRecordPageRequestSerializer,
        responses={200: ChatRecordPageSerializer, 201: ChatRecordPageSerializer, 400: ErrorSerializer,
                   404: ErrorSerializer},
        tags=['chat'],
    )
    def post(self, request, session_id):
        session = _own_session(request, session_id)
        if session is None:
            return Response(CHAT_SESSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = ChatRecordPageRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        menu = serializer.validated_data.get('menu')
        page, created, candidates = None, False, []
        if menu is None and session.version and session.version.page.user_id == request.user.id:
            page = session.version.page
        elif menu is None:
            menu, candidates = guess_menu(list(session.messages.order_by('created_at', 'id')))
        if menu is not None:
            with transaction.atomic():
                page, created = find_or_create_page(request.user, menu)

        return Response(ChatRecordPageSerializer({
            'sessionId': session.pk,
            'page': page,
            'created': created,
            'candidates': candidates,
        }).data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)
