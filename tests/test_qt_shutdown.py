"""Native subprocess regression: OK assertions must include clean Qt shutdown."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import unittest


@unittest.skipUnless(importlib.util.find_spec('PySide6'), 'PySide6 unavailable')
class QtShutdownTests(unittest.TestCase):
    def test_first_run_scan_and_window_shutdown_in_fresh_processes(self):
        root = Path(__file__).resolve().parents[1]
        for attempt in range(10):
            with self.subTest(attempt=attempt):
                try:
                    result = subprocess.run(
                        [sys.executable, '-u', str(root / 'tests/qt_ui_smoke_v066.py')],
                        cwd=root, capture_output=True, text=True, timeout=30,
                        env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONFAULTHANDLER='1'),
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                except subprocess.TimeoutExpired as exc:
                    self.fail(f'Window subprocess timed out: {exc.stdout!r}\n{exc.stderr!r}')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('PASS: Qt window', result.stdout)

    def test_object_signal_reference_counts_and_normal_process_exit(self):
        script = r'''
import gc, sys
from PySide6.QtCore import QObject, Signal, Slot, QCoreApplication, QEvent, Qt
app = QCoreApplication([])
class Sender(QObject):
    ready = Signal(object)
class Receiver(QObject):
    @Slot(object)
    def receive(self, value):
        pass
receiver = Receiver()
sender = Sender()
mode = Qt.ConnectionType.QueuedConnection if sys.argv[1] == 'queued' else Qt.ConnectionType.DirectConnection
sender.ready.connect(receiver.receive, mode)
def cycle():
    for value in (True, False, None, [], {}, 'payload'):
        sender.ready.emit(value)
    app.processEvents()
    gc.collect()
for _ in range(10): cycle()
before = (sys.getrefcount(True), sys.getrefcount(False))
for _ in range(60): cycle()
after = (sys.getrefcount(True), sys.getrefcount(False))
# Python 3.12+ immortal singleton counts are not meaningful reference counts.
# Still require real, normal subprocess cleanup on every supported Python.
if sys.version_info < (3, 12):
    assert all(a >= b for a, b in zip(after, before)), (sys.version, before, after)
sender.deleteLater(); receiver.deleteLater()
app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
app.processEvents(); gc.collect()
print('normal shutdown', flush=True)
'''
        for mode in ('direct', 'queued'):
            with self.subTest(mode=mode):
                result = subprocess.run([sys.executable, '-c', script, mode],
                                        capture_output=True, text=True, timeout=30,
                                        env=dict(os.environ, PYTHONFAULTHANDLER='1'),
                                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('normal shutdown', result.stdout)
