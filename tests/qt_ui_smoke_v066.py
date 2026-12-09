"""Manual native PySide6 smoke test of the DevMesh Sync v0.6.6 window.

Run on Windows/Ubuntu in a graphical desktop session:
    python tests/qt_ui_smoke_v066.py
Uses temporary app state. Does NOT contact Keenetic or execute rclone.
"""
import os
import faulthandler
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
faulthandler.dump_traceback_later(20, repeat=True)
sys.path.insert(0, str(ROOT))

try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    print('SKIP: PySide6 missing')
    raise SystemExit(2)

with tempfile.TemporaryDirectory(prefix='devmesh-ui-') as temp:
    os.environ['CODEX_SYNC_HOME'] = str(Path(temp) / 'state')
    import gui
    app = QApplication([])
    app.setStyle('Fusion')
    app.setStyleSheet(gui.STYLE)
    window = gui.MainWindow()
    window.show()
    app.processEvents()
    assert window.sync_all_button.text() == 'Настроить', 'First-run CTA missing'
    assert window.overview_switch.currentIndex() == 0, 'Expected onboarding page'
    assert not window.log_panel.isVisible(), 'Activity log must start collapsed'
    assert window.nav.count() == 6, 'Navigation sections unexpectedly changed'
    assert window.windowTitle().startswith(f'DevMesh Sync v{gui.GUI_VERSION} '), 'UI version incorrect'
    print('PASS: Qt window, onboarding, navigation and log visibility')
    # Do not force close with a live background scanner; cleanly exit at idle.
    from PySide6.QtCore import QTimer
    def stop():
        if window._scan_thread is not None:
            QTimer.singleShot(100, stop)
        else:
            window.close()
            app.quit()
    QTimer.singleShot(100, stop)
    QTimer.singleShot(15000, app.quit)
    code=app.exec()
    print('PASS: Qt event loop stopped', flush=True)
    if window._scan_thread is not None:
        raise SystemExit('FAIL: scanner did not stop')
    raise SystemExit(code)
