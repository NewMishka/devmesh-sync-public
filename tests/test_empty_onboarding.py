"""Connection-only configuration is valid; data actions still need projects."""
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import codex_sync as engine
import gui_model as model


class EmptyOnboardingTests(unittest.TestCase):
    def test_first_source_hint_roundtrips_and_invalid_hint_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(engine, 'CONFIG', Path(tmp) / 'state/config.json'), \
             patch.object(engine, 'APP_DIR', Path(tmp) / 'state'):
            cfg = {'version': 3, 'remote_root': 'keenetic:Projects', 'projects': [
                {'name': 'Demo', 'local': str(Path(tmp) / 'new-local'), 'initial_source': 'remote'}]}
            saved, _ = model.save_settings(cfg, None)
            self.assertEqual(engine.load_config(), saved)
            cfg['projects'][0]['initial_source'] = 'invalid'
            with self.assertRaises(engine.SyncError):
                engine.safe_config(cfg)
    def test_connection_only_roundtrip_and_discovery(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(engine, 'CONFIG', Path(tmp) / 'state/config.json'), \
             patch.object(engine, 'APP_DIR', Path(tmp) / 'state'):
            cfg = model.validate_settings('keenetic:Projects', [])
            saved, digest = model.save_settings(cfg, None)
            self.assertEqual(model.read_settings(), (saved, digest))
            self.assertEqual(engine.load_config()['projects'], [])
            self.assertEqual(model.scan_snapshot(saved), ([], {}))
            with patch.object(engine, 'remote_details'), \
                 patch.object(engine, 'rclone') as remote:
                remote.return_value.stdout = ''
                self.assertEqual(engine.discover_remote_projects(saved), [])

    def test_sync_selection_without_projects_fails_before_data_actions(self):
        with self.assertRaises(engine.SyncError):
            engine.select_projects({'projects': []}, 'all')
