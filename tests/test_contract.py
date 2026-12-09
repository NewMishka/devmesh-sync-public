"""Contract tests for security properties, written against external observable behavior.
No real Keenetic, no real rclone; tests do not purport to verify transport engine.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / 'codex_sync.py'
spec = importlib.util.spec_from_file_location('codex_sync', SRC)
cs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cs)


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.patches = [patch.object(cs, 'APP_DIR', self.root / 'private'),
                        patch.object(cs, 'CONFIG', self.root / 'private/config.json')]
        for p in self.patches:
            p.start(); self.addCleanup(p.stop)
        self.cfg = {'version': 3, 'remote_root': 'keenetic:Codex-Projects',
                    'projects': [{'name':'alpha','local': str(self.root/'local-alpha')},
                                 {'name':'beta','local': str(self.root/'local-beta')}]}


class ConfigurationContracts(Base):
    def test_accept_two_independent_projects(self):
        self.assertEqual(cs.safe_config(self.cfg), self.cfg)

    def test_path_traversal_not_allowed_in_remote(self):
        self.cfg['remote_root'] = 'keenetic:../secret'
        with self.assertRaises(cs.SyncError): cs.safe_config(self.cfg)

    def test_duplicate_project_name_case_insensitive(self):
        self.cfg['projects'][1]['name'] = 'ALPHA'
        with self.assertRaises(cs.SyncError): cs.safe_config(self.cfg)

    def test_nested_local_paths_rejected(self):
        self.cfg['projects'][1]['local'] = str(self.root / 'local-alpha' / 'other')
        with self.assertRaises(cs.SyncError): cs.safe_config(self.cfg)

    def test_sync_home_is_rejected(self):
        self.cfg['projects'][0]['local'] = str(Path.home())
        with self.assertRaises(cs.SyncError): cs.safe_config(self.cfg)

    def test_state_is_isolated_per_project(self):
        a = cs.project_state(self.cfg, self.cfg['projects'][0])[2]
        b = cs.project_state(self.cfg, self.cfg['projects'][1])[2]
        self.assertNotEqual(a, b)

    def test_state_is_isolated_per_local_path(self):
        p = self.cfg['projects'][0].copy()
        before = cs.project_state(self.cfg, p)[2]
        p['local'] = str(self.root / 'third')
        after = cs.project_state(self.cfg, p)[2]
        self.assertNotEqual(before, after)

    def test_legacy_v2_rejected_without_loss(self):
        with self.assertRaises(cs.SyncError): cs.safe_config({'local_dir': '~/Codex-Projects','remote_dir':'keenetic:Codex-Projects'})

    def test_setup_persist_has_no_password(self):
        cs.atomic_json(cs.CONFIG, self.cfg)
        raw = cs.CONFIG.read_text()
        self.assertEqual(cs.load_config(), self.cfg)
        self.assertNotIn('password', raw.lower())

    def test_remote_url_escaped_without_double_slash(self):
        self.assertEqual(cs.build_remote_url('https://example.com/webdav/', 'keenetic:Codex-Projects/alpha'),
                         'https://example.com/webdav/Codex-Projects/alpha/')

    def test_project_paths_not_nested_versions(self):
        p = self.cfg['projects'][0]
        with patch.object(cs, 'get_host_id', return_value='host1'):
            args = cs.make_bisync_args(self.cfg, p)
        self.assertEqual(args[0], 'bisync')
        self.assertIn('--workdir', args)
        self.assertEqual(args[args.index('--backup-dir2')+1], 'keenetic:Codex-Projects/_Versions/alpha/host1')
        self.assertNotIn('--force', args)
        self.assertNotIn('--ignore-errors', args)

    def test_second_project_backup_not_same(self):
        with patch.object(cs, 'get_host_id', return_value='host1'):
            a = cs.make_bisync_args(self.cfg, self.cfg['projects'][0])
            b = cs.make_bisync_args(self.cfg, self.cfg['projects'][1])
        self.assertNotEqual(a[a.index('--backup-dir2')+1], b[b.index('--backup-dir2')+1])
        self.assertNotEqual(a[a.index('--workdir')+1], b[b.index('--workdir')+1])

    def test_filter_excludes_git_and_venv_and_secrets(self):
        raw = cs.FILTERS.read_text()
        for name in ('.git', 'node_modules', '.venv', '.env', '.codex-sync.lock', 'id_rsa'):
            self.assertIn(name, raw)

    def test_no_auto_schedule_before_baselines(self):
        with patch.object(cs, 'load_config', return_value=self.cfg):
            with self.assertRaisesRegex(cs.SyncError, 'инициализируйте'):
                cs.schedule_install(10)


class InitAndRunContracts(Base):
    def test_preview_does_not_call_webdav_or_rclone(self):
        with patch.object(cs, 'prepare_dav', side_effect=AssertionError('network access')):
            with patch.object(cs, 'rclone', side_effect=AssertionError('rclone invoked')):
                cs.sync_one(self.cfg, self.cfg['projects'][0], 'init', source='local', apply=False)

    def test_both_nonempty_abort_before_bisync(self):
        p=self.cfg['projects'][0]
        (self.root/'local-alpha').mkdir()
        (self.root/'local-alpha'/'a.py').write_text('x')
        class Lock:
            def __enter__(self): return None
            def __exit__(self, *e): return False
        with patch.object(cs, 'prepare_dav', return_value=(object(), 'https://host/webdav/')):
            with patch.object(cs, 'conditional_capabilities'):
                with patch.object(cs, 'remote_lock', return_value=Lock()):
                    with patch.object(cs, 'ensure_manifest'):
                        with patch.object(cs, 'fetch_ready', return_value=None):
                          with patch.object(cs, 'rclone') as rcl:
                            with patch.object(cs, 'has_files_remote', return_value=True):
                                with self.assertRaisesRegex(cs.SyncError, 'Обе стороны'):
                                    cs.sync_one(self.cfg, p, 'init', source='local', apply=True)
                            self.assertFalse(any(x.args and x.args[0]=='bisync' for x in rcl.call_args_list))

    def test_missing_local_on_run_fails_closed(self):
        proj = self.cfg['projects'][0]
        state = cs.project_state(self.cfg, proj)[2]
        state.mkdir(parents=True)
        (state/'initialized.json').write_text('{}')
        with self.assertRaisesRegex(cs.SyncError, 'пропала'):
            cs.sync_one(self.cfg, proj, 'run')

    def test_initial_source_local_and_remote_are_distinct(self):
        p=self.cfg['projects'][0]
        local=cs.make_bisync_args(self.cfg,p,initial=True,source='local')
        remote=cs.make_bisync_args(self.cfg,p,initial=True,source='remote')
        self.assertEqual(local[local.index('--resync-mode')+1], 'path1')
        self.assertEqual(remote[remote.index('--resync-mode')+1], 'path2')

    def test_run_does_not_use_resync(self):
        args = cs.make_bisync_args(self.cfg, self.cfg['projects'][0])
        self.assertNotIn('--resync', args)
        self.assertNotIn('--resync-mode', args)

    def test_invalid_missing_marker_halts(self):
        p=self.cfg['projects'][0]
        local, remote, state=cs.project_state(self.cfg,p)
        local.mkdir(parents=True)
        state.mkdir(parents=True)
        cs.atomic_json(state/'initialized.json', {'local':str(local),'remote':remote,'host':cs.get_host_id(), 'filters_sha256':cs.filter_digest()})
        class Lock:
            def __enter__(self): return None
            def __exit__(self,*e):return False
        with patch.object(cs, 'prepare_dav', return_value=(object(),'https://host/webdav/')):
            with patch.object(cs, 'remote_list', return_value=['RCLONE_TEST']):
                with patch.object(cs, 'conditional_capabilities'):
                    with patch.object(cs, 'remote_lock', return_value=Lock()):
                        with patch.object(cs, 'ensure_manifest'):
                            with self.assertRaisesRegex(cs.SyncError,'маркер'):
                                cs.sync_one(self.cfg,p,'run')


class WebdavProtocolContracts(Base):
    def setUp(self):
        super().setUp()
        self.contents = {}
        self.ignore_conditions = False
        self.next_num = 1

    def fake_request(self, method, url, *, content=None, headers=None):
        headers=headers or {}
        record=self.contents.get(url)
        if method == 'PUT':
            if not self.ignore_conditions and headers.get('If-None-Match')=='*' and record is not None:
                return 412,b'',None
            if not self.ignore_conditions and headers.get('If-Match') and (record is None or headers['If-Match']!=record[1]):
                return 412,b'',None
            self.next_num+=1
            self.contents[url]=(content, f'"v{self.next_num}"')
            return (201 if record is None else 204),b'',self.contents[url][1]
        if method == 'GET':
            if record is None: return 404,b'',None
            return 200,*record
        if method == 'DELETE':
            if record is None: return 404,b'',None
            if not self.ignore_conditions and headers.get('If-Match')!=record[1]:
                return 412,b'',None
            del self.contents[url]
            return 204,b'',None
        raise AssertionError(method)

    def test_probe_is_non_destructive_of_any_real_lock(self):
        self.contents['https://host/project/.codex-sync.lock']=(b'owner-elsewhere','"old"')
        dav=object()
        with patch.object(cs.HttpDav,'request',self.fake_request):
            cs.conditional_capabilities(cs.HttpDav(('x','y')), 'https://host/project/')
        self.assertEqual(self.contents['https://host/project/.codex-sync.lock'][0], b'owner-elsewhere')
        self.assertEqual(len(self.contents),1)

    def test_probe_rejects_server_ignoring_if_none_match(self):
        self.ignore_conditions=True
        with patch.object(cs.HttpDav, 'request', self.fake_request):
            with self.assertRaises(cs.SyncError):
                cs.conditional_capabilities(cs.HttpDav(('x','y')),'https://host/project/')

    def test_probe_rejects_server_ignoring_if_match(self):
        self.ignore_conditions=True
        # The overwrite check detects this before the delete check.
        with patch.object(cs.HttpDav, 'request', self.fake_request):
            with self.assertRaisesRegex(cs.SyncError,'перезаписи'):
                cs.conditional_capabilities(cs.HttpDav(('x','y')),'https://host/project/')

    def test_second_client_cannot_take_locked_project(self):
        with patch.object(cs.HttpDav, 'request', self.fake_request):
            dav=cs.HttpDav(('user','password'))
            with cs.remote_lock(dav,'https://host/project/'):
                with self.assertRaisesRegex(cs.SyncError,'заблокирован'):
                    with cs.remote_lock(dav,'https://host/project/'):
                        pass
        self.assertEqual(self.contents,{})

    def test_different_project_can_lock_at_same_time(self):
        with patch.object(cs.HttpDav, 'request', self.fake_request):
            dav=cs.HttpDav(('user','password'))
            with cs.remote_lock(dav,'https://host/project1/'):
                with cs.remote_lock(dav,'https://host/project2/'):
                    self.assertEqual(len(self.contents),2)
        self.assertEqual(self.contents,{})

    def test_stale_lock_not_stolen(self):
        self.contents['https://host/project/.codex-sync.lock']=(b'old', '"v10"')
        with patch.object(cs.HttpDav, 'request', self.fake_request):
            with self.assertRaises(cs.SyncError):
                with cs.remote_lock(cs.HttpDav(('x','y')),'https://host/project/'):
                    pass
        self.assertEqual(self.contents['https://host/project/.codex-sync.lock'][0],b'old')

    def test_lost_ownership_fails_and_does_not_delete_others(self):
        with patch.object(cs.HttpDav, 'request', self.fake_request):
            with self.assertRaisesRegex(cs.SyncError,'изменилась'):
                with cs.remote_lock(cs.HttpDav(('x','y')),'https://host/project/'):
                    self.contents['https://host/project/.codex-sync.lock']=(b'new-owner','"v99"')
        self.assertEqual(self.contents['https://host/project/.codex-sync.lock'][0],b'new-owner')


class CliBlackBox(unittest.TestCase):
    def test_cli_help_is_useful_and_exits_success(self):
        p = subprocess.run([sys.executable,str(SRC),'--help'],capture_output=True,text=True)
        self.assertEqual(p.returncode,0)
        for required in ('setup','status','add','schedule','run'):
            self.assertIn(required,p.stdout)

    def test_missing_configuration_fails_nonzero(self):
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.run([sys.executable,str(SRC),'status'],capture_output=True,text=True,
                               env={**os.environ,'CODEX_SYNC_HOME':d})
            self.assertNotEqual(p.returncode,0)
            self.assertIn('Настройка отсутствует',p.stderr)


if __name__ == '__main__': unittest.main(verbosity=2)
