from django.conf import settings
from django.db import models
from django.utils import timezone

from bakings.models import Version


class AIAnalysis(models.Model):
    """버전 하나의 AI 실패 분석 결과 (API 명세 8-1, OVENOTE-90)

    결과(type=result)만 저장한다. 되묻기(type=question)는 저장하지 않는다.
    버전당 1개를 고정 표시하고, 글이 바뀌어 content_hash가 달라졌을 때만 다시 분석해 덮어쓴다.
    """

    version = models.OneToOneField(Version, on_delete=models.CASCADE, related_name='analysis', verbose_name='버전')
    cause = models.TextField('원인')
    improvements = models.JSONField('개선 방법', default=list, blank=True)
    # 근거가 부족한 상태에서 낸 추정이면 True → 화면에 '추정' 표시
    is_guess = models.BooleanField('추정', default=False)
    # RAG로 찾은 참고자료 본문 목록
    sources = models.JSONField('참고자료', default=list, blank=True)
    # 같은 실패를 극복한 글 [{versionId, similarity}] 스냅샷 (OVENOTE-119, ai/recommendations.py)
    recommendations = models.JSONField('극복 글 추천', default=list, blank=True)
    # AI가 실제로 본 사진 id (앞 2장, 열지 못한 사진은 빠짐). 화면에 '사진 N장도 함께 봤어요' (OVENOTE-92)
    photo_ids = models.JSONField('분석에 쓴 사진', default=list, blank=True)
    # 사진에서 본 증상 중 사용자가 태그로 고르지 않은 것 (메뉴 증상 이름, 최대 2개). 화면에 사진 소견으로 (OVENOTE-195·97)
    photo_symptoms = models.JSONField('사진에서 본 증상', default=list, blank=True)
    # 분석 입력값(레시피·굽기·환경·목표·증상·추가 정보·사진) 해시. 지금 글과 다르면 analysisStale
    content_hash = models.CharField('입력 해시', max_length=64)
    model = models.CharField('모델', max_length=50, blank=True)
    prompt_version = models.CharField('프롬프트 버전', max_length=30, blank=True)
    input_tokens = models.PositiveIntegerField('입력 토큰', default=0)
    output_tokens = models.PositiveIntegerField('출력 토큰', default=0)
    # 재분석으로 덮어쓰면 새 시각으로 바꾼다
    created_at = models.DateTimeField('분석일', default=timezone.now)

    class Meta:
        verbose_name = 'AI 분석'
        verbose_name_plural = 'AI 분석'

    def __str__(self):
        return f'{self.version} 분석'


class AIComparison(models.Model):
    """페이지(시리즈)의 모든 버전 AI 비교 분석 (API 명세 8-2, ERD 12, OVENOTE-158)

    페이지당 최신 1개만 두고, 버전이 추가·삭제돼 version_ids가 지금 버전과 달라지면 다시 비교해 덮어쓴다.
    비공개 버전도 들어가므로 남에게 보일지(is_public)는 작성자가 고른다.
    """

    page = models.OneToOneField('bakings.BakingPage', on_delete=models.CASCADE, related_name='comparison',
                                verbose_name='페이지')
    # 비교에 넣은 버전 id (버전 번호 순)
    version_ids = models.JSONField('비교한 버전', default=list)
    covered_version_count = models.PositiveSmallIntegerField('비교한 버전 수')
    effective_changes = models.JSONField('효과 있던 변화', default=list, blank=True)
    ineffective_changes = models.JSONField('효과 없던 변화', default=list, blank=True)
    next_suggestion = models.JSONField('다음 시도', default=list, blank=True)
    is_public = models.BooleanField('공개', default=True)
    model = models.CharField('모델', max_length=50, blank=True)
    prompt_version = models.CharField('프롬프트 버전', max_length=30, blank=True)
    # 다시 비교해 덮어쓰면 새 시각으로 바꾼다(AIAnalysis와 같음). 공개 여부만 바꾸면 updated_at만 바뀐다
    created_at = models.DateTimeField('분석일', default=timezone.now)
    updated_at = models.DateTimeField('수정일', auto_now=True)

    class Meta:
        verbose_name = 'AI 비교 분석'
        verbose_name_plural = 'AI 비교 분석'

    def __str__(self):
        return f'{self.page} 비교 분석'

    def is_outdated(self, current_ids) -> bool:
        """지금 버전 id 집합과 비교한 버전이 다르면 다시 비교할 수 있다 (ERD 12 권장: 개수 대신 집합)."""
        return set(self.version_ids) != set(current_ids)


class LlmUsage(models.Model):
    """AI 가계부 (OVENOTE-39). AI를 1번 부를 때마다 1줄씩 적는다.

    용돈 기입장에 "누가, 무엇을 사려고, 얼마를 썼는지" 적는 것과 같다.
    AIAnalysis는 다시 분석하면 덮어써서 예전 사용량이 사라지지만, 여기는 계속 쌓인다.
    """

    class Feature(models.TextChoices):
        """무슨 일로 AI를 불렀는지"""

        ANALYSIS = 'analysis', '실패 분석'
        QUESTION = 'question', '되묻기'
        COMPARISON = 'comparison', '버전 비교'
        CHAT = 'chat', '챗봇'
        SUMMARY = 'summary', '대화 요약'
        DRAFT = 'draft', '기록 초안 제안'
        EMBED = 'embed', '검색 임베딩'

    # 누가 썼나. 회원이 탈퇴해도 쓴 돈은 그대로니까, 줄은 남기고 이름 칸만 비운다
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                             related_name='llm_usages', verbose_name='회원')
    feature = models.CharField('기능', max_length=12, choices=Feature.choices)
    # 어떤 AI를 불렀나. AI마다 가격이 다르다
    model = models.CharField('모델', max_length=50)
    # 토큰 = AI가 글을 세는 단위(글자 조각). 입력은 우리가 보낸 글, 출력은 AI가 쓴 글
    input_tokens = models.PositiveIntegerField('입력 토큰', default=0)
    output_tokens = models.PositiveIntegerField('출력 토큰', default=0)
    # 쓴 돈(GMS 크레딧). 돈 계산은 조금도 틀리면 안 돼서 소수점이 정확한 Decimal을 쓴다
    credits = models.DecimalField('크레딧', max_digits=8, decimal_places=3, default=0)
    # 언제 썼나. 저장할 때 자동으로 적힌다
    created_at = models.DateTimeField('사용일', auto_now_add=True)

    class Meta:
        verbose_name = 'AI 사용량'
        verbose_name_plural = 'AI 사용량'
        ordering = ['-created_at']  # 최근에 쓴 것부터
        # 책 뒤의 '찾아보기'처럼 "이 회원이 오늘 얼마나 썼지?"를 빨리 찾게 해 준다
        indexes = [models.Index(fields=['user', 'created_at'])]

    def __str__(self):
        return f'{self.get_feature_display()} · {self.model} · {self.credits}크레딧'


class ChatSession(models.Model):
    """베이킹 챗봇 대화 1개 (ERD 수정안 13. ChatSession, OVENOTE-108).

    version이 있으면 '굽는 중' 모드: 그 내 버전 정보를 대화에 자동으로 넣고 짧게 답한다.
    버전이 지워져도 대화는 남기고 연결만 끊는다.
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='chat_sessions',
                             verbose_name='회원')
    version = models.ForeignKey(Version, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='chat_sessions', verbose_name='보고 있던 버전')
    # 대화 목록에 보일 이름. 첫 질문 앞부분으로 채운다
    title = models.CharField('제목', max_length=100, blank=True)
    created_at = models.DateTimeField('시작일', default=timezone.now)
    last_message_at = models.DateTimeField('마지막 메시지', default=timezone.now)
    # 저장한 대화 (OVENOTE-161). 챗봇 화면을 나가면 대화는 초기화되고, '저장'한 것만 요약과 함께 대시보드에 남는다.
    # 저장하지 않은 대화도 지우지는 않는다(하루 대화 제한을 저장된 답 수로 세기 때문)
    summary = models.TextField('저장 요약', blank=True)
    saved_at = models.DateTimeField('저장일', null=True, blank=True)

    class Meta:
        verbose_name = '챗봇 대화'
        verbose_name_plural = '챗봇 대화'
        ordering = ['-last_message_at', '-id']
        indexes = [models.Index(fields=['user', '-last_message_at'])]

    def __str__(self):
        return f'{self.user} · {self.title or "새 대화"}'


class ChatMessage(models.Model):
    """대화 속 말 1개 (ERD 수정안 13. ChatMessage). 질문과 답은 답이 끝까지 온 뒤에 함께 저장한다."""

    class Role(models.TextChoices):
        USER = 'user', '사용자'
        ASSISTANT = 'assistant', '몽실이'

    session = models.ForeignKey(ChatSession, on_delete=models.CASCADE, related_name='messages',
                                verbose_name='대화')
    role = models.CharField('역할', max_length=10, choices=Role.choices)
    content = models.TextField('내용')
    # SSE meta 이벤트로 보낸 참고자료 [{id, title}]와 쓴 도구 이름
    sources = models.JSONField('참고자료', default=list, blank=True)
    used_tools = models.JSONField('쓴 도구', default=list, blank=True)
    created_at = models.DateTimeField('작성일', default=timezone.now)

    class Meta:
        verbose_name = '챗봇 메시지'
        verbose_name_plural = '챗봇 메시지'
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'{self.get_role_display()}: {self.content[:20]}'
