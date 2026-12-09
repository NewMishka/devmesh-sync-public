"""Fresh regression probes for Codex Keenetic Sync 0.5.0.
Tests deliberately do not use the project's original test modules.
They're designed to demonstrate behavior rather than claim safety.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
import importlib.util
import os
import platform
import subprocess
import sys

CODE = Path(__file__).resolve().parent / 'codex_sync.py'
spec = importlib.util.spec_from_file_location('audit_subject', CODE)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

class FreshAudit(TestCase):
    def test_01_remote_case_collision_sibling_is_detected(self):
        with mock.patch.object(mod, 'remote_list', return_value=['Src/file1.py','src/file2.py']):
            with self.assertRaises(mod.SyncError):
                mod.validate_remote_names('keenetic:Codex-Projects/demo')

    def test_02_baseline_remote_case_collision_same_file_is_detected(self):
        with mock.patch.object(mod, 'remote_list', return_value=['Src/file1.py','src/file1.py']):
            with self.assertRaises(mod.SyncError):
                mod.validate_remote_names('keenetic:Codex-Projects/demo')

    def test_03_reserved_unicode_windows_device_name_is_detected(self):
        self.assertFalse(mod.windows_portable_component('COM¹'))

    def test_04_no_secrets_ssh_private_key_upload(self):
        filters = (CODE.parent / 'filters.txt').read_text()
        self.assertRegex(filters, r'id_ed25519')

    def test_05_noninteractive_process_has_bounded_timeout(self):
        with mock.patch.object(mod.subprocess, 'run') as fn:
            fn.return_value.returncode = 0
            fn.return_value.stderr = ''
            mod.run_process(['fake-rclone','bisync'], capture=False)
            self.assertIsNotNone(fn.call_args.kwargs['timeout'])

    def test_06_doctor_is_read_only(self):
        with TemporaryDirectory() as td:
            old = mod.APP_DIR
            try:
                mod.APP_DIR = Path(td) / 'app'
                with mock.patch.object(mod, 'FILTERS', (CODE.parent / 'filters.txt')):
                    proj = Path(td) / 'project'
                    proj.mkdir()
                    cfg={'version':3,'remote_root':'keenetic:Projects','projects':[{'name':'demo','local':str(proj)}]}
                    with mock.patch.object(mod,'local_space_check',return_value=1000):
                        mod.doctor(cfg,online=False)
                    self.assertFalse((mod.APP_DIR/'host-id').exists())
            finally:
                mod.APP_DIR = old

    def test_07_local_sibling_case_collision_detected(self):
        if platform.system().lower() != 'linux':
            self.skipTest('needs case-sensitive FS')
        with TemporaryDirectory() as td:
            p=Path(td)
            (p/'Src').mkdir(); (p/'src').mkdir()
            with self.assertRaises(mod.SyncError):
                mod.validate_project_tree(p)

    def test_08_filter_digest_stable(self):
        self.assertEqual(mod.filter_digest(),mod.filter_digest())

    def test_09_malicious_root_rejected(self):
        cfg={'version':3,'remote_root':'keenetic:../etc', 'projects':[{'name':'X','local':str(Path.home()/'myproject')}]}
        with self.assertRaises(mod.SyncError):
            mod.safe_config(cfg)

    def test_10_invalid_https_scheme_refused(self):
        dav=mod.HttpDav(('u','p'))
        with self.assertRaises(mod.SyncError):
            dav.request('GET','http://example.invalid/a')

if __name__ == '__main__':
    import unittest
    unittest.main(verbosity=2)
