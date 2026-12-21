"""버전 AI 분석을 한 문단으로 (OVENOTE-170)

화면은 '예상 원인 · 판단 근거 · 다음 시도 제안' 세 칸 대신
"~해서 ~게 나온 것 같아요. 다음번에는 ~해 보는 걸 추천드려요!" 한 문단을 보여 준다.

AI에게 문단을 따로 쓰게 하지 않고, 검문소(analysis.py)를 통과해 저장된 원인·개선 방법으로 만든다.
그래야 검문소에서 빠진 제안이 문단에 섞이지 않고, 이미 저장된 분석에도 그대로 쓸 수 있다.
개선 방법은 '…건조하기'처럼 명사형도, '건조 시간 30분 → 60분'처럼 화살표 꼴도 있어서
앞말에 따라 바뀌는 조사(로/으로)를 쓰지 않는 문장 틀만 쓴다.
"""

GUESS_LEAD = '기록만으로는 확실하지 않지만, '
NO_CHANGE = '다음번에는 다른 조건은 그대로 두고 한 번 더 구워 보면서 같은 결과가 나오는지 확인해 보는 걸 추천드려요!'
ONE_CHANGE = '다음번에는 ‘{0}’, 이렇게 바꿔서 해 보는 걸 추천드려요!'
TWO_CHANGES = '다음번에는 ‘{0}’부터 바꿔서 해 보고, 그래도 아쉬우면 ‘{1}’도 해 보는 걸 추천드려요!'
SENTENCE_ENDS = ('.', '!', '?', '…')


def _sentence(text):
    text = ' '.join(str(text or '').split())
    if text and not text.endswith(SENTENCE_ENDS):
        text += '.'
    return text


def _change(text):
    return ' '.join(str(text or '').split()).rstrip('.。 ')


def analysis_summary(cause, improvements, is_guess=False):
    """원인 문장 + 다음 시도 추천 한 문장. 원인이 비면 빈 문자열."""
    cause = _sentence(cause)
    if not cause:
        return ''
    if is_guess:
        cause = GUESS_LEAD + cause
    changes = [c for c in (_change(i) for i in improvements or []) if c]
    if not changes:
        tail = NO_CHANGE
    elif len(changes) == 1:
        tail = ONE_CHANGE.format(changes[0])
    else:
        tail = TWO_CHANGES.format(changes[0], changes[1])
    return f'{cause} {tail}'
