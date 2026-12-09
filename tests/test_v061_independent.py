"""Independent adversarial tests for 0.6.1. Written after the v0.6 audit.

These do not assert mocked rclone transfers are real transfers. No Keenetic access.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import codex_sync as engine
import gui_model as gui


class Adversarial061(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / 'isolated state'
        self.project = self.base / 'project'
        self.project.mkdir()
        (self.project / 'AGENTS.md').write_text('independent')
        self.cfg = {'version': 3, 'remote_root': 'keenetic:Codex-Projects',
                    'projects': [{'name': 'Test', 'local': str(self.project)}]}
        for name, value in [('APP_DIR', self.home), ('CONFIG', self.home/'config.json')]:
            p = patch.object(engine, name, value)
            p.start(); self.addCleanup(p.stop)

    def test_invalid_top_levels_do_not_crash(self):
        self.home.mkdir()
        for value in ('[]', 'null', '"hello"', '123', '{}', 'invalid'):
            with self.subTest(value=value):
                engine.CONFIG.write_text(value)
                with self.assertRaises((gui.UIError, engine.SyncError)):
                    gui.read_settings()

    def test_stale_state_is_never_ready(self):
        self.home.mkdir()
        (self.home/'host-id').write_text('host123')
        local, remote, state = engine.project_state(self.cfg, self.cfg['projects'][0], read_only=True)
        state.mkdir(parents=True)
        (self.project/engine.MARKER).write_text('ok')
        marker = state/'initialized.json'
        valid = {'local':str(local), 'remote':remote, 'host':'host123',
                  'filters_sha256':engine.filter_digest(), 'empty_dirs':True}
        for field, wrong in [('remote','keenetic:Wrong'), ('host', 'wrong'),
                             ('filters_sha256', 'wrong'), ('local','/tmp/other')]:
            with self.subTest(field=field):
                marker.write_text(json.dumps({**valid,field:wrong}))
                result=gui.project_views(self.cfg)[0].status
                self.assertNotIn('корректна', result)
        marker.write_text(json.dumps(valid))
        # An initialized rclone baseline includes its persisted Path1/2 lists.
        wd = state / 'rclone'; wd.mkdir()
        (wd/'dummy.path1.lst').write_text('')
        (wd/'dummy.path2.lst').write_text('')
        result=gui.project_views(self.cfg)[0].status
        self.assertIn('WebDAV не проверен',result)
        self.assertNotIn('Готов к синхронизации',result)
        self.assertFalse((self.home/'host-id').stat().st_size==0)

    def test_competing_writes_never_both_succeed(self):
        _, digest = gui.save_settings(self.cfg, None)
        left={**self.cfg,'remote_root':'keenetic:Left'}
        right={**self.cfg,'remote_root':'keenetic:Right'}
        barrier=threading.Barrier(2)
        def writer(cfg):
            barrier.wait(timeout=5)
            try:
                gui.save_settings(cfg,digest)
                return 'ok'
            except gui.UIError:
                return 'blocked'
        with ThreadPoolExecutor(max_workers=2) as pool:
            x=pool.submit(writer,left)
            y=pool.submit(writer,right)
            outcomes=[x.result(timeout=8),y.result(timeout=8)]
        self.assertCountEqual(outcomes,['ok','blocked'])
        final=json.loads(engine.CONFIG.read_text())
        self.assertIn(final['remote_root'],('keenetic:Left','keenetic:Right'))
        self.assertEqual(len(list(self.home.glob('config.backup-*.json'))),1)

    def test_read_only_plan_has_zero_side_effects(self):
        with patch.object(engine,'rclone',side_effect=AssertionError('rclone called')), \
             patch.object(engine,'prepare_dav',side_effect=AssertionError('HTTP called')):
            engine.show_readonly_plan(self.cfg)
        self.assertFalse(self.home.exists())
        self.assertEqual(gui.command_args('plan',project='Test'),['plan','--project','Test'])
        self.assertEqual(gui.command_args('preview',project='Test'),
                         ['run','--project','Test','--jobs','1','--dry-run'])

    def test_linux_scheduler_keeps_custom_config_path(self):
        if os.name == 'nt':
            self.skipTest('systemd units only exist on Linux; Windows scheduler has a separate test')
        state=self.home/'state'
        state.mkdir(parents=True)
        # This test measures the systemd unit's custom CONFIG path, not the
        # baseline parser. Use an explicitly valid baseline fixture. A separate
        # independent test asserts that corrupt initialized.json is rejected.
        (state/'initialized.json').write_text('{}')
        with patch.object(engine,'load_config',return_value=self.cfg), \
             patch.object(engine,'project_state',return_value=(self.project,'keenetic:Codex-Projects/Test',state)), \
             patch.object(engine,'local_baseline_status',return_value='Локальная база корректна; WebDAV не проверен'), \
             patch.object(engine,'HOME',self.base), \
             patch.object(engine,'run_process',return_value=None), \
             patch.object(engine.sys,'platform','linux'):
            engine.schedule_install(10)
        service=(self.base/'.config/systemd/user/codex-keenetic-sync.service').read_text()
        self.assertIn(f'Environment="CODEX_SYNC_HOME={self.home}"',service)
        self.assertIn('ExecStart=',service)

    def test_windows_scheduler_keeps_custom_config_path(self):
        if os.name != 'nt':
            self.skipTest('Windows Task Scheduler requires Windows')
        state = self.home / 'state'
        state.mkdir(parents=True)
        with patch.object(engine, 'load_config', return_value=self.cfg), \
             patch.object(engine, 'project_state', return_value=(self.project, 'keenetic:Codex-Projects/Test', state)), \
             patch.object(engine, 'local_baseline_status', return_value='Локальная база корректна; WebDAV не проверен'), \
             patch.object(engine, 'run_process') as commands:
            engine.schedule_install(10)
        wrapper = self.home / 'run_scheduled.cmd'
        body = wrapper.read_text(encoding='utf-8')
        self.assertIn(f'set "CODEX_SYNC_HOME={self.home}"', body)
        self.assertIn(' run --project all', body)
        commands.assert_called_once()
        self.assertEqual(commands.call_args.args[0][0].lower(), 'schtasks.exe')

    def test_cancel_external_child_reliably(self):
        signal_file=self.base/'cancel.flag'
        cmd=[sys.executable,'-c','import time; time.sleep(30)']
        def cancel_later():
            time.sleep(0.6)
            signal_file.write_text('cancel')
        t=threading.Thread(target=cancel_later,daemon=True)
        t.start()
        begin=time.monotonic()
        with patch.dict(os.environ,{'CODEX_SYNC_CANCEL_FILE':str(signal_file)}):
            with self.assertRaisesRegex(engine.SyncError,'отменена'):
                engine.run_process(cmd)
        t.join(timeout=3)
        self.assertLess(time.monotonic()-begin,8)

    def test_cancel_before_start_does_not_launch_child(self):
        signal_file=self.base/'cancel.flag'
        signal_file.write_text('cancel')
        with patch.dict(os.environ,{'CODEX_SYNC_CANCEL_FILE':str(signal_file)}):
            with patch.object(subprocess,'Popen',side_effect=AssertionError('child launched')):
                with self.assertRaisesRegex(engine.SyncError,'отменена'):
                    engine.run_process([sys.executable,'-c','print(3)'])

    def test_capture_output_cancelable(self):
        signal_file=self.base/'cancel.flag'
        with patch.dict(os.environ,{'CODEX_SYNC_CANCEL_FILE':str(signal_file)}):
            result=engine.run_process([sys.executable,'-c','print("hello")'],capture=True)
        self.assertEqual(result.stdout.strip(),'hello')
        self.assertEqual(result.returncode,0)

    def test_declines_missing_baseline(self):
        self.home.mkdir()
        (self.home/'host-id').write_text('host123')
        _,_,state=engine.project_state(self.cfg,self.cfg['projects'][0],read_only=True)
        state.mkdir(parents=True)
        (state/'initialized.json').write_text('{not JSON')
        self.assertIn('Повреждена',gui.project_views(self.cfg)[0].status)


if __name__ == '__main__':
    unittest.main()
