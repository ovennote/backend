"""챗봇 재료 양 계산 도구 테스트. 계산은 우리 코드가 하므로 GMS를 부르지 않는다."""
from django.test import SimpleTestCase

from .services.chat_tools import RUNNERS, TOOLS, run_tool
from .services.prompts import CHAT_TOOLS_RULE

NAME = 'calculate_ingredient_amounts'
SUGARS = [{'name': '황설탕', 'amount': 80}, {'name': '설탕', 'amount': 30}]


class CalculateIngredientAmountsTests(SimpleTestCase):
    def calc(self, ingredients=None, **args):
        return run_tool(NAME, {'ingredients': ingredients or SUGARS, **args}, user=None)

    def test_tool_is_registered(self):
        self.assertEqual({t['function']['name'] for t in TOOLS}, set(RUNNERS))
        self.assertIn(NAME, CHAT_TOOLS_RULE)

    def test_total_and_parts_always_agree(self):
        # 시험에서 몽실이가 틀린 계산: "10g 줄여 황설탕 70g, 설탕 20g"(실제로는 20g이 준다)
        got = self.calc(change=-10)
        self.assertEqual(got['total'], '110g → 100g (10g 줄어요)')
        self.assertEqual(got['ingredients'], ['황설탕 80g → 73g', '설탕 30g → 27g'])
        self.assertEqual(self.calc(new_total=94)['ingredients'], ['황설탕 80g → 68g', '설탕 30g → 26g'])
        self.assertEqual(self.calc(percent=-15)['total'], '110g → 94g (16g 줄어요)')
        self.assertEqual(self.calc(change=11)['total'], '110g → 121g (11g 늘어요)')

    def test_single_and_decimal(self):
        self.assertEqual(self.calc([{'name': '버터', 'amount': 100}], percent=-10)['ingredients'], ['버터 100g → 90g'])
        self.assertEqual(self.calc([{'name': '소금', 'amount': 2.5}], change=-0.5)['ingredients'], ['소금 2.5g → 2g'])
        self.assertEqual(self.calc([{'name': '우유', 'amount': 50}], change=10, unit='ml')['total'], '50ml → 60ml (10ml 늘어요)')

    def test_bad_arguments_return_error(self):
        for args in [{}, {'change': -10, 'percent': -5}, {'change': -200}, {'change': 'abc'}, {'change': float('nan')},
                     {'ingredients': [], 'change': 1}, {'ingredients': 'x', 'change': 1},
                     {'ingredients': [{'name': '설탕'}], 'change': 1}, {'ingredients': [SUGARS[0], SUGARS[0]], 'change': 1}]:
            with self.subTest(args=args):
                self.assertIn('error', run_tool(NAME, {'ingredients': SUGARS, **args}, user=None))
