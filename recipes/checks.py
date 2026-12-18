"""기본 레시피 자동 검수 (OVENOTE-142). AI 없이 규칙으로만 본다.

검수 항목 (하나라도 걸리면 '확인 필요')
- 양이 적힌 재료가 3개 미만
- 오븐 온도가 없음 (우리 레시피는 모두 오븐에 굽는 메뉴)
- 과정이 없음
- 오븐 온도가 이상함 (100℃ 미만 또는 260℃ 초과)
- 같은 메뉴 안에 제목도 재료도 똑같은 레시피가 또 있음(진짜 중복) → 하나만 남기고 나머지를 표시
  (남기는 순서: 팀 시드 → NCS 학습모듈 → YouTube → TheMealDB, 같으면 먼저 등록된 것)
  제목만 같고 재료가 다른 레시피(예: 채널이 다른 '휘낭시에' 영상 3개)는 다른 레시피라서 실패로 보지 않고,
  보고서에 '제목이 같음'으로만 알려 준다(same_title_groups).

verified(검수 완료)의 뜻
    verified = 팀이 데이터 파일에 "verified": true 로 적었다(사람이 확인) 또는 자동 검수를 모두 통과했다
- 자동 검수는 verified 를 true 로 올리기만 하고 내리지는 않는다. 그래서 팀이 손으로 확인한 레시피는
  자동 검수에 걸려도 true 로 남는다(파일에서 true 를 지우면 다음 load_recipes 때 다시 자동 검수만 따른다).
- load_recipes 는 파일의 verified 값을 먼저 넣고, 끝에 이 검수를 돌린다.
"""
from collections import defaultdict

from .models import Recipe

FEW_INGREDIENTS = 'few_ingredients'
NO_OVEN_TEMP = 'no_oven_temp'
NO_STEPS = 'no_steps'
ODD_TEMP = 'odd_temp'
DUPLICATE = 'duplicate_title'

REASONS = {
    FEW_INGREDIENTS: '양이 적힌 재료가 3개 미만',
    NO_OVEN_TEMP: '오븐 온도 없음',
    NO_STEPS: '과정 없음',
    ODD_TEMP: '오븐 온도가 이상함(100℃ 미만·260℃ 초과)',
    DUPLICATE: '같은 메뉴에 제목·재료가 똑같은 레시피(중복)',
}

MIN_INGREDIENTS = 3
MIN_TEMP, MAX_TEMP = 100, 260
# 같은 제목이 겹칠 때 남기는 순서 (믿을 만한 출처부터)
SOURCE_PRIORITY = [Recipe.SourceType.SEED, Recipe.SourceType.NCS, Recipe.SourceType.YOUTUBE,
                   Recipe.SourceType.THEMEALDB]


def recipe_problems(recipe) -> list[str]:
    """레시피 하나만 보고 알 수 있는 문제들 (제목 겹침은 check_recipes 에서 본다)."""
    problems = []
    with_amount = [i for i in recipe.ingredients or [] if isinstance(i, dict) and i.get('amount')]
    if len(with_amount) < MIN_INGREDIENTS:
        problems.append(FEW_INGREDIENTS)
    if not recipe.oven_temp:
        problems.append(NO_OVEN_TEMP)
    elif not MIN_TEMP <= recipe.oven_temp <= MAX_TEMP:
        problems.append(ODD_TEMP)
    if not [s for s in recipe.steps or [] if str(s).strip()]:
        problems.append(NO_STEPS)
    return problems


def _title_key(title: str) -> str:
    return ''.join(title.split())  # '버터 쿠키' 와 '버터쿠키' 를 같게 본다


def _ingredients_key(recipe) -> str:
    return repr(sorted((str(i.get('name')), str(i.get('amount')), str(i.get('unit')))
                       for i in recipe.ingredients or [] if isinstance(i, dict)))


def same_title_groups(recipes) -> list[list]:
    """같은 메뉴·같은 제목인데 재료가 다른 레시피 묶음 (실패 아님, 보고용)"""
    groups = defaultdict(list)
    for r in recipes:
        groups[(r.menu_id, _title_key(r.title))].append(r)
    return [g for g in groups.values() if len({_ingredients_key(r) for r in g}) > 1]


def check_recipes(recipes) -> dict[int, list[str]]:
    """{레시피 id: [문제 코드…]} — 문제가 없는 레시피도 빈 목록으로 들어 있다."""
    recipes = list(recipes)
    problems = {r.id: recipe_problems(r) for r in recipes}
    groups = defaultdict(list)
    for r in recipes:
        groups[(r.menu_id, _title_key(r.title), _ingredients_key(r))].append(r)
    for same in groups.values():
        same.sort(key=lambda r: (SOURCE_PRIORITY.index(r.source_type), r.id))
        for r in same[1:]:
            problems[r.id].append(DUPLICATE)
    return problems


def mark_verified(recipes, problems) -> int:
    """자동 검수를 모두 통과한 레시피를 verified=True 로. 바뀐 개수를 돌려준다 (내리지는 않는다)."""
    passed = [r.id for r in recipes if not problems[r.id] and not r.verified]
    return Recipe.objects.filter(id__in=passed).update(verified=True)
