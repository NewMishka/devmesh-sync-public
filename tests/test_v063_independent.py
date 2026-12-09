"""Independent contract tests: exercise public sync_one/discovery against in-memory WebDAV.
No physical router or real rclone is involved; boundary is explicitly mocked.
"""
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from contextlib import redirect_stdout

import codex_sync as app
import gui_model as gui


class MemoryDav:
    def __init__(self):
        self.items = {}
        self.guard = threading.RLock()
        self.seq = 0

    def request(self, method, url, *, content=None, headers=None):
        with self.guard:
            headers = headers or {}
            old = self.items.get(url)
            if method == 'GET':
                return (200, old[0], old[1]) if old else (404, b'', None)
            if method == 'PUT':
                if old and headers.get('If-None-Match') == '*':
                    return 412, b'', old[1]
                if headers.get('If-Match') and (not old or headers['If-Match'] != old[1]):
                    return 412, b'', None
                self.seq += 1
                etag = f'"{self.seq}"'
                self.items[url] = (content, etag)
                return (204 if old else 201), b'', etag
            if method == 'DELETE':
                if not old:
                    return 404, b'', None
                if headers.get('If-Match') != old[1]:
                    return 412, b'', None
                del self.items[url]
                return 204, b'', None
            raise AssertionError(method)


class Contract063(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.local = self.base / 'MyApp'
        self.local.mkdir()
        (self.local / 'main.py').write_text('print("hello")')
        self.cfg = {'version': 3, 'remote_root': 'keenetic:Codex-Projects',
                    'projects': [{'name': 'MyApp', 'local': str(self.local)}]}
        self.dav = MemoryDav()
        self.url = 'https://test.invalid/webdav/'
        self.project_url = self.url + 'Codex-Projects/MyApp/'
        self.ready_url = self.url + 'Codex-Projects/_Ready/MyApp.json'
        self.marker_remote = False
        self.transfer_fail = False
        self.verify_fail = False
        self.commands = []
        self.remote_projects = ['MyApp/']
        for attr, value in [('APP_DIR', self.base / 'internal'),
                            ('CONFIG', self.base / 'internal' / 'config.json')]:
            p = patch.object(app, attr, value)
            p.start(); self.addCleanup(p.stop)

    def rclone(self, *args, **kw):
        self.commands.append(args)
        if args[0] == 'lsf' and '--dirs-only' in args:
            return SimpleNamespace(stdout='\n'.join(self.remote_projects) + '\n')
        if args[0] == 'lsf' and '--files-only' in args:
            return SimpleNamespace(stdout=('RCLONE_TEST\n' if self.marker_remote else ''))
        if args[0] == 'lsf':
            return SimpleNamespace(stdout=('RCLONE_TEST\n' if self.marker_remote else ''))
        if args[0] in ('mkdir', 'copyto'):
            if args[0] == 'copyto':
                self.marker_remote = True
            return SimpleNamespace(stdout='')
        if args[0] == 'cat':
            url = self.url + args[1].split(':', 1)[1]
            old = self.dav.items.get(url)
            if not old:
                raise app.SyncError('not found')
            return SimpleNamespace(stdout=old[0].decode())
        if args[0] == 'bisync':
            if '--dry-run' not in args and self.transfer_fail:
                raise app.SyncError('deliberate transfer failure')
            if '--dry-run' not in args:
                wd = Path(args[args.index('--workdir')+1]); wd.mkdir(parents=True, exist_ok=True)
                (wd/'stub.path1.lst').write_text('')
                (wd/'stub.path2.lst').write_text('')
            return SimpleNamespace(stdout='')
        if args[0] == 'check':
            if self.verify_fail:
                raise app.SyncError('verification failed')
            return SimpleNamespace(stdout='')
        raise AssertionError(args)

    def patches(self):
        return patch.object(app, 'prepare_dav', return_value=(self.dav, self.url)),\
               patch.object(app, 'conditional_capabilities', return_value=None),\
               patch.object(app, 'validate_remote_names', return_value=0),\
               patch.object(app, 'rclone', side_effect=self.rclone)

    def initialize(self):
        with self.patches()[0], self.patches()[1], self.patches()[2], self.patches()[3]:
            with redirect_stdout(io.StringIO()):
                app.sync_one(self.cfg, self.cfg['projects'][0], 'init', source='local', apply=True)

    def discover(self):
        other = {'version':3, 'remote_root':self.cfg['remote_root'],
                 'projects':[{'name':'Different', 'local':str(self.base/'Different')}]}
        with patch.object(app, 'remote_details', return_value=({}, self.url)),\
             patch.object(app, 'rclone', side_effect=self.rclone):
            return app.discover_remote_projects(other)

    def test_failed_first_transfer_never_publishes_ready(self):
        self.transfer_fail = True
        with self.assertRaisesRegex(app.SyncError, 'deliberate transfer failure'):
            self.initialize()
        self.assertNotIn(self.ready_url, self.dav.items)
        self.assertEqual(self.discover(), [])
        self.assertTrue((self.project_url + app.MANIFEST) in self.dav.items)
        self.assertFalse((app.project_state(self.cfg, self.cfg['projects'][0])[2] / 'initialized.json').exists())

    def test_verification_failure_never_publishes_ready(self):
        self.verify_fail = True
        with self.assertRaisesRegex(app.SyncError, 'verification failed'):
            self.initialize()
        self.assertNotIn(self.ready_url, self.dav.items)
        self.assertEqual(self.discover(), [])

    def test_success_publish_only_after_check_then_discover(self):
        self.initialize()
        self.assertIn(self.ready_url, self.dav.items)
        kinds = [x[0] for x in self.commands]
        self.assertLess(kinds.index('bisync'), kinds.index('check'))
        self.assertIn('--download', next(x for x in self.commands if x[0] == 'check'))
        self.assertEqual(self.discover(), ['MyApp'])
        status = app.local_baseline_status(*app.project_state(self.cfg, self.cfg['projects'][0]))
        self.assertEqual(status, 'Локальная база корректна; WebDAV не проверен')

    def test_false_ready_generation_or_digest_cannot_be_discovered(self):
        self.initialize()
        good, etag = self.dav.items[self.ready_url]
        for change in ({'generation': 'bad'}, {'manifest_sha256': 'f'*64}, {'project':'Another'}):
            payload = json.loads(good)
            payload.update(change)
            self.dav.items[self.ready_url] = json.dumps(payload).encode(), etag
            self.assertEqual(self.discover(), [])
        self.dav.items[self.ready_url] = good, etag
        self.assertEqual(self.discover(), ['MyApp'])

    def test_empty_directories_are_requested_in_both_modes(self):
        for initial in (False, True):
            args = app.make_bisync_args(self.cfg, self.cfg['projects'][0], initial=initial)
            self.assertIn('--create-empty-src-dirs', args)
            self.assertNotIn('--remove-empty-dirs', args)

    def test_corrupt_local_status_is_never_ready_cli_or_gui(self):
        local, remote, state = app.project_state(self.cfg, self.cfg['projects'][0])
        state.mkdir(parents=True)
        (state/'initialized.json').write_text('{garbled json')
        with redirect_stdout(io.StringIO()) as out:
            app.show_status(self.cfg)
        self.assertIn('Повреждена локальная база', out.getvalue())
        self.assertEqual(gui._local_state_status(local, remote, state), 'Повреждена локальная база')

    def test_old_baseline_requires_rebaseline_not_silent(self):
        local, remote, state = app.project_state(self.cfg, self.cfg['projects'][0])
        (local / app.MARKER).write_text('test')
        app.atomic_json(state / 'initialized.json', {'local':str(local), 'remote':remote,
              'host':app.get_host_id(), 'filters_sha256':app.filter_digest()})
        self.assertIn('rebaseline', app.local_baseline_status(local, remote, state))
        with self.assertRaisesRegex(app.SyncError, 'rebaseline'):
            with redirect_stdout(io.StringIO()):
                app.sync_one(self.cfg, self.cfg['projects'][0], 'run')

    def test_legacy_publish_requires_backup_ack(self):
        with self.assertRaisesRegex(app.SyncError, '--ack-backup'):
            app.publish_legacy_project(self.cfg, self.cfg['projects'][0], apply=True)

    def test_7_devices_can_have_different_local_paths(self):
        for i in range(7):
            cfg = {'version':3, 'remote_root':'keenetic:Codex-Projects',
                   'projects':[{'name':'MyApp', 'local':str(self.base / ('host'+str(i)))}]}
            self.assertEqual(app.safe_config(cfg), cfg)

    def test_separate_projects_have_independent_lock_urls(self):
        a = self.project_url
        b = self.url + 'Codex-Projects/ClaudeTool/'
        with app.remote_lock(self.dav, a):
            with app.remote_lock(self.dav, b):
                with self.assertRaisesRegex(app.SyncError, 'заблокирован'):
                    with app.remote_lock(self.dav, a):
                        pass
        self.assertNotIn(a + app.LOCK, self.dav.items)
        self.assertNotIn(b + app.LOCK, self.dav.items)

    def test_ready_refresh_is_conditional_after_filter_migration(self):
        self.initialize()
        old, old_etag = self.dav.items[self.ready_url]
        invalid = {**json.loads(old), 'manifest_sha256': 'f' * 64}
        self.dav.items[self.ready_url] = (json.dumps(invalid).encode(), old_etag)
        with patch.object(app, 'rclone', side_effect=self.rclone):
            with self.assertRaisesRegex(app.SyncError, 'другие настройки'):
                app.publish_ready(self.dav, self.url, self.cfg, 'MyApp')
            app.publish_ready(self.dav, self.url, self.cfg, 'MyApp', refresh=True)
        new, etag = self.dav.items[self.ready_url]
        self.assertNotEqual(etag, old_etag)
        self.assertTrue(app.ready_is_valid(new, 'MyApp'))

    def test_directory_mismatch_blocks_publication_even_when_file_check_passes(self):
        def fake_rclone(*parts, **opts):
            if parts[0] == 'check':
                return SimpleNamespace(stdout='')
            if parts[:3] == ('lsf', '--dirs-only', '--recursive'):
                return SimpleNamespace(stdout='docs/\n' if str(parts[-1]) == str(self.local) else 'docs/\nempty-on-ssd/\n')
            raise AssertionError(parts)
        with patch.object(app, 'rclone', side_effect=fake_rclone):
            with self.assertRaisesRegex(app.SyncError, 'пустые каталоги'):
                app.verify_copied_files(self.local, app.project_remote(self.cfg, self.cfg['projects'][0]))

    def test_gui_mapping_publish_legacy_requires_backup_ack(self):
        with self.assertRaises(gui.UIError):
            gui.command_args('publish-legacy', project='MyApp', apply=True, acknowledged=False)
        self.assertEqual(gui.command_args('publish-legacy', project='MyApp', apply=True, acknowledged=True),
            ['publish-legacy', '--project', 'MyApp', '--apply', '--ack-backup'])

    def test_claude_and_gemini_projects_detected(self):
        with patch.object(app, 'HOME', self.base):
            root = self.base/'Projects'; root.mkdir()
            claude = root/'ClaudeProject'; claude.mkdir()
            (claude/'CLAUDE.md').write_text('safe instructions')
            gem = root/'GeminiProject'; gem.mkdir()
            (gem/'GEMINI.md').write_text('safe instructions')
            found = app.discover_candidates()
            # Short (8.3) and long paths may refer to the same directory on
            # Windows. Compare actual filesystem identity, not spelling.
            self.assertTrue(any(Path(item).samefile(claude) for item in found))
            self.assertTrue(any(Path(item).samefile(gem) for item in found))

if __name__ == '__main__':
    unittest.main(verbosity=2)
