"""레시피에 '난이도'와 '핵심 기술'을 붙이는 규칙 (OVENOTE-113, 맞춤 레시피 추천 OVENOTE-114의 재료)

AI(GMS)는 쓰지 않는다. 사람이 읽고 고칠 수 있는 표와 규칙만 쓴다.

- 핵심 기술(techniques): 머랭, 발효, 반죽 치대기 … 레시피를 만들 때 실력이 필요한 기술
  = 메뉴에 원래 필요한 기술(MENU_TECHNIQUES) + 과정·재료 글에서 낱말로 찾은 기술(TECHNIQUES)
- 난이도(difficulty): 메뉴의 기본 난이도(MENU_DIFFICULTY)에서 출발해, 과정이 아주 길거나 기술이 많으면 한 칸 올리고
  과정이 아주 짧고 기술이 없으면 한 칸 내린다.
- 증상 → 기술(symptom_techniques): 실패 증상 태그의 원인·개선법 글에서 같은 낱말로 기술을 찾는다.
  114에서 "피에 없음이 자주 나는 사람 → 마카로나주를 연습할 레시피"처럼 쓴다.

이 파일은 recipes 앱에 둔다. 레시피 적재(load_recipes)와 tag_recipes 명령이 바로 쓰고, 데이터만 보는 규칙이라
AI 앱(ai/)에 둘 이유가 없어서다. 114의 추천 코드(ai/)가 여기서 가져다 쓴다.
"""

EASY, NORMAL, HARD = 'easy', 'normal', 'hard'
LEVELS = [EASY, NORMAL, HARD]  # 한 칸 올리기·내리기를 쉽게 하려고 순서대로

# 기술 이름표: 키 → (한국어 이름, 이 낱말이 글에 있으면 그 기술을 쓰는 레시피)
TECHNIQUES = {
    'meringue': ('머랭', ['머랭', '흰자를 휘핑', '흰자 휘핑', '흰자를 거품', '흰자 거품', '휘핑한 흰자']),
    'macaronage': ('마카로나주', ['마카로나주']),
    'egg_foam': ('달걀 거품 반죽', ['전란을 휘핑', '달걀을 휘핑', '계란을 휘핑', '공립', '별립', '리본 상태']),
    'creaming': ('버터 크림화', ['크림화', '크리밍', '버터와 설탕을 휘핑', '버터를 부드럽게 풀']),
    # '글루텐'은 "글루텐이 생기지 않게 섞는다"처럼 반대 뜻으로도 나와서 넣지 않는다. 빵 메뉴는 MENU_TECHNIQUES로 들어간다
    'kneading': ('반죽 치대기', ['치대', '얇은 막', '윈도우페인', '손반죽']),
    'fermentation': ('발효', ['발효', '이스트']),
    'resting': ('반죽 휴지', ['휴지', '냉장', '숙성']),
    # '접기'·'폴딩'만으로는 빵 반죽을 접는 것(깜빠뉴·포카치아)과 헷갈려서, 버터를 넣어 접는 말만 본다
    'lamination': ('버터 접기', ['버터를 감싸', '버터 시트', '3절 접기', '버터를 넣고 접']),
    'choux': ('슈 반죽', ['호화', '슈 반죽', '반죽을 볶']),
    'caramel': ('캐러멜', ['캐러멜', '카라멜']),
}

# 메뉴의 기본 난이도. 여기에 없는 메뉴(메뉴가 없는 TheMealDB 레시피 포함)는 '보통'에서 출발한다
MENU_DIFFICULTY = {
    # 어려움: 기술 하나만 틀려도 모양이 무너지는 메뉴
    '마카롱': HARD, '크루아상': HARD, '슈': HARD, '까눌레': HARD, '시폰케이크': HARD,
    # 쉬움: 섞어서 구우면 되는 메뉴
    '초코칩쿠키': EASY, '머핀': EASY, '브라우니': EASY, '파운드케이크': EASY,
    # 나머지(식빵, 마들렌, 스콘, 휘낭시에, 제누와즈, 타르트 …)는 보통
}

# 메뉴마다 원래 필요한 기술. 레시피 글에 낱말이 없어도 이 메뉴면 이 기술을 쓴다
MENU_TECHNIQUES = {
    '마카롱': ['meringue', 'macaronage'],
    '휘낭시에': ['resting'],
    '마들렌': ['resting'],
    '초코칩쿠키': ['creaming', 'resting'],
    '스콘': ['resting'],
    '시폰케이크': ['meringue'],
    '제누와즈': ['egg_foam'],
    '파운드케이크': ['creaming'],
    '타르트': ['resting'],
    '까눌레': ['resting'],
    '머핀': ['creaming'],
    '롤케이크': ['egg_foam', 'meringue'],
    '슈': ['choux'],
    '식빵': ['kneading', 'fermentation'],
    '소금빵': ['kneading', 'fermentation'],
    '베이글': ['kneading', 'fermentation'],
    '크루아상': ['lamination', 'fermentation'],
    '모닝빵': ['kneading', 'fermentation'],
    '깜빠뉴': ['fermentation'],
    '포카치아': ['fermentation'],
}

LONG_STEPS = 20   # 과정이 이만큼 이상이면 한 칸 어렵게 (TheMealDB는 한 문장씩 나눠 적어 과정 수가 많은 편이라 넉넉히)
SHORT_STEPS = 5   # 과정이 이만큼 이하이고 기술이 없으면 한 칸 쉽게
MANY_TECHNIQUES = 4  # 빵은 치대기·발효·중간 휴지로 기본 3개라, 4개부터를 '기술이 많다'로 본다


def find_techniques(text: str) -> list[str]:
    """글에서 낱말로 찾은 기술 키 목록 (TECHNIQUES 순서대로)."""
    return [key for key, (_, words) in TECHNIQUES.items() if any(word in text for word in words)]


def _recipe_text(recipe) -> str:
    names = [i.get('name', '') if isinstance(i, dict) else str(i) for i in recipe.ingredients or []]
    return ' '.join([recipe.title or '', *map(str, recipe.steps or []), *names])


def tag_recipe(recipe) -> tuple[str, list[str]]:
    """(난이도, 핵심 기술 키 목록). 저장은 하지 않는다."""
    menu_name = recipe.menu.name if recipe.menu_id else None

    # 1) 기술 = 메뉴 기본 기술 + 글에서 찾은 기술 (겹치면 하나만, TECHNIQUES 순서로)
    found = set(MENU_TECHNIQUES.get(menu_name, [])) | set(find_techniques(_recipe_text(recipe)))
    techniques = [key for key in TECHNIQUES if key in found]

    # 2) 난이도 = 메뉴 기본 난이도에서 출발해 한 칸까지 올리거나 내린다
    level = LEVELS.index(MENU_DIFFICULTY.get(menu_name, NORMAL))
    steps = len(recipe.steps or [])
    if steps >= LONG_STEPS or len(techniques) >= MANY_TECHNIQUES:
        level += 1
    elif steps <= SHORT_STEPS and not techniques:
        level -= 1
    level = max(0, min(level, len(LEVELS) - 1))  # 쉬움보다 쉽거나 어려움보다 어려울 수는 없다
    return LEVELS[level], techniques


def symptom_techniques(tag) -> list[str]:
    """실패 증상 태그 → 그 실패와 관련된 기술 키 목록. 원인·개선법·설명 글에서 낱말로 찾는다.
    예: 마카롱 '피에 없음'(원인: 마카로나주 과다 …) → ['macaronage']"""
    text = ' '.join([tag.description or '', *map(str, tag.causes or []), *map(str, tag.fixes or [])])
    return find_techniques(text)


def tag_recipes(recipes) -> int:
    """레시피들에 난이도·기술을 붙여 저장한다. 바뀐 개수를 돌려준다."""
    changed = 0
    for recipe in recipes:
        difficulty, techniques = tag_recipe(recipe)
        if (recipe.difficulty, recipe.techniques) != (difficulty, techniques):
            recipe.difficulty, recipe.techniques = difficulty, techniques
            recipe.save(update_fields=['difficulty', 'techniques'])
            changed += 1
    return changed
