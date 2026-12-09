"""Black-box requirement tests for issues independently reported in audit v0.6.4.

These tests are written against the requirements and temporary files, and do
not replace any checks with hard-coded success values except in explicit
cross-component isolation tests (e.g. testing the unit writer not baseline).
"""
import ast
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import codex_sync as sync

ROOT = Path(__file__).resolve().parents[1]
READY_LOCAL = 'Локальная база корректна; WebDAV не проверен'


class PortabilityRequirements(unittest.TestCase):
    def test_explicit_ignored_private_directories_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            for hidden in ('.ssh', '.aws', '.azure', '.gnupg'):
                directory = p / hidden
                directory.mkdir()
                # Windows refuses these names at creation time. The remote
                # validator checks the forbidden variants independently.
                (directory / 'safe.txt').write_text('sensitive', encoding='utf-8')
                if os.name != 'nt':
                    (directory / 'COM1').write_text('sensitive', encoding='utf-8')
                    (directory / 'Bad?.py').write_text('sensitive', encoding='utf-8')
            self.assertEqual(sync.validate_project_tree(p), 0)

    def test_nested_private_directories_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p/'src'/'.ssh').mkdir(parents=True)
            (p/'src'/'.ssh'/'secret.txt').write_text('secret')
            (p/'src'/'main.py').write_text('print(1)')
            self.assertEqual(sync.validate_project_tree(p), 2)  # src and main.py

    def test_ignored_files_and_case_collisions_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p/'A.log').write_text('x')
            (p/'a.log').write_text('x')
            (p/'README.md').write_text('safe')
            self.assertEqual(sync.validate_project_tree(p), 1)

    def test_included_bad_name_must_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            if os.name == 'nt':
                # Windows itself rejects COM1, so use the independent remote
                # validator to enforce the same portability rule.
                with patch.object(sync, 'remote_list', return_value=['COM1.txt']):
                    with self.assertRaises(sync.SyncError):
                        sync.validate_remote_names('remote:root')
                return
            (p/'COM1.txt').write_text('bad')
            with self.assertRaises(sync.SyncError):
                sync.validate_project_tree(p)

    def test_remote_exclusions_match_local(self):
        listing = ['.ssh/COM1', 'src/.aws/BAD?.py', 'src/main.py', '.env', 'notes.log', '.gnupg/NUL']
        with patch.object(sync, 'remote_list', return_value=listing):
            self.assertEqual(sync.validate_remote_names('remote:root'), 1)

    def test_remote_included_bad_name_rejected(self):
        with patch.object(sync, 'remote_list', return_value=['src/COM1']):
            with self.assertRaises(sync.SyncError):
                sync.validate_remote_names('remote:root')

    def test_root_anchored_exclusion(self):
        self.assertTrue(sync._is_excluded('.codex-sync.lock'))
        self.assertTrue(sync._is_excluded('somewhere/.codex-sync.lock'))  # nested rule


class SchedulerRequirements(unittest.TestCase):
    def test_reject_corrupt_initialized_without_creating_units(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            local=p/'project'; local.mkdir()
            state=p/'state'; state.mkdir()
            (state/'initialized.json').write_text('{broken-json')
            cfg={'version':3,'remote_root':'keenetic:Projects','projects':[{'name':'A','local':str(local)}]}
            with patch.object(sync,'load_config',return_value=cfg), \
                 patch.object(sync,'project_state',return_value=(local,'keenetic:Projects/A',state)), \
                 patch.object(sync,'HOME',p), patch.object(sync,'APP_DIR',p/'config'), \
                 patch.object(sync,'run_process') as cmds, patch.object(sync.sys,'platform','linux'):
                with self.assertRaises(sync.SyncError):
                    sync.schedule_install(10)
                cmds.assert_not_called()
                self.assertFalse((p/'.config/systemd/user/codex-keenetic-sync.service').exists())

    def test_reject_corrupted_rclone_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp); local=p/'p'; local.mkdir(); state=p/'state';state.mkdir()
            cfg={'version':3,'remote_root':'keenetic:Projects','projects':[{'name':'A','local':str(local)}]}
            with patch.object(sync,'load_config',return_value=cfg), \
                 patch.object(sync,'project_state',return_value=(local,'keenetic:Projects/A',state)), \
                 patch.object(sync,'local_baseline_status',return_value='Отсутствует согласованная пара списков rclone bisync'), \
                 patch.object(sync,'run_process') as cmds:
                with self.assertRaises(sync.SyncError): sync.schedule_install(10)
                cmds.assert_not_called()


class DoctorRequirements(unittest.TestCase):
    def _run_doctor_with_remote(self, ready_status, local_status=READY_LOCAL):
        cfg={'version':3,'remote_root':'keenetic:Projects','projects':[{'name':'A','local':'/tmp/test-A'}]}
        local=Path('/tmp/test-A')
        state=Path('/tmp/nonexistent')
        class Dav:
            def request(self, method, url, **kwargs):
                if url.endswith(sync.MANIFEST):
                    return 200, json.dumps(sync.manifest_expected('A')).encode(), None
                if '/_Ready/' in url:
                    if ready_status==200:
                        data={**sync.ready_payload('A'),'generation':'a'*32}
                        return 200,json.dumps(data).encode(),None
                    return ready_status,b'',None
                return 404,b'',None
        patches=[patch.object(sync,'project_state',return_value=(local,'keenetic:Projects/A',state)),
                 patch.object(sync,'local_baseline_status',return_value=local_status),
                 patch.object(sync,'validate_project_tree',return_value=0),
                 patch.object(sync,'local_space_check',return_value=1234),
                 patch.object(sync,'remote_details',return_value=None),
                 patch.object(sync,'validate_remote_names',return_value=2),
                 patch.object(sync,'prepare_dav',return_value=(Dav(),'https://example.invalid/webdav/'))]
        with contextlib.ExitStack() as stack:
            for patcher in patches: stack.enter_context(patcher)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                sync.doctor(cfg, online=True)

    def test_unpublished_ready_fails(self):
        with self.assertRaises(sync.SyncError): self._run_doctor_with_remote(404)

    def test_valid_published_passes(self):
        self._run_doctor_with_remote(200)

    def test_new_not_initialized_can_pass_without_ready(self):
        self._run_doctor_with_remote(404,local_status='Нужна инициализация')


class GUIIdentity(unittest.TestCase):
    def test_gui_reads_engine_version(self):
        src=(ROOT/'gui.py').read_text(encoding='utf-8')
        tree=ast.parse(src)
        assigns=[node for node in tree.body if isinstance(node,ast.Assign)
                 and any(isinstance(target,ast.Name) and target.id=='VERSION' for target in node.targets)]
        self.assertEqual(len(assigns),1)
        self.assertEqual(ast.unparse(assigns[0].value),'engine.VERSION')
        # UI can have its own build number while still reading the engine version.
        self.assertRegex(src, r"(?m)^GUI_VERSION = '\d+\.\d+\.\d+'$")
        self.assertIn('ядро {VERSION}',src)
        self.assertNotIn("Codex Keenetic Sync v0.6.3",src)

if __name__=='__main__':
    unittest.main(verbosity=2)
