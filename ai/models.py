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
