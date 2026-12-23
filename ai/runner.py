"""분석 API(OVENOTE-90)와 AI 분석 서비스(OVENOTE-88, ai/services/analysis.py) 사이의 연결부.

- 버전 내용 해시: 같은 글을 두 번 분석하지 않게(409) / 글이 바뀌었는지(analysisStale) 판단
- LLM 호출: 실패하면 1회 재시도, 그래도 실패하면 AnalysisFailed
- 서비스 답을 API 모양으로 정리: 되묻기는 questions 목록(최대 3개), 결과는 개선 최대 2개
- LLM_MOCK: GMS를 부르지 않고 고정 응답을 돌려준다(화면 개발·E2E용, 크레딧 0)
"""
import hashlib
import json
import logging

from django.conf import settings

logger = logging.getLogger(__name__)

# 되묻기 답변을 추가 정보에 붙일 때 쓰는 머리말. 목(mock) 응답도 이 글자로 답변 여부를 판단한다
ANSWER_PREFIX = 'AI 질문 답변:'
MAX_QUESTIONS = 3
MAX_IMPROVEMENTS = 2
MAX_PHOTO_SYMPTOMS = 2


class AnalysisFailed(Exception):
    """LLM 호출(재시도 포함)이 실패했거나 답 모양이 잘못됐을 때. 저장하지 않고 502로 응답한다."""


def content_hash(version) -> str:
    """분석 입력값 해시. 공개 여부·별점은 분석 입력이 아니라서 넣지 않는다."""
    payload = {
        'ingredients': version.ingredients,
        'steps': version.steps,
        'ovenTemp': version.oven_temp,
        'bakeMinutes': version.bake_minutes,
        'restMinutes': version.rest_minutes,
        'restType': version.rest_type,
        'temperature': version.temperature,
        'humidity': version.humidity,
        'goal': version.goal or version.page.goal,
        'symptomIds': sorted(t.id for t in version.symptoms.all()),
        'symptomText': version.symptom_text.strip(),
        'additionalInfo': version.additional_info.strip(),
        'imageIds': sorted(p.id for p in version.photos.all()),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def has_answers(version) -> bool:
    return ANSWER_PREFIX in version.additional_info


def append_answers(version, answers: list[str]) -> None:
    """되묻기 답변을 글의 추가 정보 끝에 붙인다(글 수정 취급 → 해시가 바뀐다)."""
    line = f"{ANSWER_PREFIX} {' / '.join(answers)}"
    version.additional_info = f'{version.additional_info.rstrip()}\n{line}'.strip()
    version.save(update_fields=['additional_info', 'updated_at'])


def _mock_photo_symptoms(version) -> list[str]:
    """목 응답용 '사진에서 본 증상': 이 메뉴 증상 중 태그로 안 고른 첫 번째 것 1개 ('기타' 제외).
    실제 서비스(read_photo_symptoms)처럼 메뉴 증상 이름만, 태그로 고른 건 뺀다."""
    from bakings.models import OTHER_SYMPTOM

    chosen = {t.pk for t in version.symptoms.all()}
    tag = version.page.menu.symptoms.exclude(name=OTHER_SYMPTOM).exclude(pk__in=chosen).order_by('pk').first()
    return [tag.name] if tag else []


def _mock_analysis(version) -> dict:
    """LLM_MOCK 응답. 'question'이면 답변 전에는 되묻고, 답변 뒤에는 결과를 낸다.
    사진은 실제 분석처럼 앞 2장을 '본 사진'으로 남기고, 사진이 있으면 '사진에서 본 증상'도 1개 붙인다 (파일은 열지 않는다)."""
    from ai.services.photos import photos_for_ai

    usage = {'model': 'mock', 'input_tokens': 0, 'output_tokens': 0}
    photo_ids = [photo.pk for photo in photos_for_ai(version)]
    photo_symptoms = _mock_photo_symptoms(version) if photo_ids else []
    if settings.LLM_MOCK == 'question' and not has_answers(version):
        return {'type': 'question', 'question': '[테스트 응답] 반죽을 어느 정도까지 섞었나요?',
                'sources': [], 'model': 'mock', 'prompt_version': 'mock', 'usage': usage, 'photo_ids': photo_ids}
    tags = ', '.join(t.name for t in version.symptoms.all()) or '증상'
    return {
        'type': 'result',
        'cause': f'[테스트 응답] {tags}의 원인 예시예요. 실제 분석이 아니에요.',
        'improvements': [f'굽기 온도 {version.oven_temp}℃ → {max(version.oven_temp - 10, 0)}℃'],
        'sources': [], 'model': 'mock', 'prompt_version': 'mock', 'usage': usage, 'photo_ids': photo_ids,
        'photo_symptoms': photo_symptoms,
    }


def call_analysis_service(version) -> dict:
    """OVENOTE-88 analyze_version을 부른다. 1회 재시도 후에도 실패하면 AnalysisFailed."""
    try:
        from ai.services.analysis import AnalysisFormatError, analyze_version
        from ai.services.llm import LLMError
    except ImportError as e:  # OVENOTE-88(분석 서비스)이 아직 합쳐지지 않았을 때
        raise AnalysisFailed('AI 분석 서비스가 준비되지 않았어요.') from e

    last_error = None
    for _ in range(2):
        try:
            return analyze_version(version)
        except (LLMError, AnalysisFormatError) as e:
            last_error = e
            logger.warning('AI 분석 실패(version=%s): %s', version.pk, e)
        except Exception as e:  # 예상 못 한 오류는 재시도하지 않는다
            logger.exception('AI 분석 중 예상 못 한 오류(version=%s)', version.pk)
            raise AnalysisFailed(str(e)) from e
    raise AnalysisFailed(str(last_error)) from last_error


def _clean_texts(values, limit):
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return []
    return [v.strip() for v in values if isinstance(v, str) and v.strip()][:limit]


def normalize(raw: dict) -> dict:
    """서비스 답을 API 모양으로. 되묻기는 question(1개)·questions(목록) 둘 다 받는다."""
    usage = raw.get('usage') or {}
    meta = {
        'model': raw.get('model') or usage.get('model', ''),
        'prompt_version': raw.get('prompt_version', ''),
        'input_tokens': usage.get('input_tokens') or 0,
        'output_tokens': usage.get('output_tokens') or 0,
        # AI가 실제로 본 사진 id (OVENOTE-92). 되묻기 뒤 '추정' 결과로 바뀌어도 같이 남는다
        'photo_ids': [pk for pk in raw.get('photo_ids') or [] if isinstance(pk, int)],
        # 사진에서만 보인 증상 (OVENOTE-195). 서비스가 메뉴 증상 이름으로 맞춰 최대 2개를 준다
        'photo_symptoms': _clean_texts(raw.get('photo_symptoms'), MAX_PHOTO_SYMPTOMS),
    }
    if raw.get('type') == 'question':
        questions = _clean_texts(raw.get('questions') or raw.get('question'), MAX_QUESTIONS)
        if not questions:
            raise AnalysisFailed('되묻기 질문이 비어 있어요.')
        return {'type': 'question', 'questions': questions, **meta}

    cause = raw.get('cause')
    if raw.get('type') != 'result' or not isinstance(cause, str) or not cause.strip():
        raise AnalysisFailed('분석 결과 모양이 맞지 않아요.')
    return {
        'type': 'result',
        'cause': cause.strip(),
        'improvements': _clean_texts(raw.get('improvements'), MAX_IMPROVEMENTS),
        'is_guess': bool(raw.get('isGuess') or raw.get('is_guess')),
        'sources': raw.get('sources') or [],
        **meta,
    }


def run_analysis(version) -> dict:
    raw = _mock_analysis(version) if settings.LLM_MOCK else call_analysis_service(version)
    return normalize(raw)


def guess_from_question(outcome: dict) -> dict:
    """되묻기 답변 뒤에도 AI가 또 물으면, 되묻기를 반복하지 않고 '추정' 결과로 바꿔 저장한다(명세: 연속 1회)."""
    return {
        **outcome,
        'type': 'result',
        'cause': '기록만으로는 원인을 하나로 좁히기 어려워요.',
        'improvements': [f'다음 기록에 이 내용을 적어 주세요: {outcome["questions"][0]}'],
        'is_guess': True,
        'sources': [],
    }
