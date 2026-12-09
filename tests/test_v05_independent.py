"""Independent v0.5 behavioral regression tests.

These tests express user-visible invariants without importing implementation
helpers into production. They do not claim to execute the actual rclone engine
or test a Windows host. Negative tests deliberately use network/space failures.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / 'codex_sync.py'
spec = importlib.util.spec_from_file_location('sync_v05_external', SRC)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class Regression(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.p = patch.object(app, 'APP_DIR', self.home / 'state')
        self.p.start()
        self.addCleanup(self.p.stop)
        self.cfg = {'version': 3, 'remote_root': 'keenetic:Codex-Projects', 'projects': [
            {'name': 'A', 'local': str(self.home / 'first')},
            {'name': 'B', 'local': str(self.home / 'second')},
        ]}

    def test_initialization_requires_real_resync_both_sources(self):
        for source, mode in (('local', 'path1'), ('remote', 'path2')):
            with self.subTest(source=source):
                args = app.make_bisync_args(self.cfg, self.cfg['projects'][0], initial=True, source=source)
                self.assertIn('--resync', args, 'bisync cannot build baseline without --resync')
                self.assertEqual(args[args.index('--resync-mode')+1], mode)
                self.assertNotIn('--dry-run', args)
        later = app.make_bisync_args(self.cfg, self.cfg['projects'][0])
        self.assertNotIn('--resync', later)
        self.assertNotIn('--resync-mode', later)

    def test_schedules_and_default_runs_remain_serial(self):
        observed = []
        with patch.object(app, 'load_config', return_value=self.cfg), patch.object(app, 'sync_one', side_effect=lambda c,p,a,**kw: observed.append(p['name'])):
            app.cli(argparse.Namespace(action='run', project='all', apply=False, source=None, dry_run=False))
        self.assertEqual(observed, ['A','B'])

    def test_two_projects_can_run_in_parallel_when_explicit(self):
        rendezvous = threading.Barrier(2, timeout=3)
        called = []
        lock = threading.Lock()
        def simulated_sync(c,p,a,**kw):
            with lock:
                called.append(p['name'])
            rendezvous.wait()  # fails if executor silently executes sequentially
        with patch.object(app, 'load_config', return_value=self.cfg), patch.object(app, 'sync_one', side_effect=simulated_sync):
            app.cli(argparse.Namespace(action='run', project='all', jobs=2, apply=False, source=None, dry_run=False))
        self.assertCountEqual(called, ['A','B'])

    def test_one_failed_parallel_job_does_not_report_total_success(self):
        called = []
        def bad(c,p,a,**kw):
            called.append(p['name'])
            if p['name'] == 'A':
                raise app.SyncError('network disconnected')
        with patch.object(app, 'load_config', return_value=self.cfg), patch.object(app, 'sync_one', side_effect=bad):
            with self.assertRaisesRegex(app.SyncError, 'Не завершены проекты: A'):
                app.cli(argparse.Namespace(action='run', project='all', jobs=2, apply=False, source=None, dry_run=False))
        self.assertCountEqual(called, ['A','B'])

    def test_never_parallelize_initialization(self):
        with patch.object(app, 'load_config', return_value=self.cfg), patch.object(app, 'sync_one') as sync:
            with self.assertRaisesRegex(app.SyncError, 'только последовательно'):
                app.cli(argparse.Namespace(action='init', project='all', jobs=2, apply=True, source='local'))
        sync.assert_not_called()

    def test_reject_excessive_workers(self):
        with patch.object(app, 'load_config', return_value=self.cfg), patch.object(app, 'sync_one') as sync:
            with self.assertRaises(app.SyncError):
                app.cli(argparse.Namespace(action='run', project='all', jobs=100, apply=False, source=None))
        sync.assert_not_called()

    def test_refuse_local_disk_with_less_than_512_mib(self):
        from collections import namedtuple
        Usage = namedtuple('Usage', 'total used free')
        with patch.object(app.shutil, 'disk_usage', return_value=Usage(10**9,10**9-20*1024**2,20*1024**2)):
            with self.assertRaisesRegex(app.SyncError, 'Мало места'):
                app.local_space_check(self.home/'not-created')

    def test_space_check_can_preflight_nonexistent_directory(self):
        result = app.local_space_check(self.home / 'not-yet-created')
        self.assertGreater(result, 512)

    def test_history_read_only_offline(self):
        p = self.home/'first'
        p.mkdir()
        (p/'source.py').write_text('def x(): pass')
        (p/'source.conflict1.py').write_text('def x(): return 1')
        before = set(self.home.rglob('*'))
        with patch.object(app, 'rclone', side_effect=AssertionError('remote access not expected')):
            sink = io.StringIO()
            with redirect_stdout(sink):
                app.show_history(self.cfg, 'A', online=False)
        after = set(self.home.rglob('*'))
        self.assertEqual(before, after)
        self.assertIn('source.conflict1.py', sink.getvalue())

    def test_cli_help_on_real_subprocess(self):
        proc = subprocess.run([sys.executable, str(SRC), 'run', '--help'], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('--jobs', proc.stdout)
        self.assertIn('--dry-run', proc.stdout)
        hist = subprocess.run([sys.executable, str(SRC), 'history', '--help'], capture_output=True, text=True, timeout=15)
        self.assertEqual(hist.returncode, 0, hist.stderr)

    def test_malformed_config_cannot_trigger_any_network(self):
        self.cfg['projects'][1]['local'] = str(self.home/'first'/'nested')
        with patch.object(app, 'rclone', side_effect=AssertionError('network')):
            with self.assertRaises(app.SyncError):
                app.safe_config(self.cfg)

if __name__ == '__main__':
    unittest.main()
