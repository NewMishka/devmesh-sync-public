"""The chosen logo must survive application and native-package integration."""
import importlib.util
import os
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[1]
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256, 512)


@unittest.skipUnless(importlib.util.find_spec('PySide6'), 'PySide6 unavailable')
class BrandingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_application_identity_and_icons_are_available_at_desktop_sizes(self):
        import branding
        from PySide6.QtGui import QImage
        branding.configure_application(self.app)
        self.assertEqual(self.app.applicationName(), 'devmesh-sync')
        self.assertEqual(self.app.applicationDisplayName(), 'DevMesh Sync')
        self.assertEqual(self.app.desktopFileName(), 'devmesh-sync')
        self.assertFalse(self.app.windowIcon().isNull())
        for size in SIZES:
            image = QImage(str(branding.asset_path(f'devmesh-sync-{size}.png')))
            self.assertEqual((image.width(), image.height()), (size, size))
            # At 16px the rounded edge may lightly cover a corner pixel.
            self.assertLess(image.pixelColor(0, 0).alpha(), 32)
            self.assertFalse(self.app.windowIcon().pixmap(size, size).isNull())
        branding.validate_resources()

    def test_ico_contains_all_windows_scale_frames(self):
        from PySide6.QtGui import QIcon
        raw = (ROOT / 'installer/devmesh.ico').read_bytes()
        reserved, kind, count = struct.unpack_from('<HHH', raw)
        self.assertEqual((reserved, kind), (0, 1))
        sizes = set()
        for i in range(count):
            width, height, _, _, planes, depth, length, offset = struct.unpack_from('<BBBBHHII', raw, 6 + i * 16)
            sizes.add((width or 256, height or 256))
            self.assertEqual((planes, depth), (1, 32))
            self.assertLessEqual(offset + length, len(raw))
            self.assertEqual(raw[offset:offset + length],
                             (ROOT / f'assets/branding/devmesh-sync-{width or 256}.png').read_bytes())
        self.assertEqual(sizes, {(n, n) for n in SIZES if n <= 256})
        icon = QIcon(str(ROOT / 'installer/devmesh.ico'))
        for size in (16, 32, 48, 256):
            self.assertFalse(icon.pixmap(size, size).isNull())

    def test_runtime_loader_works_after_bundle_relocation_and_detects_missing_data(self):
        import branding
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp).resolve()
            shutil.copytree(ROOT / 'assets/branding', bundle / 'assets/branding')
            with patch.object(branding, '__file__', str(bundle / 'branding.py')):
                branding.validate_resources()
                self.assertFalse(branding.application_icon().isNull())
                (bundle / 'assets/branding/devmesh-sync.svg').unlink()
                with self.assertRaises(RuntimeError):
                    branding.validate_resources()

    def test_debian_icons_are_installed_from_the_same_canonical_assets(self):
        spec = importlib.util.spec_from_file_location('deb_branding', ROOT / 'installer/build_deb.py')
        deb = importlib.util.module_from_spec(spec); spec.loader.exec_module(deb)
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp)
            deb.install_branding_icons(staging)
            iconroot = staging / 'usr/share/icons/hicolor'
            self.assertEqual((iconroot / 'scalable/apps/devmesh-sync.svg').read_bytes(),
                             (ROOT / 'assets/branding/devmesh-sync.svg').read_bytes())
            for size in SIZES:
                self.assertEqual((iconroot / f'{size}x{size}/apps/devmesh-sync.png').read_bytes(),
                                 (ROOT / f'assets/branding/devmesh-sync-{size}.png').read_bytes())
        for desktop in (deb.DESKTOP, deb.SETUP_DESKTOP):
            self.assertIn('Icon=devmesh-sync\n', desktop)
            self.assertIn('StartupWMClass=devmesh-sync\n', desktop)

    def test_sidebar_and_dialogs_use_the_chosen_logo_in_both_themes(self):
        import gui
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(gui.engine, 'APP_DIR', Path(tmp)), \
             patch.object(gui.MainWindow, 'refresh'), \
             patch.object(gui.MainWindow, 'refresh_info'), \
             patch.object(gui.MainWindow, 'discover_projects'), \
             patch.object(gui.SetupDialog, 'load_connection'):
            window = gui.MainWindow()
            dialog = gui.SetupDialog(parent=window)
            try:
                for mode in ('light', 'dark'):
                    window.theme_manager.set_mode(mode)
                    window.show(); self.app.processEvents()
                    self.assertFalse(window.brand_logo.pixmap().isNull())
                    self.assertEqual(window.brand_logo.text(), '')
                    self.assertFalse(window.windowIcon().pixmap(32, 32).isNull())
                    self.assertFalse(dialog.windowIcon().pixmap(32, 32).isNull())
            finally:
                dialog.close(); dialog.deleteLater()
                window.close(); window.deleteLater()
                from PySide6.QtCore import QEvent
                self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
