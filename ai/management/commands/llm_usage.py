"""AI 가계부 보기 (OVENOTE-39).

  python manage.py llm_usage                  오늘 쓴 것 + 전체 쓴 것
  python manage.py llm_usage --days 7         오늘까지 최근 7일도 함께 보기
  python manage.py llm_usage --budget 10000   비교할 총 크레딧 바꾸기

가계부(LlmUsage)를 읽기만 한다. AI를 부르지 않아서 크레딧이 들지 않는다.
"""
import unicodedata
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Sum
from django.utils import timezone

from ai.models import LlmUsage

DEFAULT_BUDGET = 30000  # GMS에서 기간 동안 쓸 수 있는 총 크레딧
WIDTHS = (14, 8, 12, 12, 14)  # 표의 칸 너비


def start_of_day(day):
    """그날 0시 0분(한국 시간). "오늘 쓴 것"은 이 시각부터 센다."""
    return timezone.make_aware(datetime.combine(day, time.min))


def pad(text, width, right=True):
    """칸 너비를 맞춘다. 한글은 화면에서 영어 2글자만큼 넓어서 직접 센다."""
    text = str(text)
    size = sum(2 if unicodedata.east_asian_width(ch) in 'WF' else 1 for ch in text)
    space = ' ' * max(width - size, 0)
    return space + text if right else text + space


def line(*cells):
    """표 한 줄. 첫 칸(기능 이름)은 왼쪽, 숫자는 오른쪽에 맞춘다."""
    return ''.join(pad(cell, width, right=i > 0) for i, (cell, width) in enumerate(zip(cells, WIDTHS)))


class Command(BaseCommand):
    help = 'AI를 얼마나 썼는지 기능별로 보여준다 (크레딧을 쓰지 않는다)'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, help='오늘까지 최근 N일 합계도 보기')
        parser.add_argument('--budget', type=int, default=DEFAULT_BUDGET, help=f'총 크레딧 (기본 {DEFAULT_BUDGET})')

    def handle(self, *args, **options):
        days, budget = options['days'], options['budget']
        if days is not None and days < 1:
            raise CommandError('--days는 1 이상이어야 해요.')
        if budget < 1:
            raise CommandError('--budget은 1 이상이어야 해요.')

        usages = LlmUsage.objects.all()
        if not usages.exists():
            self.stdout.write('아직 기록이 없어요')
            return

        today = timezone.localdate()
        self.show_table(f'오늘 ({today})', usages.filter(created_at__gte=start_of_day(today)))
        if days:
            first = today - timedelta(days=days - 1)  # 오늘도 하루로 센다
            self.show_table(f'최근 {days}일 ({first} ~ {today})', usages.filter(created_at__gte=start_of_day(first)))
        total = self.show_table('전체', usages)

        self.stdout.write(f'전체 사용 {total:,.3f} / {budget:,} ({total / budget * 100:.2f}%)')
        self.stdout.write('※ 이 DB에 적힌 것만 센 값이에요. 진짜 남은 크레딧은 GMS 사이트에서 확인하세요.')

    def show_table(self, title, usages):
        """기능별 합계 표를 보여 주고, 크레딧 합계를 돌려준다."""
        self.stdout.write(f'[{title}]')
        # 같은 기능끼리 묶어서(values) 횟수와 합계를 센다(annotate). 크레딧을 많이 쓴 기능부터 보여 준다
        rows = list(usages.values('feature').annotate(
            calls=Count('id'), tokens_in=Sum('input_tokens'), tokens_out=Sum('output_tokens'), spent=Sum('credits'),
        ).order_by('-spent', 'feature'))
        if not rows:
            self.stdout.write('  쓴 기록이 없어요\n\n')
            return Decimal('0')

        names = dict(LlmUsage.Feature.choices)  # 'analysis' → '실패 분석'
        self.stdout.write(line('기능', '횟수', '입력 토큰', '출력 토큰', '크레딧'))
        self.stdout.write('-' * sum(WIDTHS))
        for r in rows:
            self.stdout.write(line(names.get(r['feature'], r['feature']), f"{r['calls']:,}", f"{r['tokens_in']:,}",
                                   f"{r['tokens_out']:,}", f"{r['spent']:,.3f}"))
        total = sum(r['spent'] for r in rows)
        self.stdout.write('-' * sum(WIDTHS))
        self.stdout.write(line('합계', f"{sum(r['calls'] for r in rows):,}", f"{sum(r['tokens_in'] for r in rows):,}",
                               f"{sum(r['tokens_out'] for r in rows):,}", f'{total:,.3f}') + '\n\n')
        return total
