"""Regression expectations for the UI redesign (source contract, not Qt rendering).
These tests intentionally run without PySide6; the native smoke test is separate.
"""
from pathlib import Path
import unittest

SOURCE = Path(__file__).resolve().parents[1] / 'gui.py'


class UiContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code = SOURCE.read_text(encoding='utf-8')

    def test_new_user_sees_onboarding_instead_of_empty_grid(self):
        self.assertIn("self.overview_switch.setCurrentIndex(0 if state.page == 'welcome' else 1)", self.code)
        self.assertIn('Настроить хранилище', self.code)

    def test_logs_initially_collapsed_but_accessible(self):
        self.assertIn('self.log_panel.setVisible(False)', self.code)
        self.assertIn("button('Показать журнал  ▾', self.toggle_log)", self.code)

    def test_sidebar_has_explicit_visible_brand_colors(self):
        theme = (SOURCE.parent / 'ui_theme.py').read_text(encoding='utf-8')
        self.assertIn('QLabel#brandName', theme)
        self.assertIn('QLabel#brandSubtitle', theme)
        self.assertNotIn('QFrame#sidebar QLabel { color: white; }', self.code)

    def test_primary_action_is_setup_when_no_configuration(self):
        self.assertIn('self.sync_all_button.setText(', self.code)
        self.assertIn("if home_state(self.cfg).action == 'setup'", self.code)

    def test_cli_engine_invocation_remains_separate_process(self):
        self.assertIn('binary, argv = engine_process_command(*args)', self.code)
        self.assertIn('self.proc.setArguments(argv)', self.code)
        self.assertIn("return sys.executable, ['-u', str(BASE / 'codex_sync.py'), *args]", self.code)
        self.assertIn("getattr(sys, 'frozen', False)", self.code)


if __name__ == '__main__':
    unittest.main()
