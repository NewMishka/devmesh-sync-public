"""Independent regression probes against the unmodified v0.6.4 distribution.

Tests are deliberately expectation-oriented. A FAIL denotes an audit finding,
not a broken test suite. No remote network is accessed; only temporary files.
"""
import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('codex_sync', SRC / 'codex_sync.py')
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

class IndependentRequirements(unittest.TestCase):
    def test_excluded_ssh_tree_should_not_block_portability(self):
        """An explicitly excluded directory must not invalidate a project."""
        self.assertIn('- **/.ssh/**', sync.FILTERS.read_text())
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp)
            (p/'.ssh').mkdir()
            (p/'.ssh'/'COM1').write_text('excluded from transfer', encoding='utf-8')
            # Current version incorrectly raises SyncError.
            self.assertEqual(sync.validate_project_tree(p), 0)

    def test_scheduler_requires_healthy_baseline_not_only_initialized_json(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            local = base/'working'; local.mkdir()
            state = base/'state'; state.mkdir()
            (state/'initialized.json').write_text('{broken-json', encoding='utf-8')
            cfg = {'version': 3, 'remote_root':'keenetic:Codex-Projects',
                   'projects':[{'name':'alpha','local':str(local)}]}
            with patch.object(sync, 'HOME', base), patch.object(sync, 'APP_DIR',base/'app'), \
                 patch.object(sync,'load_config',return_value=cfg), \
                 patch.object(sync,'project_state',return_value=(local,'keenetic:Codex-Projects/alpha',state)), \
                 patch.object(sync,'run_process') as commands:
                # Expected: refuse to create a schedule for a corrupt baseline.
                with self.assertRaises(sync.SyncError):
                    sync.schedule_install(10)
                self.assertEqual(commands.call_count, 0)

    def test_doctor_online_should_detect_unpublished_project(self):
        with tempfile.TemporaryDirectory() as temp:
            local = Path(temp)/'alpha'; local.mkdir()
            state = Path(temp)/'state'; state.mkdir()
            (state/'initialized.json').write_text('{}', encoding='utf-8')
            cfg = {'version':3,'remote_root':'keenetic:Codex-Projects', 'projects':[{'name':'alpha','local':str(local)}]}
            class ManifestOnlyDav:
                def request(self, method, url, **kwargs):
                    if url.endswith(sync.MANIFEST):
                        return 200, __import__('json').dumps(sync.manifest_expected('alpha')).encode(), None
                    if '/_Ready/' in url:
                        return 404, b'', None
                    return 404,b'',None
            patches = [
                patch.object(sync,'project_state',return_value=(local,'keenetic:Codex-Projects/alpha',state)),
                patch.object(sync,'local_baseline_status',return_value='Локальная база корректна; WebDAV не проверен'),
                patch.object(sync,'validate_project_tree',return_value=2),
                patch.object(sync,'local_space_check',return_value=1000),
                patch.object(sync,'remote_details',return_value=({'type':'webdav'},'https://example.test/webdav/')),
                patch.object(sync,'validate_remote_names',return_value=3),
                patch.object(sync,'prepare_dav',return_value=(ManifestOnlyDav(),'https://example.test/webdav/')),
            ]
            with contextlib.ExitStack() as stack:
                for p in patches: stack.enter_context(p)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    # Expected: missing ready means WebDAV is not ready.
                    with self.assertRaises(sync.SyncError):
                        sync.doctor(cfg, online=True)

    def test_releases_have_consistent_sha256(self):
        spec = importlib.util.spec_from_file_location('verify_release',SRC/'verify_release.py')
        ver = importlib.util.module_from_spec(spec); spec.loader.exec_module(ver)
        self.assertEqual(ver.verify(SRC)[0],0)

    def test_disallowed_reserved_names(self):
        self.assertFalse(sync.windows_portable_component('COM1'))
        self.assertFalse(sync.windows_portable_component('CON.txt'))
        self.assertFalse(sync.windows_portable_component('LPT¹.cfg'))

if __name__=='__main__':
    unittest.main(verbosity=2)
