"""Read-only WebDAV navigation and explicitly requested folder creation."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import webdav_setup as api
from gui_model import UIError


class NavigationTests(unittest.TestCase):
    def test_discovery_uses_private_config_and_skips_uninitialized_directories(self):
        import codex_sync as engine
        calls = []
        trials = []
        def run(args, input_text=None):
            self.assertIn('--config', args)
            trial = Path(args[args.index('--config') + 1]); trials.append(trial)
            self.assertNotEqual(trial, self.path)
            self.assertEqual(trial.read_bytes(), self.prepared.content)
            self.assertNotIn('HIDDEN', str(args))
            calls.append(args[0])
            if args[:2] == ['lsf', '--dirs-only']:
                return 'Uninitialized/\nDemo/\n'
            if args[0] == 'cat':
                if '/Uninitialized/' in args[1]:
                    raise api.RcloneError('missing_folder', 3)
                if '/_Ready/' in args[1]:
                    return json.dumps({**engine.ready_payload('Demo'), 'generation': 'a' * 32})
                return json.dumps(engine.manifest_expected('Demo'))
            if args[:2] == ['lsf', '--files-only']:
                return engine.MARKER + '\n'
            self.fail('unexpected command')
        with patch.object(api, '_run', side_effect=run):
            self.assertEqual(api.discover_projects(self.prepared), ['Demo'])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertTrue(all(not trial.exists() for trial in trials))
        self.assertTrue(set(calls) <= {'lsf', 'cat'})

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'rclone.conf'
        self.original = b'[unrelated]\ntype = local\n'
        self.path.write_bytes(self.original)
        self.prepared = api.PreparedConnection(
            self.path, self.original,
            b'[keenetic]\ntype = webdav\nvendor = other\nurl = https://example.invalid/dav/\nuser = fixture-user\npass = HIDDEN\n',
            'keenetic:Projects')

    def run_probe(self, callback):
        calls = []
        def run(args, **kwargs):
            self.assertFalse(kwargs['shell'])
            self.assertTrue(kwargs['capture_output'])
            self.assertNotIn('fixture-user', str(args))
            self.assertNotIn('HIDDEN', str(args))
            self.assertIn('--config', args)
            trial = Path(args[args.index('--config') + 1])
            self.assertNotEqual(trial, self.path)
            self.assertEqual(trial.read_bytes(), self.prepared.content)
            if os.name != 'nt':
                self.assertEqual(trial.stat().st_mode & 0o077, 0)
            calls.append((args[1], args[2]))
            code, stdout, stderr = callback(args[1], args[2])
            return subprocess.CompletedProcess(args, code, stdout, stderr)
        return calls, patch.object(api.subprocess, 'run', side_effect=run)

    def test_selected_folder_success_does_not_require_root_listing(self):
        calls, probe = self.run_probe(lambda cmd, target: (0, '', ''))
        with probe:
            self.assertTrue(api.check_connection(self.prepared))
        self.assertEqual(calls, [('lsf', 'keenetic:Projects')])
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_classified_errors_never_expose_server_text_or_credentials(self):
        secret = 'fixture-user:HIDDEN raw-server-body'
        cases = [
            (3, 'directory not found', 'missing_folder'),
            (1, '401 Unauthorized', 'auth'),
            (1, '403 Forbidden', 'forbidden'),
            (1, 'x509: certificate signed by unknown authority', 'tls'),
            (1, 'dial tcp: lookup server: no such host', 'network'),
            (7, 'unknown failure', 'other'),
        ]
        for code, reason, kind in cases:
            with self.subTest(kind=kind):
                result = subprocess.CompletedProcess([], code, secret, reason + ' ' + secret)
                with patch.object(api.subprocess, 'run', return_value=result):
                    with self.assertRaises(UIError) as caught:
                        api._run(['lsf', 'keenetic:Projects'])
                self.assertEqual(caught.exception.kind, kind)
                self.assertEqual(caught.exception.returncode, code)
                self.assertNotIn(secret, str(caught.exception))
                self.assertNotIn('fixture-user', str(caught.exception))
                self.assertNotIn('HIDDEN', str(caught.exception))

    def test_missing_selected_folder_error_is_actionable(self):
        calls, probe = self.run_probe(lambda cmd, target: (3, '', 'directory not found'))
        with probe, self.assertRaises(UIError) as caught:
            api.check_connection(self.prepared)
        self.assertEqual(caught.exception.kind, 'missing_folder')
        self.assertIn('папк', str(caught.exception).lower())
        self.assertIn('адрес', str(caught.exception).lower())
        self.assertEqual(calls, [('lsf', 'keenetic:Projects')])

    def test_listing_root_works_even_when_selected_folder_is_missing(self):
        response = json.dumps([
            {'Name': 'Archive', 'Path': 'Archive', 'IsDir': True},
            {'Name': 'Мои проекты', 'Path': 'Мои проекты', 'IsDir': True},
        ])
        calls, probe = self.run_probe(lambda cmd, target: (0, response, ''))
        with probe:
            folders = api.list_remote_folders(self.prepared)
        self.assertEqual(calls, [('lsjson', 'keenetic:')])
        self.assertEqual(folders, [
            {'name': 'Archive', 'path': 'Archive', 'supported': True},
            {'name': 'Мои проекты', 'path': 'Мои проекты', 'supported': False},
        ])
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_nested_listing_returns_paths_relative_to_remote_root(self):
        response = json.dumps([{'Name': 'Projects', 'Path': 'Projects', 'IsDir': True}])
        calls, probe = self.run_probe(lambda cmd, target: (0, response, ''))
        with probe:
            self.assertEqual(api.list_remote_folders(self.prepared, 'Archive'),
                             [{'name': 'Projects', 'path': 'Archive/Projects', 'supported': True}])
        self.assertEqual(calls, [('lsjson', 'keenetic:Archive')])

    def test_root_404_explains_that_webdav_address_may_be_wrong(self):
        calls, probe = self.run_probe(lambda cmd, target: (3, '', 'directory not found'))
        with probe, self.assertRaises(UIError) as caught:
            api.list_remote_folders(self.prepared)
        self.assertEqual(caught.exception.kind, 'missing_folder')
        self.assertIn('адрес WebDAV', str(caught.exception))
        self.assertEqual(calls, [('lsjson', 'keenetic:')])

    def test_navigation_rejects_unsafe_and_unsupported_parent_paths_before_probe(self):
        for parent in ('../outside', '/Archive', 'Archive/', 'Archive//Projects', 'A\\B', '.', '..',
                       'Archive\n', 'Мои проекты', 'Folder name', None):
            with self.subTest(parent=parent), patch.object(api, '_run') as run:
                with self.assertRaises(UIError):
                    api.list_remote_folders(self.prepared, parent)
                run.assert_not_called()

    def test_server_cannot_inject_paths_or_controls_into_navigation(self):
        for name in ('../outside', 'A/B', 'A\\B', '.', '..', '', 'Line\nBreak', 'A\x00B', 'A\u202eB'):
            response = json.dumps([{'Name': name, 'Path': name, 'IsDir': True}])
            calls, probe = self.run_probe(lambda cmd, target: (0, response, ''))
            with self.subTest(name=name), probe:
                with self.assertRaises(UIError):
                    api.list_remote_folders(self.prepared)

    def test_malformed_or_mismatched_listing_is_rejected_without_saving(self):
        for response in ('bad json', '{}', '[null]',
                         '[{"Name":"Archive","Path":"../outside","IsDir":true}]'):
            calls, probe = self.run_probe(lambda cmd, target: (0, response, ''))
            with self.subTest(response=response), probe:
                with self.assertRaises(UIError):
                    api.list_remote_folders(self.prepared)
            self.assertEqual(self.path.read_bytes(), self.original)

    def test_empty_directory_listing_is_valid(self):
        calls, probe = self.run_probe(lambda cmd, target: (0, '[]', ''))
        with probe:
            self.assertEqual(api.list_remote_folders(self.prepared), [])

    def test_explicit_creation_only_creates_target_after_parent_check(self):
        created = set()
        def response(cmd, target):
            if cmd == 'mkdir':
                created.add(target)
                return 0, '', ''
            if target == 'keenetic:' or target in created:
                return 0, '', ''
            return 3, '', 'directory not found'
        calls, probe = self.run_probe(response)
        with probe:
            self.assertTrue(api.create_remote_folder(self.prepared))
        self.assertEqual(calls, [('lsf', 'keenetic:Projects'), ('lsf', 'keenetic:'),
                                 ('mkdir', 'keenetic:Projects'), ('lsf', 'keenetic:Projects')])
        self.assertEqual(created, {'keenetic:Projects'})
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_missing_parent_prevents_recursive_folder_creation(self):
        nested = api.PreparedConnection(self.path, self.original, self.prepared.content, 'keenetic:Archive/Projects')
        calls, probe = self.run_probe(lambda cmd, target: (3, '', 'directory not found'))
        with probe, self.assertRaises(UIError) as caught:
            api.create_remote_folder(nested)
        self.assertEqual(caught.exception.kind, 'missing_folder')
        self.assertIn('Родительская', str(caught.exception))
        self.assertEqual(calls, [('lsf', 'keenetic:Archive/Projects'), ('lsf', 'keenetic:Archive')])

    def test_existing_folder_is_idempotent_without_mkdir_or_parent_listing(self):
        calls, probe = self.run_probe(lambda cmd, target: (0, '', ''))
        with probe:
            self.assertTrue(api.create_remote_folder(self.prepared))
        self.assertEqual(calls, [('lsf', 'keenetic:Projects')])

    def test_auth_failure_never_attempts_creation(self):
        calls, probe = self.run_probe(lambda cmd, target: (1, '', '401 Unauthorized'))
        with probe, self.assertRaises(UIError) as caught:
            api.create_remote_folder(self.prepared)
        self.assertEqual(caught.exception.kind, 'auth')
        self.assertEqual(calls, [('lsf', 'keenetic:Projects')])

    def test_auth_redirect_override_is_rejected_before_any_credential_probe(self):
        values = {'type': 'webdav', 'vendor': 'other', 'auth_redirect': 'true'}
        with self.assertRaises(UIError):
            api._compatible(values)


if __name__ == '__main__':
    unittest.main()
