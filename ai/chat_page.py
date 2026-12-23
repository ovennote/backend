"""몽실이 대화 → 기록할 베이킹 페이지 정하기 (OVENOTE-200).

베이킹 페이지가 없을 때 '이 대화로 기록하기'를 누르면 페이지부터 만들어야 해서 기록이 바로 시작되지 않았다.
대화에서 메뉴를 하나로 정할 수 있으면 그 메뉴의 진행 중 페이지에 이어 쓰고, 없으면 새 페이지를 만든다.
- 메뉴 이름·별칭을 띄어쓰기 없이 찾는다. 긴 이름 안의 짧은 이름은 따로 세지 않는다(바스크치즈케이크 ⊃ 치즈케이크)
- 내 질문에서 먼저 찾고, 없으면 몽실이 답에서 찾는다. 둘 이상 나오면 정하지 않고 후보로 돌려준다
- GMS는 부르지 않는다(글자 비교만)
"""
import re

from bakings.models import BakingPage, Menu

# 한 글자 이름(슈)은 슈가·브리오슈처럼 다른 말 안에 너무 자주 섞여서 별칭(슈크림)으로만 찾는다
MIN_TERM_LENGTH = 2
# 메뉴 이름이 들어 있지만 메뉴가 아닌 말 (파이핑 ⊃ 파이)
NOT_MENU_WORDS = ('파이핑',)


def page_title(menu):
    """페이지 만들기 화면의 기본 제목과 같게 (frontend utils/bakingPage.js defaultPageTitle)"""
    return f'나의 {menu.name} 연구'


def _normalize(text):
    text = re.sub(r'\s+', '', text or '')
    for word in NOT_MENU_WORDS:
        text = text.replace(word, ' ' * len(word))
    return text


def _terms(menus):
    """[(찾을 말, 메뉴)] 긴 말부터. 기타 메뉴는 대화로 고를 수 없다"""
    terms = []
    for menu in menus:
        if menu.category == Menu.Category.OTHER:
            continue
        for name in {menu.name, *(menu.aliases or [])}:
            term = _normalize(name)
            if len(term) >= MIN_TERM_LENGTH:
                terms.append((term, menu))
    terms.sort(key=lambda t: len(t[0]), reverse=True)
    return terms


def find_menus(texts, menus):
    """글들에 나온 메뉴 → {메뉴 id: 나온 횟수}. 이미 더 긴 말로 잡힌 자리는 다시 세지 않는다"""
    terms = _terms(menus)
    counts = {}
    for text in texts:
        text = _normalize(text)
        taken = [False] * len(text)
        for term, menu in terms:
            for found in re.finditer(re.escape(term), text):
                start, end = found.span()
                if any(taken[start:end]):
                    continue
                taken[start:end] = [True] * (end - start)
                counts[menu.id] = counts.get(menu.id, 0) + 1
    return counts


def guess_menu(messages, menus=None):
    """대화 → (정한 메뉴 또는 None, 후보 메뉴 목록). 내 질문 → 몽실이 답 순서로 본다"""
    menus = list(menus if menus is not None else Menu.objects.all())
    by_id = {m.id: m for m in menus}
    candidates = []
    for role in ('user', 'assistant'):
        counts = find_menus([m.content for m in messages if m.role == role], menus)
        if len(counts) == 1:
            return by_id[next(iter(counts))], []
        if counts:
            # 많이 나온 것부터, 같으면 메뉴 순서대로
            order = {m.id: i for i, m in enumerate(menus)}
            candidates = sorted(counts, key=lambda i: (-counts[i], order[i]))
            return None, [by_id[i] for i in candidates]
    return None, candidates


def find_or_create_page(user, menu):
    """그 메뉴의 진행 중 페이지 중 최근에 고친 것에 이어 쓴다. 없으면 새로 만든다 → (페이지, 새로 만들었는지)"""
    page = (
        BakingPage.objects.filter(user=user, menu=menu, status=BakingPage.Status.IN_PROGRESS)
        .select_related('menu').order_by('-updated_at', '-id').first()
    )
    if page:
        return page, False
    return BakingPage.objects.create(user=user, menu=menu, title=page_title(menu)), True
