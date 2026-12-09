"""Actual Qt window/timer events; no OS login changes or remote transfers."""
import codecs
import json
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


@unittest.skipUnless(importlib.util.find_spec('PySide6'), 'PySide6 unavailable')
class TrayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import gui
        cls.gui = gui
        cls.app = gui.QApplication.instance() or gui.QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        for name in ('refresh', 'refresh_info', 'discover_projects'):
            p = patch.object(self.gui.MainWindow, name); p.start(); self.addCleanup(p.stop)
        p = patch.object(self.gui.engine, 'APP_DIR', Path(self.tmp.name)); p.start(); self.addCleanup(p.stop)
        p = patch.object(self.gui.background, 'autostart_enabled', return_value=False); p.start(); self.addCleanup(p.stop)
        self.window = self.gui.MainWindow(); self.window.show(); self.app.processEvents()

    def tearDown(self):
        self.window._auto_timer.stop()
        if self.window.tray:
            self.window.tray.hide()
        self.window.tray = None
        self.window.close(); self.window.deleteLater()
        self.app.sendPostedEvents(None, self.gui.QEvent.Type.DeferredDelete)

    def enable_tray(self):
        p = patch.object(self.gui.QSystemTrayIcon, 'isSystemTrayAvailable', return_value=True)
        p.start(); self.addCleanup(p.stop)
        self.assertTrue(self.window.enable_tray())

    def test_close_and_minimize_hide_then_restore_without_exiting(self):
        w = self.window; self.enable_tray()
        with patch.object(w, 'running', return_value=True):
            w.close()
        self.assertFalse(w.isVisible())
        self.assertTrue(w.tray.isVisible())
        w.restore_window(); self.app.processEvents(); self.assertTrue(w.isVisible())
        w.showMinimized(); self.app.processEvents(); self.app.processEvents()
        self.assertFalse(w.isVisible())
        w.restore_window(); self.assertFalse(w.isMinimized())

    def test_no_tray_keeps_window_reachable(self):
        with patch.object(self.gui.QSystemTrayIcon, 'isSystemTrayAvailable', return_value=False):
            self.assertFalse(self.window.enable_tray())
        self.assertIsNone(self.window.tray)
        self.window.close(); self.assertFalse(self.window.isVisible())

    def test_explicit_exit_blocks_transfer_and_modal_setup(self):
        w = self.window; self.enable_tray()
        for busy, modal in ((True, None), (False, object())):
            with patch.object(w, 'running', return_value=busy), \
                 patch.object(self.gui.QApplication, 'activeModalWidget', return_value=modal), \
                 patch.object(self.gui.QMessageBox, 'warning') as warning, \
                 patch.object(self.app, 'quit') as quit_app:
                w.request_quit()
                quit_app.assert_not_called(); self.assertFalse(w._quit_requested)
                warning.assert_called_once()

    def test_explicit_exit_waits_for_scanner_before_quitting(self):
        from unittest.mock import Mock
        w = self.window; self.enable_tray(); thread = Mock()
        w._scan_thread = thread
        with patch.object(self.app, 'quit') as quit_app:
            w.request_quit(); quit_app.assert_not_called()
            self.assertTrue(w._quit_requested)
            w._scan_complete(); self.app.processEvents(); self.app.processEvents()
            thread.wait.assert_called_once(); quit_app.assert_called_once()

    def test_auto_tick_skips_busy_modal_and_unknown_or_legacy_schedule(self):
        w = self.window; w.cfg = {'projects': [{'name': 'Example'}]}
        w._auto_enabled = True
        with patch.object(w, 'execute') as execute:
            for legacy in (None, True):
                w._schedule_state = legacy; w._background_tick()
            w._schedule_state = False
            with patch.object(w, 'running', return_value=True): w._background_tick()
            with patch.object(self.gui.QApplication, 'activeModalWidget', return_value=object()): w._background_tick()
            execute.assert_not_called()
            w._background_tick(); execute.assert_called_once_with('run')

    def test_project_failures_preserve_verified_connection(self):
        w = self.window
        for action in ('doctor', 'check', 'lock-test'):
            w.last_connection_ok = True; w.last_action = action
            w.stdout_decoder = codecs.getincrementaldecoder('utf-8')()
            w.stderr_decoder = codecs.getincrementaldecoder('utf-8')()
            with patch.object(self.gui.QMessageBox, 'warning'):
                w.process_finished(1, self.gui.QProcess.ExitStatus.NormalExit)
            self.assertIs(w.last_connection_ok, True)

    def test_login_checkbox_rolls_back_on_permission_error(self):
        with patch.object(self.gui.background, 'set_autostart', side_effect=OSError('denied')), \
             patch.object(self.gui.QMessageBox, 'warning'):
            self.window.autostart_checkbox.click()
        self.assertFalse(self.window.autostart_checkbox.isChecked())

    def test_discovery_never_prompts_while_hidden(self):
        from unittest.mock import Mock
        w = self.window; w.hide()
        proc = Mock()
        proc.readAllStandardOutput.return_value = json.dumps({'remote_projects': ['New'], 'local_projects': []}).encode()
        proc.readAllStandardError.return_value = b''
        w.discovery_proc = proc; w._discovery_digest = w.digest
        with patch.object(w, '_offer_remote_project') as offer:
            w._discovery_finished(proc, 0, self.gui.QProcess.ExitStatus.NormalExit, False)
            offer.assert_not_called()
        self.assertTrue(w._discovery_deferred)
        self.assertEqual(w._discovery_prompted, set())
        w.restore_window(); self.app.processEvents()
        w.discover_projects.assert_called_once()

    def test_background_entrypoint_hides_only_with_available_tray(self):
        script = r'''
import sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
import gui
available = sys.argv[1] == 'yes'
gui.QSystemTrayIcon.isSystemTrayAvailable = staticmethod(lambda: available)
gui.schedule_state = lambda: False
gui.MainWindow.discover_projects = lambda *a, **kw: None
original = gui.MainWindow
windows = []
class Observed(original):
    def __init__(self):
        super().__init__(); windows.append(self)
gui.MainWindow = Observed
failures = []
def finish():
    w = windows[0]
    if w.isVisible() == available: failures.append('unexpected visibility')
    w.request_quit()
with tempfile.TemporaryDirectory() as tmp:
    gui.engine.APP_DIR = Path(tmp)
    gui.engine.CONFIG = Path(tmp) / 'config.json'
    sys.argv = ['gui.py', '--background']
    # Qt timer can be created before QApplication, but started only once it exists.
    old_init = Observed.__init__
    def init(self):
        old_init(self); gui.QTimer.singleShot(300, finish)
    Observed.__init__ = init
    code = gui.main()
    assert code == 0 and not failures, failures
print('background startup and exit OK')
'''
        for available in ('yes', 'no'):
            with self.subTest(tray=available):
                result = subprocess.run([sys.executable, '-c', script, available],
                    cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=30,
                    env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONFAULTHANDLER='1'),
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('background startup and exit OK', result.stdout)
