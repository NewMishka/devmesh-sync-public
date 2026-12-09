"""A WebDAV remote must never resolve to a Windows drive path."""
import dataclasses
import json
import os
from pathlib import Path
import shutil
import string
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import codex_sync as engine
import gui_model as model
import webdav_setup as setup


class RemoteNameTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'rclone.conf'
        self.original = b'[keep]\ntype = local\n'
        self.path.write_bytes(self.original)

    def test_preparation_rejects_all_drive_letters_before_rclone_or_writes(self):
        for name in string.ascii_letters:
            with self.subTest(name=name), patch.object(setup, '_run', return_value='OBSCURED') as run:
                with self.assertRaisesRegex(model.UIError, 'одной латинской буквы'):
                    setup.prepare_connection(self.path, name, 'https://example.invalid/', 'fixture', 'fixture-password', 'Projects')
                run.assert_not_called()
                self.assertEqual(self.path.read_bytes(), self.original)

    def test_direct_prepared_objects_cannot_bypass_operation_guards(self):
        prepared = setup.PreparedConnection(self.path, self.original, self.original, 'C:Projects')
        for name in string.ascii_letters:
            for operation in (setup.check_connection, setup.list_remote_folders, setup.discover_projects, setup.create_remote_folder):
                with self.subTest(name=name, operation=operation.__name__), \
                     patch.object(setup, '_run', return_value='') as run, \
                     patch.object(setup, '_trial_config') as trial:
                    with self.assertRaises(model.UIError):
                        operation(dataclasses.replace(prepared, remote_root=name + ':Projects'))
                    run.assert_not_called()
                    trial.assert_not_called()
                    self.assertEqual(self.path.read_bytes(), self.original)

    def test_saved_drive_letter_config_is_rejected_without_modifying_it(self):
        config = self.root / 'config.json'
        for name in string.ascii_letters:
            with self.subTest(name=name), patch.object(engine, 'CONFIG', config):
                cfg = {'version': 3, 'remote_root': name + ':Projects', 'projects': []}
                content = json.dumps(cfg).encode()
                config.write_bytes(content)
                with self.assertRaises(engine.SyncError):
                    engine.safe_config(cfg)
                with self.assertRaises(model.UIError):
                    model.read_settings()
                self.assertEqual(config.read_bytes(), content)
                self.assertIsNone(engine.REMOTE_ROOT_RE.fullmatch(cfg['remote_root']))

    def test_longer_and_numeric_remote_names_remain_compatible(self):
        for name in ('keenetic', 'C1', 'CC', 'c_', '1'):
            with self.subTest(name=name), patch.object(setup, '_run') as run:
                self.path.write_text(f'[{name}]\ntype = webdav\nurl = https://example.invalid/\nuser = fixture\npass = OLD\n')
                prepared = setup.prepare_connection(self.path, name, 'https://example.invalid/', 'fixture', '', 'Projects')
                self.assertEqual(prepared.remote_root, name + ':Projects')
                engine.safe_config({'version': 3, 'remote_root': prepared.remote_root, 'projects': []})
                run.assert_not_called()

    @unittest.skipUnless(os.name == 'nt' and shutil.which('rclone'), 'Windows and rclone required')
    def test_real_windows_rclone_drive_conflict_is_rejected_without_data_writes(self):
        content = b'[C]\ntype = webdav\nurl = https://example.invalid/\nuser = fixture\npass = OLD\n'
        self.path.write_bytes(content)
        probe = subprocess.run([shutil.which('rclone'), 'backend', 'features', 'C:ReviewProbe',
                                '--config', str(self.path)], cwd=self.root,
                               capture_output=True, text=True, timeout=15,
                               creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(probe.returncode, 0)
        self.assertEqual(json.loads(probe.stdout)['Name'], 'local')
        with patch.object(setup, '_run') as run:
            with self.assertRaises(model.UIError):
                setup.prepare_connection(self.path, 'C', 'https://example.invalid/', 'fixture', '', 'ReviewProbe')
            run.assert_not_called()
        self.assertFalse((self.root / 'ReviewProbe').exists())
        self.assertEqual(self.path.read_bytes(), content)
