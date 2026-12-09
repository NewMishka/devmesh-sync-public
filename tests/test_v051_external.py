"""Independent black-box-style regression tests; no imports from prior test modules.

No physical Keenetic/Windows or real rclone. HTTP semantics are tested separately
by the isolated TLS integration tests, while these tests assert failure boundaries.
"""
from __future__ import annotations
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
import importlib.util
import json
import os
import subprocess
import sys
import time

SRC = Path(__file__).resolve().parents[1] / 'codex_sync.py'
spec = importlib.util.spec_from_file_location('independent_release_v051', SRC)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class PathSecurity(TestCase):
    def test_remote_parent_case_conflict(self):
        with mock.patch.object(m, 'remote_list', return_value=['Src/main.py','src/other.py']):
            with self.assertRaises(m.SyncError): m.validate_remote_names('keenetic:Projects/x')

    def test_remote_case_conflict_three_levels(self):
        with mock.patch.object(m, 'remote_list', return_value=['Lib/X/a.py','Lib/x/b.py']):
            with self.assertRaises(m.SyncError): m.validate_remote_names('keenetic:Projects/x')

    def test_remote_distinct_names_work(self):
        with mock.patch.object(m, 'remote_list', return_value=['Src/a.py','Src/b.py','test/a.py']):
            self.assertEqual(m.validate_remote_names('keenetic:Projects/x'),3)

    def test_reserved_unicode_ports(self):
        for name in ['COM¹','COM².txt','COM³', 'LPT¹.json','LPT²','LPT³.xyz']:
            with self.subTest(name=name): self.assertFalse(m.windows_portable_component(name))

    def test_regular_cyrillic_filenames_accepted(self):
        self.assertTrue(m.windows_portable_component('Код_данные_1.py'))

    def test_secrets_rules_expanded(self):
        data=(SRC.parent/'filters.txt').read_text('utf-8')
        for item in ['.ssh/**','.aws/**','id_ed25519','id_ecdsa','.pypirc','.npmrc','*.p12','*.pfx']:
            self.assertIn(item,data)

    def test_original_rules_preserved(self):
        old=(SRC.parent/'filters_v05_legacy.txt').read_text('utf-8')
        new=(SRC.parent/'filters.txt').read_text('utf-8')
        self.assertTrue(new.startswith(old))
        self.assertEqual(m.LEGACY_V05_FILTER_SHA256, __import__('hashlib').sha256(old.encode()).hexdigest())

class ReadOnlyAndLimits(TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.target=self.root/'fake-project'; self.target.mkdir()
        self.cfg={'version':3,'remote_root':'keenetic:Projects',
                  'projects':[{'name':'demo', 'local':str(self.target)}]}

    def test_doctor_cannot_create_host_id(self):
        with mock.patch.object(m,'APP_DIR',self.root/'state'):
            m.doctor(self.cfg)
            self.assertFalse((self.root/'state').exists())

    def test_status_cannot_create_host_id(self):
        with mock.patch.object(m,'APP_DIR',self.root/'state'):
            m.show_status(self.cfg)
            self.assertFalse((self.root/'state').exists())

    def test_doctor_uses_existing_host_id_without_writes(self):
        state=self.root/'state';state.mkdir(); (state/'host-id').write_text('box-123')
        before={p.name:p.read_bytes() for p in state.iterdir()}
        with mock.patch.object(m,'APP_DIR',state): m.doctor(self.cfg)
        self.assertEqual(before,{p.name:p.read_bytes() for p in state.iterdir()})

    def test_bisync_timeout_non_null_and_validated(self):
        self.assertEqual(m.process_timeout(['rclone','bisync']),240*60)
        for raw in ['0','99999','abc']:
            with mock.patch.dict(os.environ,{'CODEX_SYNC_BISYNC_TIMEOUT_MINUTES':raw}):
                with self.assertRaises(m.SyncError):m.process_timeout(['rclone','bisync'])

    def test_subprocess_timeout_kills_sleep(self):
        started=time.monotonic()
        with mock.patch.object(m,'process_timeout',return_value=.2):
            with self.assertRaisesRegex(m.SyncError,'Превышен'):
                m.run_process([sys.executable,'-c','import time; time.sleep(4)'])
        self.assertLess(time.monotonic()-started,3)

    def test_remote_path_traversal_refused(self):
        with self.assertRaises(m.SyncError):
            m.build_remote_url('https://router/webdav/','keenetic:Project/../escape')

class FakeDav:
    def __init__(self, initial):
        self.body=json.dumps(initial).encode()
        self.etag='"v1"'
        self.calls=[]
        self.fail_ifmatch=False
    def request(self, method, url, *, content=None, headers=None):
        self.calls.append((method,headers or {}))
        if method=='GET': return 200,self.body,self.etag
        if method=='PUT':
            if self.fail_ifmatch or (headers or {}).get('If-Match')!=self.etag:
                return 412,b'',None
            self.body=content; self.etag='"v2"'
            return 204,b'',self.etag
        raise AssertionError(method)

class MigrationChecks(TestCase):
    def setUp(self):
        self.t=TemporaryDirectory();self.addCleanup(self.t.cleanup)
        self.root=Path(self.t.name)
        self.app=self.root/'app'
        self.local=self.root/'src';self.local.mkdir()
        (self.local/m.MARKER).write_text('check')
        self.project={'name':'demo','local':str(self.local)}
        self.cfg={'version':3,'remote_root':'keenetic:Projects', 'projects':[self.project]}
        self.patch=mock.patch.object(m,'APP_DIR',self.app);self.patch.start();self.addCleanup(self.patch.stop)
        self.state=m.project_state(self.cfg,self.project)[2]
        m.atomic_json(self.state/'initialized.json',{'local':str(self.local),'remote':'keenetic:Projects/demo','host':m.get_host_id()})
        self.old_manifest={**m.manifest_expected('demo'),'filters_sha256':m.LEGACY_V05_FILTER_SHA256}
        self.dav=FakeDav(self.old_manifest)

    def guard(self):
        return [mock.patch.object(m,'prepare_dav',return_value=(self.dav,'https://host/webdav/')),
                mock.patch.object(m,'remote_list',return_value=[m.MARKER]),
                mock.patch.object(m,'conditional_capabilities',return_value=None),
                mock.patch.object(m,'remote_lock',return_value=nullcontext())]

    def test_migration_preview_never_contacts_router(self):
        with mock.patch.object(m,'prepare_dav',side_effect=AssertionError('network')):
            m.filters_upgrade(self.cfg,self.project)
        self.assertFalse((self.app/'migration-backups').exists())

    def test_migration_requires_independent_backup(self):
        with self.assertRaisesRegex(m.SyncError,'--ack-backup'):
            m.filters_upgrade(self.cfg,self.project,apply=True,ack_backup=False)

    def test_migration_changes_only_manifest(self):
        patches=self.guard()
        with patches[0],patches[1],patches[2],patches[3]:
            m.filters_upgrade(self.cfg,self.project,apply=True,ack_backup=True)
        self.assertEqual(json.loads(self.dav.body),m.manifest_expected('demo'))
        self.assertEqual(len([x for x in self.dav.calls if x[0]=='PUT']),1)
        self.assertEqual(self.dav.calls[-2][1],{'If-Match':'"v1"','Content-Type':'application/json'})
        self.assertTrue((self.app/'migration-backups/demo.json').exists())
        self.assertNotIn('filters_sha256',json.loads((self.state/'initialized.json').read_text()))

    def test_migration_refuses_unknown_prior_fingerprint(self):
        self.dav.body=json.dumps({**self.old_manifest,'filters_sha256':'unknown'}).encode()
        patches=self.guard()
        with patches[0],patches[1],patches[2],patches[3]:
            with self.assertRaisesRegex(m.SyncError,'Неизвестная версия'):
                m.filters_upgrade(self.cfg,self.project,apply=True,ack_backup=True)
        self.assertNotIn('PUT',[x[0] for x in self.dav.calls])

    def test_migration_rejects_conditional_put_failure(self):
        self.dav.fail_ifmatch=True
        patches=self.guard()
        with patches[0],patches[1],patches[2],patches[3]:
            with self.assertRaises(m.SyncError):
                m.filters_upgrade(self.cfg,self.project,apply=True,ack_backup=True)

    def test_run_refuses_old_state_after_manifest_upgrade(self):
        # End-to-end safety condition: old baseline may never run under new filters.
        self.dav.body=json.dumps(m.manifest_expected('demo')).encode()
        patches=self.guard()
        with patches[0],patches[1],patches[2],patches[3], \
             mock.patch.object(m,'rclone') as r:
            with self.assertRaisesRegex(m.SyncError,'rebaseline'):
                m.sync_one(self.cfg,self.project,'run')
        self.assertFalse(any(x.args and x.args[0]=='bisync' for x in r.call_args_list))

    def test_rebaseline_requires_backup(self):
        with self.assertRaisesRegex(m.SyncError,'--ack-backup'):
            m.rebaseline(self.cfg,self.project,source='remote',apply=True,ack_backup=False)

    def test_rebaseline_sequential_resync_then_mark_ready(self):
        self.dav.body=json.dumps(m.manifest_expected('demo')).encode()
        patches=self.guard()
        with patches[0],patches[1],patches[2],patches[3], mock.patch.object(m,'rclone') as r, \
             mock.patch.object(m, 'fetch_ready', return_value=b'legacy-published'), \
             mock.patch.object(m, 'revoke_ready'), \
             mock.patch.object(m, 'verify_copied_files'), \
             mock.patch.object(m, 'publish_ready'):
            m.rebaseline(self.cfg,self.project,source='remote',apply=True,ack_backup=True)
        calls=[x.args for x in r.call_args_list if x.args and x.args[0]=='bisync']
        self.assertEqual(len(calls),2)
        self.assertIn('--dry-run',calls[0]);self.assertIn('--resync',calls[1])
        self.assertEqual(calls[1][calls[1].index('--resync-mode')+1],'path2')
        self.assertEqual(json.loads((self.state/'initialized.json').read_text())['filters_sha256'],m.filter_digest())

if __name__=='__main__':
    import unittest
    unittest.main(verbosity=2)
