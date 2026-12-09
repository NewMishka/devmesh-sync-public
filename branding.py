"""One chosen logo and stable desktop identity for every application surface."""
from pathlib import Path
import sys

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QGuiApplication, QIcon, QImage
from PySide6.QtSvg import QSvgRenderer

APP_ID = 'DevMesh.DevMeshSync'
DESKTOP_ID = 'devmesh-sync'
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256, 512)


def asset_path(name):
    return Path(__file__).resolve().parent / 'assets' / 'branding' / name


def prepare_process_identity():
    """Call before QApplication so X11/Wayland and Windows get stable names."""
    QCoreApplication.setApplicationName(DESKTOP_ID)
    QGuiApplication.setApplicationDisplayName('DevMesh Sync')
    QGuiApplication.setDesktopFileName(DESKTOP_ID)
    if sys.platform == 'win32':
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)


def application_icon():
    icon = QIcon()
    for size in ICON_SIZES:
        icon.addFile(str(asset_path(f'devmesh-sync-{size}.png')))
    return icon


def configure_application(app):
    app.setApplicationName(DESKTOP_ID)
    app.setApplicationDisplayName('DevMesh Sync')
    app.setDesktopFileName(DESKTOP_ID)
    app.setWindowIcon(application_icon())


def validate_resources():
    if not QSvgRenderer(str(asset_path('devmesh-sync.svg'))).isValid():
        raise RuntimeError('Missing or invalid DevMesh Sync logo SVG')
    for size in ICON_SIZES:
        image = QImage(str(asset_path(f'devmesh-sync-{size}.png')))
        if image.isNull() or image.width() != size or image.height() != size:
            raise RuntimeError(f'Missing or invalid DevMesh Sync icon: {size}px')
