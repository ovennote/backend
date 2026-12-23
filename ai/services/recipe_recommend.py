"""내 실패와 실력, 베이킹 취향에 맞춘 레시피 추천 (OVENOTE-114). AI(GMS)는 부르지 않고 코드 점수로만 고른다.

순서
1) 최근 기록 보기: 내 베이킹 페이지 중 최근 RECENT_PAGES개. 그중 아직 극복 못 한 페이지(별 5개 버전이 없는 페이지)의
   메뉴와 실패 증상을 모은다.
2) 연습할 기술 정하기: 실패 증상과 이어진 기술(recipes.tagging.symptom_techniques)은 무겁게,
   도전 중인 메뉴에 원래 필요한 기술(MENU_TECHNIQUES)은 가볍게 센다.
3) 내 실력 정하기: 극복한 페이지 수 0개 → 쉬움, 1~2개 → 보통, 3개 이상 → 어려움.
   페이지가 SURVEY_PAGES개 미만이면 취향 설문(BakingProfile)의 경험도 보고, 둘 중 높은 쪽을 쓴다.
4) 레시피마다 점수 = 기술 겹침 + 난이도 맞음 + 같은 메뉴 보너스 (+ 관심 분야 보너스). 이미 시작해 본 레시피는 뺀다.
5) 한 메뉴에서 최대 MAX_PER_MENU개만 골라 k개를 채운다.
기록이 하나도 없는 새 사용자는 서로 다른 메뉴의 쉬운 레시피를 (팀 시드 먼저) 추천한다.
설문에 답했다면 난이도는 경험에 맞추고, 관심 분야 레시피를 먼저 고른 뒤 남는 자리를 다른 레시피로 채운다.
설문에 답하지 않은 회원은 설문이 생기기 전과 결과(순서·점수·이유)가 똑같다.

API(/feed/recommended/ 등)에 연결하는 일은 도연님 몫이다. 뷰에서는 이렇게 부르면 된다:
    from ai.services.recipe_recommend import recommend_recipes
    items = recommend_recipes(request.user)          # [{'recipeId', 'score', 'reason'}, ...]
"""
from collections import defaultdict

from bakings.models import BakingPage, Version
from bakings.outcome import is_success, success_q
from recipes.models import Recipe
from recipes.tagging import (
    EASY, HARD, LEVELS, MENU_TECHNIQUES, NORMAL, TECHNIQUES, symptom_techniques, tag_recipe,
)

DEFAULT_K = 4
RECENT_PAGES = 5      # 최근 기록은 페이지 5개까지만 본다 (오래된 실패까지 끌고 오지 않게)
MAX_PER_MENU = 2      # 한 메뉴 레시피만 잔뜩 나오지 않게

# 연습할 기술의 무게: 실제로 겪은 실패와 이어진 기술이 메뉴 기본 기술보다 두 배 중요하다
SYMPTOM_TECHNIQUE_WEIGHT = 2.0
MENU_TECHNIQUE_WEIGHT = 1.0

# 점수 = 기술 겹침(0~1) × 0.6 + 난이도 맞음(0~1) × 0.3 + 같은 메뉴(0 또는 1) × 0.1
TECHNIQUE_SCORE = 0.6   # 가장 중요: 내가 막힌 기술을 연습할 수 있는 레시피인가
DIFFICULTY_SCORE = 0.3  # 다음: 내 실력에 맞는 난이도인가
SAME_MENU_SCORE = 0.1   # 조금: 지금 도전 중인 메뉴인가
WEIGHTS = (TECHNIQUE_SCORE, DIFFICULTY_SCORE, SAME_MENU_SCORE, 0.0)
# 관심 분야를 고른 회원만 쓰는 점수: 기술 0.55 + 난이도 0.25 + 같은 메뉴 0.1 + 관심 분야 0.1
# (모두에게 쓰면 설문에 답하지 않은 회원의 추천 순서까지 바뀐다)
INTEREST_WEIGHTS = (0.55, 0.25, 0.1, 0.1)

# 취향 설문의 경험 → 실력 난이도. 기록이 쌓이면(페이지 SURVEY_PAGES개부터) 설문 대신 기록만 본다
SURVEY_LEVEL = {'first': EASY, 'some': EASY, 'regular': NORMAL, 'confident': HARD}
SURVEY_PAGES = 3

# 난이도 맞음: 내 실력과 같으면 1점, 한 단계 위(도전)는 0.6점, 한 단계 아래는 0.3점, 두 단계 차이는 0점
DIFFICULTY_FIT = {0: 1.0, 1: 0.6, -1: 0.3}

LEVEL_LABEL = dict(Recipe.Difficulty.choices)  # easy → 쉬움 …
NEW_USER_LABEL = {EASY: '쉬운', NORMAL: '보통 난이도', HARD: '어려운'}  # '새로 도전해 볼 ○○ 레시피'


def skill_level(overcome_pages: int) -> str:
    """극복한 페이지 수 → 내 실력 난이도."""
    if overcome_pages >= 3:
        return HARD
    if overcome_pages >= 1:
        return NORMAL
    return EASY


def blend_level(record_level: str, experience: str, page_count: int) -> str:
    """기록으로 본 실력과 설문으로 답한 경험을 합친다. 기록이 적을 때만 둘 중 높은 쪽, 아니면 기록 실력 그대로."""
    survey_level = SURVEY_LEVEL.get(experience)
    if survey_level is None or page_count >= SURVEY_PAGES:
        return record_level
    return max(record_level, survey_level, key=LEVELS.index)


def _baking_profile(user) -> tuple[str, set]:
    """취향 설문의 (경험, 관심 중분류 이름들). 설문을 안 봤거나 건너뛰었으면 ('', 빈 집합)."""
    profile = getattr(user, 'baking', None)
    if profile is None:
        return '', set()
    return profile.experience, set(profile.interests or [])


def difficulty_fit(recipe_level: str, my_level: str) -> float:
    gap = LEVELS.index(recipe_level) - LEVELS.index(my_level)  # +1 = 레시피가 한 단계 어려움
    return DIFFICULTY_FIT.get(gap, 0.0)


def _eul_reul(word: str) -> str:
    """'피에 없음' → '피에 없음을', '속 빔' → '속 빔을', '꺼짐' → '꺼짐을', '수축' → '수축을' (받침 있으면 을, 없으면 를)"""
    last = word[-1:] if word else ''
    has_final = '가' <= last <= '힣' and (ord(last) - ord('가')) % 28 != 0
    return f'{word}{"을" if has_final else "를"}'


def _is_overcome(page) -> bool:
    return any(is_success(v) for v in page.versions.all())


def _my_history(user):
    """(극복한 페이지 수, 최근 페이지 수(최대 RECENT_PAGES), 도전 중인 메뉴 id들, 메뉴 이름표, 기술 무게표, 기술 → 이유가 된 증상 이름, 시작해 본 레시피 id들)"""
    overcome_count = BakingPage.objects.filter(success_q('versions__'), user=user).distinct().count()
    started = set(BakingPage.objects.filter(user=user, base_recipe__isnull=False)
                  .values_list('base_recipe_id', flat=True))

    recent = (BakingPage.objects.filter(user=user).select_related('menu')
              .prefetch_related('versions__symptoms').order_by('-updated_at', '-id')[:RECENT_PAGES])
    active_menus, menu_names = [], {}
    weights = defaultdict(float)
    because = {}  # 기술 → 그 기술이 필요하게 된 실패 증상 이름 (이유 문장용)
    for page in recent:
        if _is_overcome(page):
            continue
        if page.menu_id not in active_menus:
            active_menus.append(page.menu_id)
        menu_names[page.menu_id] = page.menu.name
        for key in MENU_TECHNIQUES.get(page.menu.name, []):
            weights[key] = max(weights[key], MENU_TECHNIQUE_WEIGHT)
        for version in page.versions.all():
            for tag in version.symptoms.all():
                for key in symptom_techniques(tag):
                    weights[key] = max(weights[key], SYMPTOM_TECHNIQUE_WEIGHT)
                    because.setdefault(key, tag.name)
    return overcome_count, len(recent), active_menus, menu_names, dict(weights), because, started


def _reason(recipe_techniques, level, my_level, weights, because, same_menu_name, is_new, answered, interest):
    if is_new and not answered:
        return '새로 도전해 볼 쉬운 레시피'
    liked = [f'관심 있다고 고른 {interest}'] if interest else []
    if is_new:
        return ' · '.join([*liked, f'새로 도전해 볼 {NEW_USER_LABEL[level]} 레시피'])
    parts = []
    practice = [key for key in recipe_techniques if key in weights]
    # 실패 증상과 이어진 기술을 먼저 말한다
    practice.sort(key=lambda key: (key not in because, list(TECHNIQUES).index(key)))
    if practice:
        key = practice[0]
        name = TECHNIQUES[key][0]
        if key in because:
            parts.append(f'{_eul_reul(because[key])} 줄이는 {name} 연습')
        elif same_menu_name:
            parts.append(f'{same_menu_name}에 필요한 {name} 연습')
        else:
            parts.append(f'{name} 연습')
    parts += liked
    gap = LEVELS.index(level) - LEVELS.index(my_level)
    label = LEVEL_LABEL[level]
    if gap == 0:
        parts.append(f'지금 실력에 맞는 {label} 난이도')
    elif gap == 1:
        parts.append(f'한 단계 위 {label} 난이도에 도전')
    elif gap == -1:
        parts.append(f'가볍게 만들 수 있는 {label} 난이도')
    return ' · '.join(parts)


def recommend_recipes(user, k: int = DEFAULT_K) -> list[dict]:
    """내 실패와 실력, 취향에 맞는 레시피 k개. [{'recipeId', 'score', 'reason'}] (점수 높은 순)."""
    overcome_count, page_count, active_menus, menu_names, weights, because, started = _my_history(user)
    # 기록이 하나도 없는 새 사용자 (도전 중인 메뉴도, 극복한 페이지도 없을 때만 한 번 더 확인)
    is_new = not active_menus and not overcome_count and not BakingPage.objects.filter(user=user).exists()
    experience, interests = _baking_profile(user)
    answered = bool(experience or interests)
    my_level = blend_level(skill_level(overcome_count), experience, page_count)
    w_technique, w_difficulty, w_menu, w_interest = INTEREST_WEIGHTS if interests else WEIGHTS
    total_weight = sum(weights.values())

    scored = []
    for recipe in Recipe.objects.select_related('menu').exclude(id__in=started):
        level, techniques = recipe.difficulty, recipe.techniques
        if not level:  # tag_recipes를 아직 안 돌린 DB에서도 동작하게 그 자리에서 계산
            level, techniques = tag_recipe(recipe)
        technique = sum(weights.get(key, 0.0) for key in techniques) / total_weight if total_weight else 0.0
        same_menu = recipe.menu_id is not None and recipe.menu_id in active_menus
        group = recipe.menu.group if recipe.menu else ''
        interest = group if group and group in interests else ''
        score = (w_technique * technique + w_difficulty * difficulty_fit(level, my_level)
                 + w_menu * same_menu + w_interest * bool(interest))
        reason = _reason(techniques, level, my_level, weights, because,
                         menu_names.get(recipe.menu_id) if same_menu else None, is_new, answered, interest)
        # 점수가 같으면: 검수된 레시피 → 팀 시드 → 먼저 등록된 레시피 순 (매번 같은 결과)
        tie = (not recipe.verified, recipe.source_type != Recipe.SourceType.SEED, recipe.id)
        # 새 사용자는 관심 분야 레시피가 먼저. 그 밖에는 점수에 더한 만큼만 앞선다
        later = is_new and not interest
        scored.append((later, -round(score, 6), tie, recipe, score, reason))
    scored.sort(key=lambda row: row[:3])

    per_menu_cap = 1 if is_new else MAX_PER_MENU  # 새 사용자는 메뉴마다 하나씩 골고루
    picked, per_menu, titles = [], defaultdict(int), set()
    for *_, recipe, score, reason in scored:
        # YouTube에는 제목이 똑같은 레시피(예: '우유 마카롱' 영상 2개)가 있어, 같은 제목은 한 번만 보여 준다
        if per_menu[recipe.menu_id] >= per_menu_cap or recipe.title in titles:
            continue
        per_menu[recipe.menu_id] += 1
        titles.add(recipe.title)
        picked.append({'recipeId': recipe.id, 'score': round(score, 3), 'reason': reason})
        if len(picked) == k:
            break
    return picked
