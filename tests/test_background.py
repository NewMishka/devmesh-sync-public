import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import codex_sync as engine
import background


class BackgroundSettings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_preferences_roundtrip_and_invalid_values_never_overwrite(self):
        target = self.root / 'runtime.json'
        self.assertEqual(background.load_preferences(target), {'enabled': False, 'minutes': 10})
        background.save_preferences(target, enabled=True, minutes=15)
        original = target.read_bytes()
        self.assertEqual(background.load_preferences(target), {'enabled': True, 'minutes': 15})
        for enabled, minutes in ((1, 15), (True, 4), (True, True), (False, 1441)):
            with self.assertRaises(engine.SyncError):
                background.save_preferences(target, enabled=enabled, minutes=minutes)
            self.assertEqual(target.read_bytes(), original)
        target.write_text('{broken')
        with self.assertRaises(engine.SyncError): background.load_preferences(target)

    def test_linux_autostart_is_owned_quoted_and_reversible(self):
        target = self.root / 'autostart' / 'devmesh-sync.desktop'
        argv = ['/path with spaces/100%/DevMeshSync', '--background']
        with patch.object(background.sys, 'platform', 'linux'), \
             patch.object(background, 'autostart_path', return_value=target), \
             patch.object(background, 'startup_command', return_value=argv):
            self.assertFalse(background.autostart_enabled())
            background.set_autostart(True)
            text = target.read_text()
            self.assertIn('Exec="/path with spaces/100%%/DevMeshSync" "--background"', text)
            self.assertIn('Terminal=false', text)
            self.assertTrue(background.autostart_enabled())
            background.set_autostart(False)
            self.assertFalse(target.exists())
            target.write_text('foreign entry')
            for enabled in (True, False):
                with self.assertRaises(engine.SyncError): background.set_autostart(enabled)
            self.assertEqual(target.read_text(), 'foreign entry')

    def test_autostart_rejects_control_characters_before_writing(self):
        target = self.root / 'auto.desktop'
        with patch.object(background.sys, 'platform', 'linux'), \
             patch.object(background, 'autostart_path', return_value=target), \
             patch.object(background, 'startup_command', return_value=['/tmp/app\nInjected=true']):
            with self.assertRaises(engine.SyncError): background.set_autostart(True)
        self.assertFalse(target.exists())

    def test_corrupted_linux_autostart_is_reported_and_preserved(self):
        target = self.root / 'auto.desktop'; original = b'\xff\xfeinvalid'; target.write_bytes(original)
        with patch.object(background.sys, 'platform', 'linux'), \
             patch.object(background, 'autostart_path', return_value=target):
            with self.assertRaises(engine.SyncError): background.autostart_enabled()
            with self.assertRaises(engine.SyncError): background.set_autostart(True)
            with self.assertRaises(engine.SyncError): background.set_autostart(False)
        self.assertEqual(target.read_bytes(), original)

    def test_windows_uses_hkcu_run_without_shell_and_preserves_foreign_value(self):
        import sys
        registry = Mock(); registry.HKEY_CURRENT_USER = 1; registry.KEY_READ = 2; registry.KEY_SET_VALUE = 4; registry.REG_SZ = 1
        registry.OpenKey.return_value.__enter__ = Mock(return_value='key')
        registry.OpenKey.return_value.__exit__ = Mock(return_value=False)
        registry.CreateKeyEx.return_value.__enter__ = Mock(return_value='key')
        registry.CreateKeyEx.return_value.__exit__ = Mock(return_value=False)
        registry.QueryValueEx.side_effect = FileNotFoundError
        argv = [r'C:\Program Files\DevMesh\DevMeshSync.exe', '--background']
        with patch.dict(sys.modules, {'winreg': registry}), patch.object(background.sys, 'platform', 'win32'), \
             patch.object(background, 'startup_command', return_value=argv):
            background.set_autostart(True)
            registry.SetValueEx.assert_called_once_with('key', 'DevMeshSync', 0, 1, '"C:\\Program Files\\DevMesh\\DevMeshSync.exe" --background')
            registry.QueryValueEx.side_effect = None
            registry.QueryValueEx.return_value = ('foreign command', 1)
            with self.assertRaises(engine.SyncError): background.set_autostart(False)
            registry.DeleteValue.assert_not_called()

    def test_native_schedule_absence_is_distinct_from_query_failure(self):
        import subprocess
        import gui_model
        with patch.object(gui_model.os, 'name', 'nt'), patch.object(gui_model.sys, 'platform', 'win32'), \
             patch.object(gui_model.subprocess, 'run', side_effect=[
                 subprocess.CompletedProcess([], 1, b'', b'not found'),
                 subprocess.CompletedProcess([], 0, b'"Other task","N/A","Ready"\r\n', b'')]):
            self.assertIs(gui_model.schedule_state(), False)
        with patch.object(gui_model.os, 'name', 'nt'), \
             patch.object(gui_model.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', b'denied')):
            self.assertIsNone(gui_model.schedule_state())
