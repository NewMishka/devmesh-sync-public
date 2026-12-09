"""Optional native Qt smoke test (Windows/Ubuntu), never runs production sync.

Run: python tests/qt_smoke_manual.py
Requires PySide6. Uses a temporary configuration and an empty test project.
"""
from pathlib import Path
import os
import sys
import tempfile
import json

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
except ImportError:
    print('SKIP: PySide6 unavailable; native GUI NOT tested')
    raise SystemExit(2)

with tempfile.TemporaryDirectory(prefix='codex-qt-smoke-') as t:
    base = Path(t)
    appdir = base/'state'
    appdir.mkdir()
    project = base/'empty-project'
    project.mkdir()
    (appdir/'config.json').write_text(json.dumps({
        'version': 3, 'remote_root': 'keenetic:Smoke-Test',
        'projects': [{'name':'QtSmoke','local':str(project)}],
    }), encoding='utf-8')
    os.environ['CODEX_SYNC_HOME'] = str(appdir)
    import gui
    app = QApplication([])
    app.setStyleSheet(gui.STYLE)
    window = gui.MainWindow()
    window.show()
    def stop():
        if window._scan_thread is not None:
            QTimer.singleShot(250, stop)
        else:
            window.close()
            app.quit()
    QTimer.singleShot(1500, stop)
    QTimer.singleShot(15000, app.quit)  # fail-safe for a hanging scan
    result = app.exec()
    if window._scan_thread is not None:
        print('FAIL: background Qt scanner did not finish')
        raise SystemExit(1)
    print('PASS: GUI constructed and Qt scan completed; no network or rclone used')
    raise SystemExit(result)
