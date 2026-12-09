"""Unmodified product assertions from the v0.6.2 external audit, retargeted to v0.6.3."""
import sys,unittest,tempfile,io
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import json
from contextlib import redirect_stdout
sys.path.insert(0,'/mnt/data/codex_keenetic_sync_v063')
import codex_sync as app

class ProductRequirements(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.p= self.root/'Project';self.p.mkdir()
        self.cfg={'version':3,'remote_root':'keenetic:Codex-Projects','projects':[{'name':'Project','local':str(self.p)}]}
        self.patch=patch.object(app,'APP_DIR',self.root/'state');self.patch.start();self.addCleanup(self.patch.stop)


    def test_failed_initialization_is_not_offered_to_other_arm(self):
        name='NewApp'
        metadata=app.manifest_expected(name)
        def fake_rclone(*parts,**kw):
            if parts[:2]==('lsf','--dirs-only'):
                return SimpleNamespace(stdout=name+'/\n')
            if parts[0]=='cat':
                return SimpleNamespace(stdout=json.dumps(metadata))
            if parts[:2]==('lsf','--files-only'):
                return SimpleNamespace(stdout=app.MARKER+'\n')
            raise AssertionError(parts)
        with patch.object(app,'remote_details',return_value=({},'https://storage.invalid/webdav/')),\
             patch.object(app,'rclone',side_effect=fake_rclone):
            # No remote completion marker exists; only manifest + RCLONE_TEST,
            # exactly the state left by an interrupted first upload.
            actual=app.discover_remote_projects(self.cfg)
        self.assertNotIn(name,actual,
                         'Incomplete first upload was offered as an initialized project')

    def test_empty_directories_propagate_to_other_arm(self):
        (self.p/'brand-new-empty-folder').mkdir()
        flags=app.make_bisync_args(self.cfg,self.cfg['projects'][0])
        self.assertIn('--create-empty-src-dirs',flags,
                      'New empty folders are not synchronized with default rclone bisync behavior')

    def test_cli_status_must_not_claim_ready_for_invalid_baseline(self):
        _,_,state=app.project_state(self.cfg,self.cfg['projects'][0])
        state.mkdir(parents=True)
        (state/'initialized.json').write_text('CORRUPTED',encoding='utf8')
        stream=io.StringIO()
        with redirect_stdout(stream):app.show_status(self.cfg)
        self.assertNotIn('готово',stream.getvalue(),
                         'CLI status says ready even when initialized.json is invalid')

if __name__=='__main__':unittest.main(verbosity=2)
