"""Credential isolation, lossless config updates and failure rollback."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import codex_sync as engine
import gui_model


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'rclone.conf'
        self.original = b'# keep me\n[other]\ntype = local\n\n[keenetic]\ntype = webdav\nurl = https://old.invalid/\nuser = old\npass = OLD\n'
        self.path.write_bytes(self.original)
        p = patch.object(engine, 'APP_DIR', self.root / 'app-state')
        p.start(); self.addCleanup(p.stop)

    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('webdav_setup'), 'GUI WebDAV service is missing')
        import webdav_setup
        return webdav_setup

    def prepare(self, **kw):
        api = self.api()
        return api.prepare_connection(self.path, 'keenetic', 'https://example.invalid/webdav/',
                                      'user', kw.get('password', 'secret%&!'), 'Codex-Projects')

    def test_trial_does_not_change_config_or_expose_password_in_arguments(self):
        api = self.api()
        calls = []
        def run(args, **kwargs):
            calls.append((args, kwargs))
            self.assertNotIn('secret%&!', str(args))
            self.assertFalse(kwargs.get('shell', False))
            if 'obscure' in args:
                self.assertEqual(kwargs['input'], 'secret%&!\n')
                return subprocess.CompletedProcess(args, 0, 'OBSCURED\n', '')
            trial = Path(args[args.index('--config') + 1])
            self.assertIn('pass = OBSCURED', trial.read_text())
            return subprocess.CompletedProcess(args, 0, '[]', '')
        with patch.object(api.subprocess, 'run', side_effect=run):
            prepared = self.prepare()
            api.check_connection(prepared)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(len(calls), 2)
        self.assertFalse(list(self.root.glob('*.tmp')))

    def test_save_preserves_other_remotes_and_rolls_back_if_app_save_fails(self):
        api = self.api()
        with patch.object(api, '_run', return_value='OBSCURED\n'):
            prepared = self.prepare()
        with self.assertRaisesRegex(gui_model.UIError, 'disk full'):
            api.commit_connection(prepared, lambda: (_ for _ in ()).throw(gui_model.UIError('disk full')))
        self.assertEqual(self.path.read_bytes(), self.original)
        api.commit_connection(prepared, lambda: None)
        self.assertIn(b'# keep me\n[other]\ntype = local\n', self.path.read_bytes())
        self.assertIn(b'pass = OBSCURED', self.path.read_bytes())
        self.assertNotIn(b'secret%&!', self.path.read_bytes())
        self.assertTrue(any(p.read_bytes() == self.original for p in self.root.glob('*.backup-*')))

    def test_concurrent_config_change_is_never_overwritten(self):
        api = self.api()
        with patch.object(api, '_run', return_value='OBSCURED\n'):
            prepared = self.prepare()
        changed = self.original + b'\n[new]\ntype = local\n'
        self.path.write_bytes(changed)
        with self.assertRaises(gui_model.UIError):
            api.commit_connection(prepared, lambda: self.fail('must not save app config'))
        self.assertEqual(self.path.read_bytes(), changed)

    def test_blank_password_keeps_existing_password(self):
        api = self.api()
        prepared = api.prepare_connection(self.path, 'keenetic', 'https://old.invalid/', 'old', '', 'Codex-Projects')
        self.assertIn(b'pass = OLD', prepared.content)

    def test_spaced_section_name_cannot_bypass_existing_remote_type(self):
        api = self.api()
        original = b'[ keenetic ]\ntype = local\n'
        self.path.write_bytes(original)
        with patch.object(api, '_run', return_value='OBSCURED') as run:
            with self.assertRaisesRegex(gui_model.UIError, 'занято'):
                self.prepare()
            run.assert_not_called()
        self.assertEqual(self.path.read_bytes(), original)

    def test_spaced_webdav_section_updates_once_and_preserves_other_remotes(self):
        api = self.api()
        original = self.original.replace(b'[other]', b'[ other ]').replace(b'[keenetic]', b'[ keenetic ]')
        other = original.split(b'[ keenetic ]', 1)[0]
        self.path.write_bytes(original)
        with patch.object(api, '_run', return_value='OBSCURED'):
            prepared = self.prepare()
        parser, _ = api._parse(prepared.content)
        self.assertEqual(set(parser.sections()), {'other', 'keenetic'})
        self.assertEqual(parser['keenetic']['url'], 'https://example.invalid/webdav/')
        self.assertIn(other, prepared.content)
        self.assertNotIn(b'[ keenetic ]', prepared.content)

    def test_duplicate_normalized_sections_are_rejected_without_changes(self):
        api = self.api()
        original = self.original + b'\n[ keenetic ]\ntype = local\n'
        self.path.write_bytes(original)
        with patch.object(api, '_run', return_value='OBSCURED') as run:
            with self.assertRaises(gui_model.UIError):
                self.prepare()
            run.assert_not_called()
        self.assertEqual(self.path.read_bytes(), original)

    def test_authentication_overrides_cannot_certify_basic_credentials(self):
        api = self.api()
        for option in ('headers = Authorization,Bearer fixture-token',
                       'headers = X-Required,fixture',
                       'bearer_token_command = fixture-command'):
            with self.subTest(option=option):
                original = self.original + option.encode() + b'\n'
                self.path.write_bytes(original)
                with patch.object(api, '_run', return_value='OBSCURED') as run:
                    with self.assertRaises(gui_model.UIError):
                        self.prepare()
                    run.assert_not_called()
                self.assertEqual(self.path.read_bytes(), original)

    def test_endpoint_change_with_old_bisync_state_requires_new_remote(self):
        api = self.api()
        state = engine.APP_DIR / 'state' / 'old-baseline'
        state.mkdir(parents=True)
        (state / 'initialized.json').write_text(json.dumps({'remote': 'keenetic:Codex-Projects/Demo'}))
        with patch.object(api, '_run', return_value='OBSCURED'):
            with self.assertRaisesRegex(gui_model.UIError, 'новое имя'):
                self.prepare()
            safe = api.prepare_connection(self.path, 'second', 'https://new.invalid/', 'user', 'p', 'Projects')
            self.assertEqual(safe.remote_root, 'second:Projects')

    def test_incompatible_vendor_and_environment_cannot_pass_trial(self):
        api = self.api()
        self.path.write_bytes(self.original + b'vendor = nextcloud\n')
        with patch.object(api, '_run', return_value='OBSCURED'):
            with self.assertRaisesRegex(gui_model.UIError, 'vendor'):
                self.prepare()
        self.path.write_bytes(self.original)
        with patch.dict(os.environ, {'RCLONE_WEBDAV_URL': 'https://other.invalid/'}), \
             patch.object(api, '_run', return_value='OBSCURED'):
            with self.assertRaisesRegex(gui_model.UIError, 'переопредел'):
                self.prepare()

    def test_missing_remote_cannot_reuse_orphaned_baseline(self):
        api = self.api()
        state = engine.APP_DIR / 'state' / 'orphan'
        state.mkdir(parents=True)
        (state / 'initialized.json').write_text(json.dumps({'remote': 'keenetic:Projects/Demo'}))
        self.path.unlink()
        with patch.object(api, '_run', return_value='OBSCURED'):
            with self.assertRaisesRegex(gui_model.UIError, 'новое имя'):
                self.prepare()

    def test_baseline_created_during_trial_prevents_endpoint_commit(self):
        api = self.api()
        with patch.object(api, '_run', return_value='OBSCURED'):
            prepared = self.prepare()
        state = engine.APP_DIR / 'state' / 'new-baseline'
        state.mkdir(parents=True)
        (state / 'initialized.json').write_text(json.dumps({'remote': 'keenetic:Projects/Demo'}))
        with self.assertRaisesRegex(gui_model.UIError, 'новое имя'):
            api.commit_connection(prepared, lambda: self.fail('must not save'))
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_backup_failure_leaves_both_configs_untouched(self):
        api = self.api()
        with patch.object(api, '_run', return_value='OBSCURED'):
            prepared = self.prepare()
        with patch.object(api, '_private_write', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                api.commit_connection(prepared, lambda: self.fail('must not save'))
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_first_remote_is_removed_if_app_save_fails(self):
        api = self.api()
        self.path.unlink()
        with patch.object(api, '_run', return_value='OBSCURED'):
            prepared = self.prepare()
        with self.assertRaises(gui_model.UIError):
            api.commit_connection(prepared, lambda: (_ for _ in ()).throw(gui_model.UIError('disk full')))
        self.assertFalse(self.path.exists())

    def test_encrypted_config_is_preserved(self):
        api = self.api()
        original = b'RCLONE_ENCRYPT_V0:\nencrypted data\n'
        self.path.write_bytes(original)
        with self.assertRaises(gui_model.UIError):
            self.prepare()
        self.assertEqual(self.path.read_bytes(), original)

    def test_invalid_input_cannot_inject_ini_or_shell(self):
        api = self.api()
        for name, url, login, password, folder in [
            ('bad:remote', 'https://example.invalid/', 'u', 'p', 'Projects'),
            ('new', 'http://example.invalid/', 'u', 'p', 'Projects'),
            ('new', 'https://u:p@example.invalid/', 'u', 'p', 'Projects'),
            ('new', 'https://example.invalid/', 'u\n[x]', 'p', 'Projects'),
            ('new', 'https://example.invalid/', 'u', 'p\n[x]', 'Projects'),
            ('new', 'https://example.invalid/', 'u', 'p', '../Projects'),
        ]:
            with self.subTest(name=name, url=url, folder=folder):
                with self.assertRaises(gui_model.UIError):
                    api.prepare_connection(self.path, name, url, login, password, folder)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_failure_and_timeout_never_echo_server_output(self):
        api = self.api()
        for result in [subprocess.CompletedProcess([], 1, '', 'secret%&!'),
                       subprocess.TimeoutExpired(['rclone'], 5, output='secret%&!')]:
            with patch.object(api.subprocess, 'run', side_effect=result if isinstance(result, Exception) else None,
                              return_value=result):
                with self.assertRaises(gui_model.UIError) as caught:
                    api._run(['version'])
                self.assertNotIn('secret%&!', str(caught.exception))

    def test_discovery_reaches_nested_documents_codex_and_selected_root(self):
        project = self.root / 'Documents' / 'Codex' / '2026-10-29' / 'my-project'
        project.mkdir(parents=True)
        (project / 'pyproject.toml').touch()
        with patch.object(engine, 'HOME', self.root):
            self.assertIn(str(project.resolve()), engine.discover_candidates())
        custom = self.root / 'custom' / 'demo'
        custom.mkdir(parents=True)
        (custom / 'package.json').touch()
        self.assertIn(str(custom.resolve()), engine.discover_candidates([custom.parent]))


class LauncherRegression(unittest.TestCase):
    def test_native_webdav_shortcuts_use_gui_without_cmd_or_terminal(self):
        root = Path(__file__).resolve().parents[1]
        iss = (root / 'installer/devmesh.iss').read_text(encoding='utf-8')
        setup = next(line for line in iss.splitlines() if 'Name:' in line and 'WebDAV' in line)
        self.assertIn('DevMeshSync.exe', setup)
        self.assertIn('--setup-webdav', setup)
        spec = importlib.util.spec_from_file_location('deb', root / 'installer/build_deb.py')
        deb = importlib.util.module_from_spec(spec); spec.loader.exec_module(deb)
        self.assertIn('Exec=/usr/bin/devmesh-sync --setup-webdav', deb.SETUP_DESKTOP)
        self.assertIn('Terminal=false', deb.SETUP_DESKTOP)

    @unittest.skipUnless(os.name == 'nt', 'Windows CMD regression')
    def test_compatibility_cmd_has_no_evel_error(self):
        source = Path(__file__).resolve().parents[1] / 'installer/configure-webdav.cmd'
        with tempfile.TemporaryDirectory() as d:
            launcher = Path(d) / 'configure-webdav.cmd'
            launcher.write_bytes(source.read_bytes())
            result = subprocess.run(['cmd.exe', '/d', '/c', str(launcher)], input='\n',
                                    capture_output=True, text=True, timeout=10)
            self.assertNotIn("'evel'", result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
