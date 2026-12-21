from django.test import SimpleTestCase

from .paragraph import analysis_summary


class AnalysisSummaryTests(SimpleTestCase):
    """AI 분석 한 문단 (OVENOTE-170)"""

    CAUSE = '습도 78%에서 건조 30분은 짧아 표면 막이 생기지 않았어요'

    def test_one_change(self):
        self.assertEqual(
            analysis_summary(self.CAUSE, ['제습기를 켜고 50~60분 건조하기.']),
            '습도 78%에서 건조 30분은 짧아 표면 막이 생기지 않았어요. '
            '다음번에는 ‘제습기를 켜고 50~60분 건조하기’, 이렇게 바꿔서 해 보는 걸 추천드려요!',
        )

    def test_two_changes_one_at_a_time(self):
        text = analysis_summary(self.CAUSE + '.', ['건조 시간 30분 → 60분', '굽기 온도 150℃ → 140℃'])
        self.assertTrue(text.startswith(self.CAUSE + '. 다음번에는 ‘건조 시간 30분 → 60분’부터 바꿔서 해 보고,'))
        self.assertTrue(text.endswith('그래도 아쉬우면 ‘굽기 온도 150℃ → 140℃’도 해 보는 걸 추천드려요!'))

    def test_no_change_and_guess(self):
        text = analysis_summary('오븐 온도가 낮았던 것 같아요!', [], is_guess=True)
        self.assertTrue(text.startswith('기록만으로는 확실하지 않지만, 오븐 온도가 낮았던 것 같아요! 다음번에는'))
        self.assertIn('한 번 더 구워 보면서', text)

    def test_blank_cause_and_whitespace(self):
        self.assertEqual(analysis_summary('  ', ['x']), '')
        self.assertEqual(
            analysis_summary('원인\n두 줄', ['  ', None, ' 건조  60분 ']),
            '원인 두 줄. 다음번에는 ‘건조 60분’, 이렇게 바꿔서 해 보는 걸 추천드려요!',
        )
