"""PyInstaller GUI entrypoint — dependencies are bundled at build time."""
import os
from pathlib import Path
import sys


def configure_bundled_tools():
    # Windows installer carries rclone.exe in tools; Linux .deb carries rclone.
    tools = Path(sys.executable).resolve().parent / 'tools'
    os.environ['PATH'] = str(tools) + os.pathsep + os.environ.get('PATH', '')


def main():
    configure_bundled_tools()
    if '--self-check' in sys.argv:
        # Headless post-install sanity check: verify bundled Qt imports,
        # child CLI and pinned rclone without touching remote user data.
        import subprocess
        from PySide6.QtWidgets import QApplication, QDialogButtonBox
        from PySide6.QtCore import QTranslator, QLibraryInfo
        from branding import prepare_process_identity, configure_application, validate_resources
        prepare_process_identity()
        app = QApplication([sys.argv[0]])
        configure_application(app)
        validate_resources()
        for size in (16, 32, 48, 256, 512):
            if app.windowIcon().pixmap(size, size).isNull():
                raise RuntimeError('Application icon missing from bundle')
        app.setStyle('Fusion')
        # Check the bundled theme module without saving user preferences.
        from ui_theme import stylesheet, control_icon
        from PySide6.QtSvg import QSvgRenderer
        from PySide6.QtWidgets import QLabel
        for theme in ('light', 'dark'):
            for name in ('chevron-down', 'chevron-up', 'check'):
                if not QSvgRenderer(control_icon(theme, name)).isValid():
                    raise RuntimeError('Control icon missing: ' + theme + '/' + name)
            app.setStyleSheet(stylesheet(theme))
            preview = QLabel('DevMesh Sync — проверка оформления')
            preview.resize(360, 60)
            if preview.grab().isNull():
                raise RuntimeError('Appearance rendering failed: ' + theme)
        translator = QTranslator(app)
        if not translator.load('qtbase_ru', QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            raise RuntimeError('Russian Qt translation missing from installer')
        app.installTranslator(translator)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        if 'Save' in buttons.button(QDialogButtonBox.StandardButton.Save).text():
            raise RuntimeError('Qt button translation is not active')
        binary = 'DevMeshCLI.exe' if os.name == 'nt' else 'DevMeshCLI'
        cli = Path(sys.executable).with_name(binary)
        tool = Path(sys.executable).parent / 'tools' / ('rclone.exe' if os.name == 'nt' else 'rclone')
        for args in ([str(cli), '--help'], [str(tool), 'version']):
            subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
                           creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        return 0
    from gui import main as gui_main
    return gui_main()

if __name__ == '__main__':
    raise SystemExit(main())
