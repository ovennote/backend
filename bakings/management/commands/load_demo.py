"""python manage.py load_demo [--delete]

최종 발표 시연용 데이터를 넣는다 (GMS는 부르지 않는다, 크레딧 0).

- 더미 계정 4개 (비밀번호 모두 DEMO_PASSWORD)
- 시연 주인공(몽글베이커)의 마카롱 시리즈: ver1 실패(피에 없음·윗면 갈라짐) → ver2(속 빔) → ver3 극복(별 5개)
- 다른 계정의 공개 글, 하트·댓글·팔로우·북마크
- 대시보드 그래프용 별점과 지난달·이번 달 기록
- 저장된 AI 분석·비교 결과는 미리 써 둔 고정 문장 (model='gpt-4o-mini', prompt_version='demo')

먼저 load_menus·load_recipes가 돼 있어야 한다(Docker는 컨테이너가 뜰 때 자동).
여러 번 실행해도 안전하다: 시연 계정(@demo.ovenote 이메일)을 지우고 처음부터 다시 만든다.
--if-missing: 시연 계정이 이미 있으면 아무것도 안 한다 (docker-entrypoint.sh가 서버 시작 때 이걸로 부른다).
"""
from datetime import datetime, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test import override_settings
from django.utils import timezone

from accounts.models import Follow, OvenProfile, User
from ai.models import AIAnalysis, AIComparison, ChatMessage, ChatSession
from ai.runner import content_hash
from bakings.models import BakingPage, Menu, SymptomTag, Version, VersionSymptom
from community.models import Bookmark, Comment, Like
from recipes.models import Recipe

DEMO_DOMAIN = 'demo.ovenote'
DEMO_PASSWORD = 'ovenote1234!'
DEMO_MODEL = 'gpt-4o-mini'
DEMO_PROMPT = 'demo'

USERS = [
    # key, 닉네임, 소개, 기상청 격자(서울 종로)
    ('main', '몽글베이커', '마카롱 피에 하나에 울고 웃는 홈베이커', (60, 127)),
    ('butter', '버터한스푼', '뚱카롱·구움과자 3년차', (60, 127)),
    ('dawn', '새벽반죽', '출근 전에 빵 굽는 직장인', (98, 76)),
    ('canele', '까눌레요정', '까눌레 하얀 엉덩이 탈출 중', (89, 90)),
]

OVENS = {
    'main': ('컨벡션 전기오븐', 10, '표기보다 10℃ 높게 나와요. 뒤쪽이 더 뜨거워서 중간에 팬을 돌려요.'),
    'butter': ('컨벡션 전기오븐', 0, ''),
    'dawn': ('스팀 기능 전기오븐', -5, '아랫불이 약한 편'),
}

MACARON = [
    {'name': '아몬드가루', 'amount': 100, 'unit': 'g'},
    {'name': '슈가파우더', 'amount': 100, 'unit': 'g'},
    {'name': '흰자', 'amount': 80, 'unit': 'g'},
    {'name': '설탕', 'amount': 80, 'unit': 'g'},
]
MACARON_STEPS = [
    '아몬드가루와 슈가파우더를 함께 2번 체친다',
    '흰자에 설탕을 3번 나눠 넣으며 단단한 머랭을 만든다',
    '가루를 넣고 반죽이 리본처럼 흐를 때까지 마카로나주한다',
    '지름 3.5cm로 짜고 팬 바닥을 두드려 기포를 뺀다',
    '표면이 손에 묻지 않을 때까지 건조한다',
    '굽고 완전히 식혀 필링을 채운다',
]


def _ing(base, **changes):
    """기본 배합에서 몇 가지 양만 바꾼 새 목록. changes 키는 재료 이름."""
    return [{**i, 'amount': changes.get(i['name'], i['amount'])} for i in base]


def _v(no, days_ago, temp, minutes, *, rating, text, symptoms=(), rest=None, rest_type='', env=(None, None),
       ingredients=None, steps=None, goal='', info='', public=True, analysis=None):
    return {
        'no': no, 'days_ago': days_ago, 'oven_temp': temp, 'bake_minutes': minutes, 'rating': rating,
        'symptom_text': text, 'symptoms': symptoms, 'rest_minutes': rest, 'rest_type': rest_type,
        'temperature': env[0], 'humidity': env[1], 'ingredients': ingredients or [], 'steps': steps or [],
        'goal': goal, 'additional_info': info, 'is_public': public, 'analysis': analysis,
    }


# 페이지 목록. 버전 'days_ago'는 오늘 기준 며칠 전에 썼는지 (대시보드 '이번 달/지난달' 그래프용)
PAGES = [
    {
        'key': 'main_macaron', 'user': 'main', 'menu': '마카롱', 'title': '매끈한 마카롱 꼬끄 도전기',
        'goal': '피에가 고르게 올라오고 속이 꽉 찬 꼬끄', 'status': 'done', 'base_recipe': True,
        'versions': [
            _v(1, 20, 150, 14, rating=1, rest=30, rest_type='건조', env=(24.0, 78.0),
               ingredients=MACARON, steps=MACARON_STEPS, symptoms=('피에 없음', '윗면 갈라짐'),
               text='피에가 하나도 안 생기고 윗면이 쩍쩍 갈라졌어요. 비 오는 날이라 30분 말렸는데도 표면이 끈적했어요.',
               info='머랭은 뿔이 살짝 휘는 정도까지 쳤어요.',
               analysis={
                   'cause': '습도 78%에서 건조 30분은 짧아 표면 막이 생기지 않았어요. 막 없이 구우면 속 공기가 '
                            '아래(피에)로 못 빠지고 윗면을 뚫고 나와 갈라져요.',
                   'improvements': ['제습기를 켜고 손으로 만져도 묻지 않을 때까지 50~60분 건조하기',
                                    '머랭은 뿔이 꼿꼿하게 설 때까지 단단하게 치기'],
                   'sources': ['마카롱 표면 건조: 꼬끄 표면에 얇은 막이 생겨야 구울 때 공기가 아래로 빠지며 피에가 '
                               '형성된다. 습도가 높으면 건조 시간을 늘린다.',
                               'NCS 과자류제품 제조: 머랭의 안정성은 설탕 투입 시점과 휘핑 정도에 따라 달라진다.'],
                   'recommend': ('butter_macaron', 2),
               }),
            _v(2, 10, 150, 14, rating=3, rest=60, rest_type='건조', env=(21.0, 55.0),
               ingredients=MACARON, steps=MACARON_STEPS, symptoms=('속 빔',),
               text='제습기 켜고 60분 말렸더니 피에는 예쁘게 생겼어요! 그런데 반으로 갈라 보니 속이 텅 비었어요.',
               analysis={
                   'cause': '건조는 충분했지만 이 오븐은 표기보다 10℃ 높아 실제 160℃로 구워졌어요. 겉이 너무 빨리 '
                            '부풀어 굳으면서 속 반죽이 따라 올라오지 못해 속이 비었어요.',
                   'improvements': ['설정 온도를 140℃로 낮추고 굽는 시간을 16분으로 늘리기',
                                    '흰자를 하루 전에 분리해 냉장 숙성한 뒤 75g만 쓰기'],
                   'sources': ['마카롱 속 빔: 높은 온도에서 겉껍질이 먼저 굳으면 내부가 따라 오르지 못해 공간이 생긴다. '
                               '온도를 낮추고 시간을 늘린다.'],
               }),
            _v(3, 2, 140, 16, rating=5, rest=60, rest_type='건조', env=(18.0, 50.0),
               ingredients=_ing(MACARON, 흰자=75), steps=MACARON_STEPS,
               text='피에가 고르게 올라오고 속도 꽉 찼어요! 드디어 매끈한 꼬끄 성공 🎉',
               info='흰자는 하루 냉장 숙성했어요.'),
        ],
        'comparison': {
            'effective': ['ver2에서 건조를 30분 → 60분으로 늘리자 피에가 생기고 윗면 갈라짐이 사라졌어요.',
                          'ver3에서 온도를 150℃ → 140℃로 낮추고 14분 → 16분으로 늘리자 속 빔이 해결됐어요.'],
            'ineffective': ['ver2는 온도를 그대로 150℃로 둬서 피에는 생겼지만 속이 비었어요.'],
            'next': ['지금 ver3 배합을 기준으로 삼고, 습도가 60%를 넘는 날에는 건조를 70분까지 늘려 보세요.'],
        },
    },
    {
        'key': 'main_cookie', 'user': 'main', 'menu': '초코칩쿠키', 'title': '쫀득한 초코칩쿠키',
        'goal': '겉은 바삭, 속은 쫀득하고 두툼한 쿠키',
        'versions': [
            _v(1, 52, 180, 12, rating=2, rest=0, rest_type='휴지', env=(15.0, 45.0), symptoms=('너무 퍼짐',),
               ingredients=[{'name': '박력분', 'amount': 150, 'unit': 'g'}, {'name': '버터', 'amount': 100, 'unit': 'g'},
                            {'name': '흑설탕', 'amount': 80, 'unit': 'g'}, {'name': '달걀', 'amount': 50, 'unit': 'g'},
                            {'name': '초코칩', 'amount': 100, 'unit': 'g'}],
               text='반죽을 바로 구웠더니 얇게 다 퍼져서 과자처럼 됐어요.'),
            _v(2, 36, 180, 11, rating=4, rest=60, rest_type='휴지', env=(12.0, 40.0),
               ingredients=[{'name': '박력분', 'amount': 170, 'unit': 'g'}, {'name': '버터', 'amount': 100, 'unit': 'g'},
                            {'name': '흑설탕', 'amount': 80, 'unit': 'g'}, {'name': '달걀', 'amount': 50, 'unit': 'g'},
                            {'name': '초코칩', 'amount': 100, 'unit': 'g'}],
               text='냉장 1시간 휴지하고 밀가루를 20g 늘렸더니 두툼해졌어요. 조금만 더 쫀득했으면!'),
        ],
    },
    {
        'key': 'main_bread', 'user': 'main', 'menu': '식빵', 'title': '첫 우유식빵',
        'goal': '옆면이 주저앉지 않는 폭신한 식빵',
        'versions': [
            _v(1, 25, 180, 30, rating=2, rest=60, rest_type='발효', env=(10.0, 40.0), symptoms=('옆면 주저앉음',),
               ingredients=[{'name': '강력분', 'amount': 300, 'unit': 'g'}, {'name': '우유', 'amount': 200, 'unit': 'g'},
                            {'name': '설탕', 'amount': 20, 'unit': 'g'}, {'name': '버터', 'amount': 20, 'unit': 'g'},
                            {'name': '드라이이스트', 'amount': 4, 'unit': 'g'}],
               text='꺼내자마자 옆구리가 쑥 들어갔어요.'),
            _v(2, 4, 180, 35, rating=3, rest=50, rest_type='발효', env=(8.0, 35.0), public=False,
               ingredients=[{'name': '강력분', 'amount': 300, 'unit': 'g'}, {'name': '우유', 'amount': 190, 'unit': 'g'},
                            {'name': '설탕', 'amount': 20, 'unit': 'g'}, {'name': '버터', 'amount': 20, 'unit': 'g'},
                            {'name': '드라이이스트', 'amount': 4, 'unit': 'g'}],
               text='굽는 시간을 5분 늘리고 꺼내자마자 틀째 떨어뜨렸더니 덜 주저앉았어요. (아직 비공개 연습 중)'),
        ],
    },
    {
        'key': 'butter_macaron', 'user': 'butter', 'menu': '마카롱', 'title': '뚱카롱 꼬끄 성공기',
        'goal': '피에가 있는 동그란 꼬끄', 'status': 'done',
        'versions': [
            _v(1, 45, 150, 13, rating=2, rest=20, rest_type='건조', env=(20.0, 70.0), symptoms=('피에 없음', '기울어짐'),
               ingredients=MACARON, text='피에 없이 납작하고 한쪽으로 기울었어요. 건조를 거의 안 했어요.'),
            _v(2, 40, 145, 15, rating=5, rest=50, rest_type='건조', env=(19.0, 55.0), ingredients=MACARON,
               text='제습기 틀고 50분 말리고 145℃로 낮췄더니 피에가 동그랗게 올라왔어요. 장마철엔 건조가 전부예요!'),
        ],
    },
    {
        'key': 'butter_financier', 'user': 'butter', 'menu': '휘낭시에', 'title': '태운버터 휘낭시에',
        'goal': '겉바속촉, 버터 향 진하게',
        'versions': [
            _v(1, 9, 190, 12, rating=4, rest=60, rest_type='휴지', env=(9.0, 38.0), symptoms=('버터 향 약함',),
               text='식감은 좋은데 버터 향이 약해요. 다음엔 버터를 더 진하게 태워 볼게요.'),
        ],
    },
    {
        'key': 'dawn_saltbread', 'user': 'dawn', 'menu': '소금빵', 'title': '버터 동굴 소금빵',
        'goal': '바닥은 바삭, 속엔 버터 동굴', 'status': 'done',
        'versions': [
            _v(1, 33, 200, 15, rating=2, rest=50, rest_type='발효', env=(14.0, 50.0), symptoms=('버터 다 빠짐',),
               text='버터가 바닥으로 다 녹아 나와서 튀겨진 것처럼 됐어요.'),
            _v(2, 25, 210, 13, rating=4, rest=45, rest_type='발효', env=(13.0, 48.0), symptoms=('속 동굴 없음',),
               text='말 때 이음새를 꼭 집었더니 버터는 덜 빠졌는데 동굴이 작아요.'),
            _v(3, 15, 220, 12, rating=5, rest=45, rest_type='발효', env=(11.0, 45.0),
               text='버터를 차갑게 막대로 잘라 넣고 220℃로 짧게! 바닥 바삭, 동굴 완성 🥐'),
        ],
    },
    {
        'key': 'dawn_bread', 'user': 'dawn', 'menu': '식빵', 'title': '출근 전 식빵',
        'goal': '결이 찢어지는 식빵',
        'versions': [
            _v(1, 4, 180, 32, rating=3, rest=70, rest_type='발효', env=(7.0, 36.0), symptoms=('기공 거침',),
               text='맛은 좋은데 기공이 커요. 성형할 때 가스를 더 빼 볼게요.'),
        ],
    },
    {
        'key': 'canele', 'user': 'canele', 'menu': '까눌레', 'title': '까눌레 하얀 엉덩이 탈출',
        'goal': '바닥까지 진한 갈색, 속은 촉촉',
        'versions': [
            _v(1, 20, 230, 50, rating=2, rest=1440, rest_type='휴지', env=(12.0, 42.0), symptoms=('하얀 엉덩이',),
               text='바닥이 하얗게 남았어요. 밀랍을 너무 두껍게 바른 것 같아요.'),
            _v(2, 5, 230, 55, rating=3, rest=1440, rest_type='휴지', env=(9.0, 40.0), symptoms=('솟아오름',),
               text='바닥색은 나아졌는데 반죽이 틀 위로 솟았어요. 처음 온도를 낮춰 볼까요?'),
        ],
    },
]

FOLLOWS = [('main', 'butter'), ('main', 'dawn'), ('butter', 'main'), ('dawn', 'main'), ('canele', 'main'),
           ('butter', 'dawn'), ('canele', 'butter')]

# (누가, 페이지 key, 버전 번호)
LIKES = [
    ('butter', 'main_macaron', 3), ('dawn', 'main_macaron', 3), ('canele', 'main_macaron', 3),
    ('butter', 'main_macaron', 1), ('dawn', 'main_macaron', 2),
    ('main', 'butter_macaron', 2), ('dawn', 'butter_macaron', 2),
    ('main', 'dawn_saltbread', 3), ('butter', 'dawn_saltbread', 3), ('canele', 'dawn_saltbread', 3),
    ('main', 'canele', 2), ('butter', 'main_cookie', 2),
]

# (누가, 페이지 key, 버전 번호, 며칠 전, 내용) — 시간 순서대로
COMMENTS = [
    ('butter', 'main_macaron', 1, 19, '저도 장마철에 똑같이 실패했어요 😭 제습기 꼭 켜 보세요!'),
    ('main', 'main_macaron', 1, 19, '감사해요! 다음엔 제습기 켜고 60분 말려 볼게요.'),
    ('dawn', 'main_macaron', 2, 9, '피에 생긴 거 축하해요! 속 빔은 온도 문제일 때가 많더라고요.'),
    ('butter', 'main_macaron', 3, 1, '피에 너무 예뻐요!! 온도 낮춘 게 신의 한 수네요 👏'),
    ('canele', 'main_macaron', 3, 1, '배합 그대로 따라 해 봐도 될까요?'),
    ('main', 'main_macaron', 3, 1, '그럼요! 흰자 숙성이 핵심이에요 😊'),
    ('main', 'butter_macaron', 2, 30, '이 글 보고 건조 시간 늘렸어요. 덕분에 용기 얻었어요!'),
    ('main', 'dawn_saltbread', 3, 14, '동굴 대박… 버터 막대로 자르는 팁 저장합니다'),
    ('dawn', 'canele', 1, 19, '밀랍은 얇게, 틀은 냉동실에 넣었다 쓰면 하얀 엉덩이가 줄어요.'),
]

BOOKMARKS = [('main', 'butter_macaron'), ('main', 'dawn_saltbread'), ('canele', 'main_macaron')]


class Command(BaseCommand):
    help = '최종 발표 시연용 더미 계정·마카롱 실패→극복 시리즈·커뮤니티 데이터를 넣는다 (GMS 안 씀).'

    def add_arguments(self, parser):
        parser.add_argument('--delete', action='store_true', help='시연 데이터만 지우고 끝낸다')
        parser.add_argument('--if-missing', action='store_true',
                            help='시연 계정이 이미 있으면 건너뛴다 (서버가 뜰 때마다 자동 실행용)')

    def handle(self, *args, delete=False, if_missing=False, **options):
        if if_missing and not delete and User.objects.filter(email__endswith=f'@{DEMO_DOMAIN}').exists():
            self.stdout.write('시연 데이터가 이미 있어 건너뜀')
            return
        # 버전 저장 신호가 '나도 같은 실패' 임베딩(GMS)을 부르지 않게 끈다
        with override_settings(SIMILAR_INDEX_ENABLED=False):
            with transaction.atomic():
                removed = self._delete()
                if delete:
                    self.stdout.write(self.style.SUCCESS(f'시연 계정 {removed}개와 그 데이터를 지웠어요.'))
                    return
                self._load()

    def _delete(self):
        users = User.objects.filter(email__endswith=f'@{DEMO_DOMAIN}')
        count = users.count()
        # 페이지 → 버전 순으로 지워야 PROTECT(메뉴) 걸림 없이 깔끔하다. 계정을 지우면 나머지는 CASCADE
        BakingPage.objects.filter(user__in=users).delete()
        users.delete()
        return count

    def _load(self):
        menus = {m.name: m for m in Menu.objects.all()}
        if '마카롱' not in menus:
            raise CommandError('메뉴가 없어요. 먼저 python manage.py load_menus 를 실행하세요.')
        now = timezone.now()

        def ago(days, hour=20):
            d = timezone.localtime(now) - timedelta(days=days)
            return timezone.make_aware(datetime(d.year, d.month, d.day, hour, 0)) if days else now

        users = {}
        for key, nickname, bio, (nx, ny) in USERS:
            user = User.objects.create_user(
                email=f'{key}@{DEMO_DOMAIN}', password=DEMO_PASSWORD, nickname=nickname, bio=bio,
                region_nx=nx, region_ny=ny,
            )
            User.objects.filter(pk=user.pk).update(date_joined=ago(60))
            users[key] = user
        for key, (oven_type, offset, memo) in OVENS.items():
            OvenProfile.objects.create(user=users[key], oven_type=oven_type, temp_offset=offset, memo=memo)

        pages, versions, pending_recs = {}, {}, []
        for spec in PAGES:
            menu = menus[spec['menu']]
            tags = {t.name: t for t in SymptomTag.objects.filter(menu=menu)}
            page = BakingPage.objects.create(
                user=users[spec['user']], menu=menu, title=spec['title'], goal=spec['goal'],
                status=spec.get('status', BakingPage.Status.IN_PROGRESS),
                base_recipe=(Recipe.objects.filter(menu=menu, source_type='seed').first()
                             if spec.get('base_recipe') else None),
            )
            pages[spec['key']] = page
            for v in spec['versions']:
                version = Version.objects.create(
                    page=page, version_no=v['no'], ingredients=v['ingredients'], steps=v['steps'],
                    oven_temp=v['oven_temp'], bake_minutes=v['bake_minutes'], rest_minutes=v['rest_minutes'],
                    rest_type=v['rest_type'], temperature=v['temperature'], humidity=v['humidity'],
                    env_source=Version.EnvSource.KMA, goal=v['goal'], symptom_text=v['symptom_text'],
                    additional_info=v['additional_info'], rating=v['rating'], is_public=v['is_public'],
                )
                for name in v['symptoms']:
                    if name not in tags:
                        raise CommandError(f'{menu.name}에 "{name}" 증상 태그가 없어요. load_menus를 다시 실행하세요.')
                    VersionSymptom.objects.create(version=version, tag=tags[name])
                created = ago(v['days_ago'])
                Version.objects.filter(pk=version.pk).update(created_at=created, updated_at=created)
                versions[(spec['key'], v['no'])] = version

                a = v['analysis']
                if a:
                    analysis = AIAnalysis.objects.create(
                        version=version, cause=a['cause'], improvements=a['improvements'], sources=a['sources'],
                        content_hash=content_hash(version), model=DEMO_MODEL, prompt_version=DEMO_PROMPT,
                        input_tokens=1850, output_tokens=160, created_at=created + timedelta(minutes=5),
                    )
                    if a.get('recommend'):
                        pending_recs.append((analysis, a['recommend']))

            first = page.versions.order_by('version_no').first()
            BakingPage.objects.filter(pk=page.pk).update(created_at=first.created_at if first else now)

            c = spec.get('comparison')
            if c:
                ids = list(page.versions.order_by('version_no').values_list('id', flat=True))
                AIComparison.objects.create(
                    page=page, version_ids=ids, covered_version_count=len(ids), effective_changes=c['effective'],
                    ineffective_changes=c['ineffective'], next_suggestion=c['next'], model=DEMO_MODEL,
                    prompt_version=DEMO_PROMPT, created_at=ago(2, hour=21),
                )

        # 극복 글 추천 스냅샷: 다른 사람의 극복 버전을 가리킨다
        for analysis, (page_key, no) in pending_recs:
            analysis.recommendations = [{'versionId': versions[(page_key, no)].pk, 'similarity': 0.86}]
            analysis.save(update_fields=['recommendations'])

        for a, b in FOLLOWS:
            Follow.objects.create(follower=users[a], following=users[b])
        for who, page_key, no in LIKES:
            Like.objects.create(user=users[who], version=versions[(page_key, no)])
        for i, (who, page_key, no, days, text) in enumerate(COMMENTS):
            comment = Comment.objects.create(user=users[who], version=versions[(page_key, no)], content=text)
            at = ago(days, hour=21) + timedelta(minutes=i)
            Comment.objects.filter(pk=comment.pk).update(created_at=at, updated_at=at)
        for who, page_key in BOOKMARKS:
            Bookmark.objects.create(user=users[who], page=pages[page_key])

        # 챗봇 대화 1개 (마카롱 ver3를 보며 나눈 대화)
        session = ChatSession.objects.create(
            user=users['main'], version=versions[('main_macaron', 3)], title='습도 높은 날 마카롱 건조',
            created_at=ago(1), last_message_at=ago(1) + timedelta(seconds=5),
        )
        ChatMessage.objects.create(session=session, role='user', created_at=ago(1),
                                   content='습도가 70% 넘는 날에도 마카롱을 구울 수 있을까요?')
        ChatMessage.objects.create(
            session=session, role='assistant', created_at=ago(1) + timedelta(seconds=5),
            content='구울 수 있어요! 제습기를 켠 방에서 손에 묻지 않을 때까지 60~70분 말려 주세요. '
                    '몽글베이커님 ver3처럼 140℃로 낮게 구우면 속 빔도 막을 수 있어요.',
        )

        self.stdout.write(self.style.SUCCESS(
            f'시연 데이터 완료: 계정 {len(users)}개, 페이지 {len(pages)}개, 버전 {len(versions)}개, '
            f'하트 {len(LIKES)}개, 댓글 {len(COMMENTS)}개, 팔로우 {len(FOLLOWS)}개'
        ))
        self.stdout.write('로그인: main@demo.ovenote (몽글베이커) / 비밀번호 ' + DEMO_PASSWORD)
