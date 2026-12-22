"""AI 가계부 적기 (OVENOTE-39).

AI를 1번 부를 때마다 LlmUsage 표에 1줄을 적는다.
용돈 기입장에 "누가, 무엇을 사려고, 얼마를 썼는지" 적는 것과 같다.
"""
import logging
from decimal import Decimal

from django.db import transaction

from ai.models import LlmUsage

logger = logging.getLogger(__name__)

# 가격표: 모델 이름 → (입력 토큰 1개 값, 출력 토큰 1개 값). 단위는 GMS 크레딧
# GMS 사이트에서 2026-12-11에 확인한 값. 가격이 바뀌거나 새 모델을 쓰면 여기만 고친다
# 숫자를 "글자"로 적는 이유: 0.1 같은 소수를 컴퓨터가 조금 틀리게 기억하는 것을 막으려고
PRICES = {
    "gpt-4o-mini": (Decimal("0.0015"), Decimal("0.006")),
    "text-embedding-3-small": (Decimal("0.0002"), Decimal("0")),
    "claude-haiku-5-5": (Decimal("0.001"), Decimal("0.005")),
    "gpt-6-luna": (Decimal("0.001"), Decimal("0.005")),  # 실패 분석 기본 모델 (v9.6), docs/AI_에이전트_설계안.md 가격표
    "gemini-2.5-flash-lite": (Decimal("0.001"), Decimal("0.004")),
}


def calc_credits(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    """쓴 크레딧 = 입력 토큰 × 입력 값 + 출력 토큰 × 출력 값 (소수 셋째 자리까지)."""
    if model not in PRICES:
        # 값을 모르면 지어내지 않고 0으로 둔다. 토큰 수는 남으니 나중에 다시 계산할 수 있다
        logger.warning("가격표에 없는 모델이라 크레딧을 0으로 적습니다: %s", model)
        return Decimal("0")
    input_price, output_price = PRICES[model]
    return (input_tokens * input_price + output_tokens * output_price).quantize(Decimal("0.001"))


def record_usage(feature: str, model: str, input_tokens: int, output_tokens: int, account=None) -> None:
    """가계부에 1줄 적는다. account = AI를 쓴 회원(모르면 None).

    적다가 실패해도 오류를 내지 않는다. 가계부를 못 썼다고 사용자가 분석 결과를 못 받으면 안 되기 때문이다.
    """
    try:
        # atomic: 적다가 실패하면 이 1줄만 없던 일로 하고, 바깥에서 하던 DB 작업은 지킨다
        with transaction.atomic():
            LlmUsage.objects.create(
                user=account,
                feature=feature,
                model=model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                credits=calc_credits(model, input_tokens, output_tokens),
            )
    except Exception as e:
        logger.warning("AI 사용량을 적지 못했습니다(%s, %s): %s", feature, model, e)
