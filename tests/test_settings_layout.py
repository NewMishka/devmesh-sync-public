"""Settings and diagnosis expose common tasks first, preserving advanced actions."""
import importlib.util
import gc
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


@unittest.skipUnless(importlib.util.find_spec('PySide6'), 'PySide6 unavailable')
class SettingsLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import gui
        cls.gui = gui
        cls.app = gui.QApplication.instance() or gui.QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.requests = []
        requests = self.requests
        for name in ('refresh', 'refresh_info', 'discover_projects'):
            p = patch.object(self.gui.MainWindow, name, lambda *args, **kwargs: None)
            p.start(); self.addCleanup(p.stop)
        for name in ('wizard', 'test_lock', 'preview_with_notice'):
            p = patch.object(self.gui.MainWindow, name,
                             lambda *args, n=name: requests.append((n, {})))
            p.start(); self.addCleanup(p.stop)
        p = patch.object(self.gui.engine, 'APP_DIR', Path(self.tmp.name))
        p.start(); self.addCleanup(p.stop)
        self.window = self.gui.MainWindow()
        self.window.execute = lambda action, **kw: requests.append((action, kw))
        self.window.migration = lambda action, **kw: requests.append((action, kw))
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        from PySide6.QtCore import QEvent
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.window = None
        gc.collect()
        self.app.processEvents()

    def page(self, index):
        self.window.nav.setCurrentRow(index)
        self.app.processEvents()

    def test_connection_interval_and_parallelism_belong_to_distinct_cards(self):
        self.page(4)
        self.assertEqual(self.window.remote_label.parentWidget().title(), 'Подключение и папки')
        self.assertEqual(self.window.minutes.parentWidget().title(), 'Синхронизация по расписанию')
        self.assertEqual(self.window.parallel.parentWidget().title(), 'Производительность')
        self.assertEqual((self.window.minutes.minimum(), self.window.minutes.maximum()), (5, 1440))
        self.assertEqual((self.window.parallel.minimum(), self.window.parallel.maximum()), (1, 3))
        self.window.connection_settings_button.click()
        self.assertEqual(self.requests, [('wizard', {})])

    def test_legacy_schedule_only_offers_removal_in_gui(self):
        self.page(4)
        self.window.schedule_disable_button.click()
        self.assertEqual(self.requests, [('schedule-remove', {})])
        with patch.object(self.window, 'set_auto_sync') as enable:
            self.window.schedule_action_button.click()
        enable.assert_called_once_with(True)

    def test_recovery_is_collapsed_until_requested_and_keeps_all_commands(self):
        self.page(4)
        w = self.window
        self.assertFalse(w.settings_advanced_panel.isVisible())
        w.settings_advanced_toggle.click()
        self.assertTrue(w.settings_advanced_panel.isVisible())
        for b in w.settings_advanced_panel.findChildren(self.gui.QPushButton):
            b.click()
        self.assertEqual(self.requests, [
            ('filters-upgrade', {}), ('filters-upgrade', {'apply': True}),
            ('publish-legacy', {}), ('publish-legacy', {'apply': True}),
            ('rebaseline', {}), ('rebaseline', {'apply': True}),
        ])
        w.settings_advanced_toggle.click()
        self.assertFalse(w.settings_advanced_panel.isVisible())

    def test_recommended_diagnostics_are_visible_and_read_only_commands_preserved(self):
        self.page(5)
        self.assertTrue(self.window.local_diagnostic_button.isVisible())
        self.assertTrue(self.window.online_diagnostic_button.isVisible())
        self.window.local_diagnostic_button.click()
        self.window.online_diagnostic_button.click()
        self.assertEqual(self.requests, [('doctor', {}), ('doctor-online', {})])

    def test_advanced_diagnostics_require_expansion_and_keep_warning_boundaries(self):
        self.page(5)
        w = self.window
        self.assertFalse(w.diagnostics_advanced_panel.isVisible())
        w.diagnostics_advanced_toggle.click()
        self.assertTrue(w.diagnostics_advanced_panel.isVisible())
        labels = '\n'.join(x.text() for x in w.diagnostics_advanced_panel.findChildren(self.gui.QLabel))
        self.assertIn('временные файлы', labels)
        for b in w.diagnostics_advanced_panel.findChildren(self.gui.QPushButton):
            b.click()
        self.assertEqual(self.requests, [
            ('test_lock', {}), ('preview_with_notice', {}), ('status', {}), ('selftest', {}),
        ])
