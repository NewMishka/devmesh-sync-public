"""GUI backend independent tests: no Qt, no rclone, no access to Keenetic."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import codex_sync as core
import gui_model as m


class GuiBackend(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.config_dir = base / 'sync-state'
        self.proj = base / 'example-project'
        self.proj.mkdir()
        (self.proj / 'AGENTS.md').write_text('test project')
        self.patches = [patch.object(core, 'APP_DIR', self.config_dir),
                        patch.object(core, 'CONFIG', self.config_dir / 'config.json')]
        for item in self.patches:
            item.start(); self.addCleanup(item.stop)
        self.cfg = {'version': 3, 'remote_root': 'keenetic:Codex-Projects',
                    'projects': [{'name': 'Example', 'local': str(self.proj)}]}

    def test_schedule_query_uses_bounded_readonly_native_command(self):
        import subprocess
        windows_xml = '<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Settings><Enabled>true</Enabled></Settings></Task>'
        cases = [
            ('nt', 'win32', windows_xml, True),
            ('nt', 'win32', windows_xml.replace('true', 'false'), False),
            ('nt', 'win32', '<Task/>', None),
            ('nt', 'win32', 'not XML', None),
            ('posix', 'linux', 'LoadState=loaded\nUnitFileState=enabled\nActiveState=active\n', True),
            ('posix', 'linux', 'LoadState=loaded\nUnitFileState=disabled\nActiveState=inactive\n', False),
            ('posix', 'linux', 'LoadState=not-found\nUnitFileState=\nActiveState=inactive\n', False),
            ('posix', 'linux', 'LoadState=loaded\nUnitFileState=enabled\nActiveState=inactive\n', None),
        ]
        for os_name, platform, output, expected in cases:
            with self.subTest(platform=platform, output=output), \
                 patch.object(m.os, 'name', os_name), patch.object(m.sys, 'platform', platform), \
                 patch.object(m.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, output, '')) as run:
                self.assertIs(m.schedule_state(), expected)
                self.assertLessEqual(run.call_args.kwargs['timeout'], 5)
                self.assertNotIn('shell', run.call_args.kwargs)
        for failure in (OSError('unavailable'), subprocess.TimeoutExpired('query', 3)):
            with patch.object(m.subprocess, 'run', side_effect=failure):
                self.assertIsNone(m.schedule_state())
        with patch.object(m.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, windows_xml, 'denied')):
            self.assertIsNone(m.schedule_state())

    def test_startup_without_configuration_does_not_create_files(self):
        self.assertEqual(m.read_settings(), (None, None))
        self.assertFalse(self.config_dir.exists())

    def test_new_configuration_roundtrip_preserves_schema(self):
        c, digest = m.save_settings(self.cfg, None)
        self.assertEqual(c, self.cfg)
        self.assertEqual(digest, hashlib.sha256(core.CONFIG.read_bytes()).hexdigest())
        self.assertEqual(json.loads(core.CONFIG.read_text())['version'], 3)

    def test_save_has_no_fallible_read_after_atomic_commit(self):
        original_read = m.read_settings
        def read_before_commit_only():
            if core.CONFIG.exists():
                raise OSError('simulated read failure after successful replace')
            return original_read()
        with patch.object(m, 'read_settings', side_effect=read_before_commit_only):
            cfg, digest = m.save_settings(self.cfg, None)
        self.assertEqual(cfg, self.cfg)
        self.assertEqual(digest, hashlib.sha256(core.CONFIG.read_bytes()).hexdigest())

    def test_writes_backup_previous_configuration(self):
        _, digest = m.save_settings(self.cfg, None)
        second = self.proj.parent / 'other-project'; second.mkdir()
        changed = m.add_project(self.cfg, 'Another', str(second))
        saved, _ = m.save_settings(changed, digest)
        self.assertEqual(len(saved['projects']), 2)
        copies = list(self.config_dir.glob('config.backup-*.json'))
        self.assertEqual(len(copies), 1)
        self.assertEqual(json.loads(copies[0].read_text()), self.cfg)

    def test_stale_settings_rejected_before_backup_and_write(self):
        _, digest = m.save_settings(self.cfg, None)
        changed = {**self.cfg, 'remote_root': 'keenetic:Another'}
        core.atomic_json(core.CONFIG, changed)
        with self.assertRaisesRegex(m.UIError, 'изменены другим процессом'):
            m.save_settings(self.cfg, digest)
        self.assertEqual(json.loads(core.CONFIG.read_text()), changed)
        self.assertFalse(list(self.config_dir.glob('config.backup-*')))

    def test_noop_save_makes_no_backup(self):
        _, digest = m.save_settings(self.cfg, None)
        m.save_settings(copy.deepcopy(self.cfg), digest)
        self.assertFalse(list(self.config_dir.glob('config.backup-*')))

    def test_add_duplicate_or_overlapping_folder_refused(self):
        with self.assertRaises(m.UIError):
            m.add_project(self.cfg, 'Example', str(self.proj))
        nested = self.proj / 'nested'; nested.mkdir()
        with self.assertRaises(m.UIError):
            m.add_project(self.cfg, 'Nested', str(nested))

    def test_add_nonexistent_folder_refused(self):
        with self.assertRaisesRegex(m.UIError, 'должен существовать'):
            m.add_project(self.cfg, 'Missing', str(self.proj / 'absent'))

    def test_refuse_remove_last_project(self):
        with self.assertRaisesRegex(m.UIError, 'последний проект'):
            m.remove_project(self.cfg, 'Example')

    def test_remove_only_from_config_never_deletes_project(self):
        new_dir = self.proj.parent / 'new'; new_dir.mkdir()
        cfg = m.add_project(self.cfg, 'New', str(new_dir))
        result = m.remove_project(cfg, 'New')
        self.assertEqual(len(result['projects']), 1)
        self.assertTrue(new_dir.is_dir())

    def test_status_readonly_never_creates_host_id(self):
        views = m.project_views(self.cfg)
        self.assertEqual(views[0].status, 'Нужна инициализация')
        self.assertFalse((self.config_dir / 'host-id').exists())
        self.assertFalse(self.config_dir.exists())

    def test_local_conflict_report(self):
        (self.proj / 'a.conflict1.txt').write_text('x')
        views = m.project_views(self.cfg)
        self.assertEqual(views[0].conflict_count, 1)
        self.assertFalse(self.config_dir.exists())

    def test_auto_name_is_ascii_and_nonempty(self):
        self.assertEqual(m.proposed_project_name('/tmp/Русский'), 'Project')
        self.assertEqual(m.proposed_project_name('/tmp/My Project'), 'My-Project')

    def test_commands_preserve_v051_contract(self):
        self.assertEqual(m.command_args('run', project='Example', jobs=2),
                         ['run', '--project', 'Example', '--jobs', '2'])
        self.assertEqual(m.command_args('preview', project='Example'),
                         ['run', '--project', 'Example', '--jobs', '1', '--dry-run'])
        self.assertEqual(m.command_args('doctor-online'), ['connection-check'])
        self.assertEqual(m.command_args('schedule-install', minutes=10),
                         ['schedule', 'install', '--minutes', '10'])
        self.assertEqual(m.command_args('history-online', project='Example'),
                         ['history', '--project', 'Example', '--online'])

    def test_destructive_init_needs_source_and_backup_ack(self):
        with self.assertRaises(m.UIError):
            m.command_args('init-apply', project='Example', source='local')
        with self.assertRaises(m.UIError):
            m.command_args('init-apply', project='all', source='local', acknowledged=True)
        self.assertEqual(m.command_args('init-apply', project='Example', source='remote', acknowledged=True),
                         ['init', '--project', 'Example', '--source', 'remote', '--apply'])

    def test_lock_test_needs_confirmation(self):
        with self.assertRaises(m.UIError):
            m.command_args('lock-test', project='Example')
        self.assertEqual(m.command_args('lock-test', project='Example', acknowledged=True),
                         ['check', '--project', 'Example', '--lock-test'])

    def test_invalid_untrusted_command_rejected(self):
        with self.assertRaises(m.UIError):
            m.command_args('delete-everything')
        with self.assertRaises(m.UIError):
            m.command_args('run', jobs=99)
        with self.assertRaises(m.UIError):
            m.command_args('schedule-install', minutes=2)

    def test_apply_migration_requires_ack(self):
        with self.assertRaises(m.UIError):
            m.command_args('rebaseline', project='Example', apply=True, source='remote')
        self.assertEqual(m.command_args('rebaseline', project='Example', apply=True,
                                        source='remote', acknowledged=True),
                         ['rebaseline', '--project', 'Example', '--source', 'remote', '--apply', '--ack-backup'])

    def test_config_path_override_does_not_leak_credentials(self):
        cfg, _ = m.save_settings(self.cfg, None)
        raw = core.CONFIG.read_text()
        self.assertNotIn('password', raw.lower())
        self.assertNotIn('https://', raw.lower())


if __name__ == '__main__':
    unittest.main()
