import json
import tempfile
from io import StringIO
from pathlib import Path

from django.core.management import CommandError, call_command
from django.db import IntegrityError
from django.test import TestCase

from .models import Menu, SymptomTag


def load(**kwargs):
    call_command('load_menus', stdout=StringIO(), **kwargs)


class LoadMenusCommandTests(TestCase):
    def test_loads_team_seed(self):
        load()
        self.assertEqual(Menu.objects.count(), 22)
        self.assertEqual(SymptomTag.objects.count(), 86)

        macaron = Menu.objects.get(pk=1)
        self.assertEqual(macaron.name, '마카롱')
        self.assertEqual(macaron.category, Menu.Category.PASTRY)
        self.assertIn('꼬끄', macaron.aliases)
        self.assertEqual(macaron.image_url, '')  # 시드의 null → 빈 문자열

        pied = SymptomTag.objects.get(pk=1)
        self.assertEqual(pied.menu, macaron)
        self.assertEqual(pied.name, '피에 없음')
        self.assertTrue(pied.causes and pied.fixes)

    def test_idempotent(self):
        load()
        load()
        self.assertEqual(Menu.objects.count(), 22)
        self.assertEqual(SymptomTag.objects.count(), 86)

    def test_updates_changed_seed(self):
        load()
        seed = [{
            'menuId': 1, 'name': '마카롱', 'category': '제과', 'aliases': [], 'imageUrl': None,
            'symptoms': [{'symptomId': 1, 'name': '피에 없음', 'description': '수정된 설명',
                          'causes': ['a'], 'fixes': ['b']}],
        }]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'menus.json'
            path.write_text(json.dumps(seed, ensure_ascii=False), encoding='utf-8')
            load(path=path)
        self.assertEqual(SymptomTag.objects.get(pk=1).description, '수정된 설명')

    def test_new_rows_after_seed_do_not_collide(self):
        load()
        menu = Menu.objects.create(name='새 메뉴', category=Menu.Category.BREAD)
        self.assertGreater(menu.pk, 22)

    def test_missing_file(self):
        with self.assertRaises(CommandError):
            load(path=Path('/nonexistent/menus.json'))


class SymptomTagModelTests(TestCase):
    def test_name_unique_per_menu(self):
        menu = Menu.objects.create(name='쿠키', category=Menu.Category.PASTRY)
        SymptomTag.objects.create(menu=menu, name='퍼짐', description='d')
        with self.assertRaises(IntegrityError):
            SymptomTag.objects.create(menu=menu, name='퍼짐', description='d')

    def test_same_name_allowed_on_other_menu(self):
        a = Menu.objects.create(name='쿠키', category=Menu.Category.PASTRY)
        b = Menu.objects.create(name='스콘', category=Menu.Category.PASTRY)
        SymptomTag.objects.create(menu=a, name='탐', description='d')
        SymptomTag.objects.create(menu=b, name='탐', description='d')
        self.assertEqual(SymptomTag.objects.filter(name='탐').count(), 2)

    def test_menu_delete_cascades(self):
        menu = Menu.objects.create(name='쿠키', category=Menu.Category.PASTRY)
        SymptomTag.objects.create(menu=menu, name='퍼짐', description='d')
        menu.delete()
        self.assertFalse(SymptomTag.objects.exists())
