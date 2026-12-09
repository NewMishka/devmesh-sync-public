"""Independent v0.4 black-box and adversarial contract tests.

Tests are written against requirements (never use a fake sync engine to assert
successful real file transfer). HTTP interactions use existing TLS integration
suite. No WAN/physical router access.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / 'codex_sync.py'
spec = importlib.util.spec_from_file_location('sync_v04', SRC)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class CrossPlatformSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'project'
        self.path.mkdir()

    def test_regular_portable_project(self):
        (self.path / 'AGENTS.md').write_text('test')
        (self.path / 'readme').write_text('test')
        (self.path / 'src').mkdir()
        (self.path / 'src' / 'main.py').write_text('pass')
        self.assertEqual(m.validate_project_tree(self.path), 4)

    def test_windows_reserved_names(self):
        for filename in ('CON.txt','NUL','LPT1.log','COM9.ini','AUX'):
            with self.subTest(filename=filename):
                self.assertFalse(m.windows_portable_component(filename))

    def test_windows_invalid_characters_and_trailing_space(self):
        for filename in ('hello?.py','end.', 'end ', 'ab:cd', 'ab\\cd', 'ab|cd', 'a\tname'):
            with self.subTest(filename=filename):
                self.assertFalse(m.windows_portable_component(filename))

    def test_valid_non_ascii_name(self):
        self.assertTrue(m.windows_portable_component('Проект_надежный.py'))

    def test_case_collision_detected_on_linux(self):
        if os.path.normcase('A') == os.path.normcase('a'):
            self.skipTest('Requires a case-sensitive local filesystem; remote collision tested separately')
        (self.path / 'config.json').write_text('one')
        (self.path / 'Config.json').write_text('two')
        with self.assertRaisesRegex(m.SyncError, 'Конфликт регистра'):
            m.validate_project_tree(self.path)

    def test_symbolic_link_inside_source_rejected(self):
        target = self.path / 'file.py'
        target.write_text('pass')
        try:
            (self.path / 'link.py').symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('Symlinks not available')
        with self.assertRaisesRegex(m.SyncError, 'Символическая ссылка'):
            m.validate_project_tree(self.path)

    def test_ignored_vendor_directory_not_inspected(self):
        (self.path / 'node_modules').mkdir()
        (self.path / 'node_modules' / 'CON.txt').write_text('dependency')
        self.assertEqual(m.validate_project_tree(self.path), 0)

    def test_entry_limit_fails_closed(self):
        for n in range(6):
            (self.path / f'file{n}.txt').write_text('x')
        with self.assertRaisesRegex(m.SyncError, 'Слишком много'):
            m.validate_project_tree(self.path, max_entries=5)

    def test_remote_case_collision(self):
        with patch.object(m, 'remote_list', return_value=['main.py','Main.py']):
            with self.assertRaisesRegex(m.SyncError, 'регистр'):
                m.validate_remote_names('test:root')

    def test_remote_windows_illegal_filename(self):
        with patch.object(m, 'remote_list', return_value=['src/good.py','src/aux.txt']):
            with self.assertRaisesRegex(m.SyncError, 'Недопустимое'):
                m.validate_remote_names('test:root')

    def test_remote_list_contract_is_recursive(self):
        with patch.object(m, 'rclone', return_value=SimpleNamespace(stdout='src/main.py\nREADME.md\n')) as stub:
            self.assertEqual(m.remote_list('kee:test'), ['src/main.py','README.md'])
        self.assertEqual(stub.call_args.args[0:3], ('lsf','--recursive','kee:test'))

class LockLifecycle(unittest.TestCase):
    def setUp(self):
        self.entries = {}
        self.url='https://localhost/dav/project/' + m.LOCK
        self.fail_first_verification=False
        self.fail_delete=False
        self.reads=0
        self.calls=[]

    def request(self, method, url, *, content=None, headers=None):
        self.calls.append(method)
        assert url == self.url
        record=self.entries.get(url)
        if method=='PUT':
            if record is not None: return 412, b'', None
            self.entries[url] = content
            return 201,b'', '"ok"'
        if method=='GET':
            self.reads+=1
            if self.fail_first_verification and self.reads==1:
                return 503,b'',None
            if record is None: return 404,b'',None
            return 200,record,'"ok"'
        if method=='DELETE':
            if self.fail_delete:
                return 503,b'',None
            assert headers['If-Match']=='"ok"'
            del self.entries[url]
            return 204,b'',None
        raise AssertionError(method)

    def test_owner_verification_failure_cleans_new_lock(self):
        self.fail_first_verification=True
        with patch.object(m,'get_host_id',return_value='armA'):
            with self.assertRaisesRegex(m.SyncError,'не подтверждено'):
                with m.remote_lock(self,'https://localhost/dav/project/'):
                    self.fail('must not enter')
        self.assertEqual(self.entries,{})
        self.assertIn('DELETE',self.calls)

    def test_failed_release_is_not_reported_as_success(self):
        self.fail_delete=True
        with patch.object(m,'get_host_id',return_value='armA'):
            with self.assertRaisesRegex(m.SyncError,'снять блокировку'):
                with m.remote_lock(self,'https://localhost/dav/project/'):
                    pass
        self.assertIn(self.url,self.entries)

    def test_clean_release(self):
        with patch.object(m,'get_host_id',return_value='armA'):
            with m.remote_lock(self,'https://localhost/dav/project/'):
                self.assertIn(self.url,self.entries)
        self.assertEqual(self.entries,{})

class DoctorBlackBox(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.local=self.root/'source'
        self.local.mkdir()
        self.config_home=self.root/'state'
        self.config_home.mkdir()
        cfg={'version':3,'remote_root':'keenetic:Codex-Projects',
             'projects':[{'name':'alpha','local':str(self.local)}]}
        (self.config_home/'config.json').write_text(json.dumps(cfg))
        self.env={**os.environ,'CODEX_SYNC_HOME':str(self.config_home)}

    def call(self,*args):
        return subprocess.run([sys.executable,str(SRC),*args],text=True,capture_output=True,env=self.env)

    def test_offline_diagnostics_succeeds_without_rclone(self):
        (self.local/'README.md').write_text('safe')
        p=self.call('doctor')
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertIn('Проверка имён: OK',p.stdout)
        self.assertIn('Диагностика завершена',p.stdout)

    def test_offline_diagnostics_rejects_bad_file(self):
        (self.local/'AUX.js').write_text('unsafe')
        p=self.call('doctor')
        self.assertNotEqual(p.returncode,0)
        self.assertIn('не переносится',p.stderr)

    def test_selftest_from_unrelated_working_directory(self):
        if os.getenv('CKSYNC_SELFTEST_NESTED'):
            self.skipTest('avoid recursive testing of nested selftest command')
        p=subprocess.run([sys.executable,str(SRC),'selftest'], text=True, capture_output=True,
                         cwd=str(self.root), env={**self.env,'CKSYNC_SELFTEST_NESTED':'1'}, timeout=90)
        self.assertEqual(p.returncode, 0, p.stderr[-1200:])
        self.assertIn('OK',p.stderr)

    def test_missing_config_rejected(self):
        (self.config_home/'config.json').unlink()
        p=self.call('doctor')
        self.assertNotEqual(p.returncode,0)
        self.assertIn('Настройка отсутствует',p.stderr)

    def test_remote_environment_override_rejected(self):
        cfg={'version':3,'remote_root':'keenetic:Codex-Projects',
             'projects':[{'name':'alpha','local':str(self.local)}]}
        entry={'type':'webdav','url':'https://keenetic.example/webdav/',
               'vendor':'other','user':'sync','pass':'obscured'}
        with patch.object(m,'ensure_rclone'):
            with patch.object(m,'rclone',return_value=SimpleNamespace(stdout=json.dumps({'keenetic':entry}))):
                with patch.dict(os.environ,{'RCLONE_CONFIG_KEENETIC_URL':'https://other.example/dav/'}):
                    with self.assertRaisesRegex(m.SyncError,'Переопределения'):
                        m.remote_details(cfg)

if __name__=='__main__': unittest.main()
