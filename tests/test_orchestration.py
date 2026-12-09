"""Orchestration tests: assert only successful completion advances state.
The bisync engine itself is not mocked as a file copier; this is a control-plane test.
"""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('codex_sync_orch', Path(__file__).resolve().parents[1]/'codex_sync.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class DummyLock:
    def __enter__(self):return self
    def __exit__(self,*args):return False

class Orchestration(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.dir=Path(self.tmp.name)
        self.patch=patch.object(m,'APP_DIR',self.dir/'state')
        self.patch.start();self.addCleanup(self.patch.stop)
        self.cfg={'version':3,'remote_root':'keenetic:Codex-Projects',
                  'projects':[{'name':'one','local':str(self.dir/'project1')},
                              {'name':'two','local':str(self.dir/'project2')}]}
        self.calls=[]
    def fake_rclone(self,*args,**kw):
        self.calls.append(args)
    def run_init(self, proj, fail_bisync=False, source='local'):
        def rclone(*a,**kw):
            self.calls.append(a)
            if fail_bisync and a and a[0]=='bisync' and '--dry-run' not in a:
                raise m.SyncError('rclone failed 10')
        with patch.object(m,'rclone',side_effect=rclone),\
             patch.object(m,'prepare_dav',return_value=(None,'https://localhost/webdav/')),\
             patch.object(m,'conditional_capabilities'),\
             patch.object(m,'remote_lock',return_value=DummyLock()),\
             patch.object(m,'ensure_manifest'),\
             patch.object(m,'has_files_remote',return_value=(source=='remote')),\
             patch.object(m,'remote_list',return_value=[]),\
             patch.object(m,'fetch_ready',return_value=None),\
             patch.object(m,'publish_ready'),\
             patch.object(m,'verify_copied_files'):
            m.sync_one(self.cfg,proj,'init',source=source,apply=True)
    def test_successful_initialization_records_state(self):
        proj=self.cfg['projects'][0]
        self.run_init(proj)
        state=m.project_state(self.cfg,proj)[2]
        self.assertTrue((state/'initialized.json').exists())
        runs=[a for a in self.calls if a[0]=='bisync']
        self.assertEqual(len(runs),2)
        self.assertIn('--dry-run',runs[0])
        self.assertNotIn('--dry-run',runs[1])
    def test_failed_bisync_must_not_record_success(self):
        proj=self.cfg['projects'][0]
        with self.assertRaises(m.SyncError):self.run_init(proj,fail_bisync=True)
        state=m.project_state(self.cfg,proj)[2]
        self.assertFalse((state/'initialized.json').exists())
    def test_two_projects_use_distinct_remote_and_workdir(self):
        self.run_init(self.cfg['projects'][0]);self.run_init(self.cfg['projects'][1])
        runs=[a for a in self.calls if a[0]=='bisync' and '--dry-run' not in a]
        self.assertEqual(len(runs),2)
        self.assertNotEqual(runs[0][2],runs[1][2])
        self.assertNotEqual(runs[0][runs[0].index('--workdir')+1],runs[1][runs[1].index('--workdir')+1])
    def test_remote_source_uses_path2(self):
        self.run_init(self.cfg['projects'][0],source='remote')
        actual=[a for a in self.calls if a[0]=='bisync' and '--dry-run' not in a][0]
        self.assertEqual(actual[actual.index('--resync-mode')+1],'path2')
    def test_second_initialization_is_refused_without_resync(self):
        p=self.cfg['projects'][0]
        self.run_init(p);self.calls.clear()
        with self.assertRaisesRegex(m.SyncError,'уже инициализирован'):
            self.run_init(p)
        self.assertFalse(any(a[0]=='bisync' for a in self.calls))

if __name__=='__main__':unittest.main()
