"""v0.6.4 independent acceptance tests: outcomes come from safety requirements.
No physical Keenetic is involved. Separate from inherited legacy fixtures.
"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import codex_sync as app


class Dav:
    def __init__(self, project):
        self.url = 'https://router.example/webdav/Projects/_Ready/' + project + '.json'
        self.ready = json.dumps({**app.ready_payload(project), 'generation':'a'*32}).encode()
        self.etag = '"initial"'
        self.events=[]
        self.reject_delete=False

    def request(self, method, url, *, content=None, headers=None):
        self.events.append((method,url,headers or {}))
        if url != self.url:
            return (404,b'',None)
        if method == 'GET':
            return (200,self.ready,self.etag) if self.ready else (404,b'',None)
        if method == 'DELETE':
            if self.reject_delete or (headers or {}).get('If-Match') != self.etag:
                return (412,b'',None)
            self.ready=None
            return (204,b'',None)
        if method=='PUT':
            h=headers or {}
            if h.get('If-None-Match')!='*' or self.ready:
                return (412,b'',None)
            self.ready=content
            self.etag='"new"'
            return (201,b'',self.etag)
        raise AssertionError(method)


class Independent064(unittest.TestCase):
    def cfg(self, path):
        return {'version':3,'remote_root':'keenetic:Projects','projects':[{'name':'Demo','local':str(path)}]}

    def test_successful_revocation_blocks_import_until_republished(self):
        dav=Dav('Demo')
        cfg=self.cfg(Path('/tmp/demo'))
        app.revoke_ready(dav,'https://router.example/webdav/',cfg,'Demo')
        self.assertIsNone(dav.ready)
        self.assertTrue(any(method=='DELETE' and h.get('If-Match')=='"initial"' for method,_,h in dav.events))
        with self.assertRaises(app.SyncError):
            app.fetch_ready(dav,'https://router.example/webdav/',cfg,'Demo')
        with patch.object(app,'rclone',return_value=SimpleNamespace(stdout='')):
            app.publish_ready(dav,'https://router.example/webdav/',cfg,'Demo')
        self.assertTrue(app.ready_is_valid(dav.ready,'Demo'))

    def test_rejected_conditional_delete_prevents_transfer(self):
        dav=Dav('Demo');dav.reject_delete=True
        with self.assertRaises(app.SyncError):
            app.revoke_ready(dav,'https://router.example/webdav/',self.cfg(Path('/tmp/demo')),'Demo')
        self.assertIsNotNone(dav.ready)

    def test_followup_sync_must_retire_marker_before_transfer(self):
        with tempfile.TemporaryDirectory() as folder:
            loc=Path(folder)/'src';loc.mkdir()
            cfg=self.cfg(loc)
            state=Path(folder)/'state';state.mkdir()
            (loc/app.MARKER).write_text('check')
            (state/'initialized.json').write_text(json.dumps({'local':str(loc),'remote':'keenetic:Projects/Demo','host':'test','filters_sha256':app.filter_digest(),'empty_dirs':True}))
            dav=Dav('Demo')
            def transfer(*args, **kwargs):
                if args[0]=='bisync':
                    self.assertIsNone(dav.ready, 'Published marker must not survive into mutating transfer')
            with patch.object(app,'project_state',return_value=(loc,'keenetic:Projects/Demo',state)), \
                 patch.object(app,'local_baseline_status',return_value='Локальная база корректна; WebDAV не проверен'), \
                 patch.object(app,'local_space_check',return_value=10000), \
                 patch.object(app,'prepare_dav',return_value=(dav,'https://router.example/webdav/')), \
                 patch.object(app,'conditional_capabilities'), patch.object(app,'remote_lock',return_value=contextlib.nullcontext()), \
                 patch.object(app,'validate_remote_names'), patch.object(app,'ensure_manifest'), \
                 patch.object(app,'remote_list',return_value=[app.MARKER]), \
                 patch.object(app,'get_host_id',return_value='test'), patch.object(app,'rclone',side_effect=transfer), \
                 patch.object(app,'verify_copied_files') as verified:
                with contextlib.redirect_stdout(io.StringIO()):
                    app.sync_one(cfg,cfg['projects'][0],'run')
            self.assertTrue(verified.called)
            self.assertTrue(app.ready_is_valid(dav.ready,'Demo'))

    def test_bad_baseline_and_recovery_state_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            st=Path(folder)
            self.assertIsNotNone(app.bisync_lists_status(st))
            wd=st/'rclone';wd.mkdir()
            (wd/'pair.path1.lst').write_text('')
            self.assertIsNotNone(app.bisync_lists_status(st))
            (wd/'pair.path2.lst').write_text('')
            self.assertIsNone(app.bisync_lists_status(st))
            (wd/'pair.path1.lst-err').write_text('')
            self.assertIsNotNone(app.bisync_lists_status(st))

    def test_filtered_remote_listing_uses_exact_project_filters(self):
        calls=[]
        def fake_rclone(*args, **kw):
            calls.append(args)
            return SimpleNamespace(stdout='main.py\n')
        with patch.object(app,'rclone',side_effect=fake_rclone):
            app.validate_remote_names('keenetic:Projects/Demo')
        self.assertIn('--filter-from',calls[0])
        self.assertIn(str(app.FILTERS),calls[0])

    def test_nonexcluded_name_collision_still_blocked(self):
        with patch.object(app,'remote_list',return_value=['src/a.py','SRC/b.py']):
            with self.assertRaises(app.SyncError):
                app.validate_remote_names('keenetic:Projects/Demo')

    def test_excluded_directories_do_not_stop_portability_check(self):
        with patch.object(app,'remote_list',return_value=['node_modules/COM1/file','.git/CON/a','README.md']):
            self.assertEqual(app.validate_remote_names('keenetic:Projects/Demo'),1)


if __name__=='__main__': unittest.main()
