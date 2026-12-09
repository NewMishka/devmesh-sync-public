"""Independent contrast checks for the principal UI text colors."""
from pathlib import Path
import re
import unittest
import importlib.util

THEME = (Path(__file__).resolve().parents[1] / 'ui_theme.py').read_text(encoding='utf-8')


def contrast(fg, bg):
    def luminance(value):
        rgb = [int(value[i:i+2], 16)/255 for i in (1,3,5)]
        rgb = [(c/12.92 if c <= 0.04045 else ((c+.055)/1.055)**2.4) for c in rgb]
        return sum(x*y for x,y in zip(rgb, (.2126,.7152,.0722)))
    a,b = sorted((luminance(fg),luminance(bg)),reverse=True)
    return (a+.05)/(b+.05)


class ContrastTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('PySide6'), 'PySide6 unavailable')
    def test_sidebar_brand_and_labels_are_legible(self):
        from ui_theme import THEMES
        for mode, colors in THEMES.items():
            for fg in ('ink', 'muted'):
                with self.subTest(mode=mode, foreground=fg):
                    self.assertGreaterEqual(contrast(colors[fg], colors['surface']), 4.5)

    @unittest.skipUnless(importlib.util.find_spec('PySide6'), 'PySide6 unavailable')
    def test_text_and_primary_button_contrast(self):
        from ui_theme import THEMES
        for mode, colors in THEMES.items():
            for fg, bg in (('ink', 'canvas'), ('muted', 'canvas'), ('muted', 'soft'),
                           ('accent_text', 'accent'), ('success', 'success_bg'),
                           ('danger', 'danger_bg'), ('warning', 'warning_bg')):
                with self.subTest(mode=mode, foreground=fg, background=bg):
                    self.assertGreaterEqual(contrast(colors[fg], colors[bg]), 4.5)

    def test_style_has_exact_named_selectors(self):
        for name in ('QLabel#brandName','QLabel#sidebarVersion','QLabel#pageTitle','QLabel#emptyTitle','QPushButton#primary'):
            self.assertRegex(THEME, re.escape(name)+r'\s*\{')

if __name__ == '__main__':
    unittest.main()
