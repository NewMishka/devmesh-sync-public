"""Appearance changes must never change sync settings or credentials."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


@unittest.skipUnless(importlib.util.find_spec('PySide6'), 'PySide6 unavailable')
class ThemeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        import ui_theme
        self.themes = ui_theme
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'appearance.json'
        self.manager = ui_theme.ThemeManager(self.app, self.path)

    def tearDown(self):
        self.manager.deleteLater()
        from PySide6.QtCore import QEvent
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_default_follows_system_without_writing_preferences(self):
        from PySide6.QtCore import Qt
        self.assertEqual(self.manager.mode, 'system')
        self.app.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Dark)
        self.assertEqual(self.manager.effective, 'dark')
        self.app.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Light)
        self.assertEqual(self.manager.effective, 'light')
        self.assertFalse(self.path.exists())

    def test_explicit_choice_persists_and_ignores_system_changes(self):
        from PySide6.QtCore import Qt
        self.manager.set_mode('dark')
        self.app.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Light)
        self.assertEqual(self.manager.effective, 'dark')
        restored = self.themes.ThemeManager(self.app, self.path)
        self.assertEqual((restored.mode, restored.effective), ('dark', 'dark'))
        restored.deleteLater()
        self.assertEqual(json.loads(self.path.read_text()), {'theme': 'dark'})

    def test_system_choice_remains_system_across_restart(self):
        self.manager.set_mode('light')
        self.manager.set_mode('system')
        restored = self.themes.ThemeManager(self.app, self.path)
        self.assertEqual(restored.mode, 'system')
        restored.deleteLater()

    def test_corrupt_or_unknown_preference_falls_back_without_overwrite(self):
        for raw in ('invalid json', '{"theme":"unknown"}', '[]'):
            self.path.write_text(raw)
            restored = self.themes.ThemeManager(self.app, self.path)
            self.assertEqual(restored.mode, 'system')
            self.assertEqual(self.path.read_text(), raw)
            restored.deleteLater()

    def test_failed_save_preserves_active_mode_and_other_files(self):
        self.manager.set_mode('light')
        # A file in place of a parent directory is a real filesystem failure.
        blocker = self.path.parent / 'blocked'
        blocker.write_bytes(b'existing data')
        self.manager.path = blocker / 'appearance.json'
        with self.assertRaises(OSError):
            self.manager.set_mode('dark')
        self.assertEqual((self.manager.mode, self.manager.effective), ('light', 'light'))
        self.assertEqual(blocker.read_bytes(), b'existing data')
        self.assertEqual(json.loads(self.path.read_text()), {'theme': 'light'})

    def test_theme_changes_only_write_appearance_file(self):
        config = self.path.parent / 'config.json'
        remote = self.path.parent / 'rclone.conf'
        config.write_bytes(b'preserve project settings')
        remote.write_bytes(b'preserve credentials')
        for mode in ('light', 'dark', 'system'):
            self.manager.set_mode(mode)
        self.assertEqual(config.read_bytes(), b'preserve project settings')
        self.assertEqual(remote.read_bytes(), b'preserve credentials')
        self.assertEqual({p.name for p in self.path.parent.iterdir()},
                         {'appearance.json', 'config.json', 'rclone.conf'})

    def test_open_dialog_updates_with_readable_palette(self):
        from PySide6.QtGui import QPalette
        from PySide6.QtWidgets import QDialog, QLineEdit, QVBoxLayout
        dialog = QDialog()
        QVBoxLayout(dialog).addWidget(QLineEdit('Локальная папка'))
        dialog.show()
        try:
            for mode in ('dark', 'light'):
                self.manager.set_mode(mode)
                self.app.processEvents()
                palette = dialog.palette()
                bg = palette.color(QPalette.ColorRole.Window)
                fg = palette.color(QPalette.ColorRole.WindowText)
                self.assertEqual(bg.lightness() < 128, mode == 'dark')
                self.assertGreater(abs(fg.lightness() - bg.lightness()), 120)
        finally:
            dialog.close()
            dialog.deleteLater()

    def test_invalid_mode_is_rejected_without_changes(self):
        before = self.manager.mode
        with self.assertRaises(ValueError):
            self.manager.set_mode('invalid')
        self.assertEqual(self.manager.mode, before)
        self.assertFalse(self.path.exists())
