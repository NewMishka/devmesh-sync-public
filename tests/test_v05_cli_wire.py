"""Black-box control-plane test with a REAL TLS server and fake rclone subprocess.

It checks CLI orchestration, HTTP requests, and restart state. The rclone
executable is a deliberately limited STUB; file-copy correctness is NOT tested.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from tests.test_https_integration import WebDavHttpsTest, Handler

SRC = Path(__file__).resolve().parents[1] / 'codex_sync.py'
STUB = r'''#!PYTHON
import json, os, sys
from pathlib import Path
args=sys.argv[1:]
state_file=Path(os.environ['FAKE_RCLONE_STATE'])
st=json.loads(state_file.read_text())
if args[:1]==['version']:
    print('rclone v1.70.0')
elif args[:2]==['config','dump']:
    print(json.dumps({'keenetic': {'type':'webdav', 'vendor':'other', 'url':os.environ['FAKE_REMOTE_URL'], 'user':'user','pass':'obscured'}}))
elif args[:1]==['reveal']:
    print('pass')
elif args[:1]==['lsf']:
    if st['marker']:
        print('RCLONE_TEST')
elif args[:1]==['mkdir']:
    pass
elif args[:1]==['copyto']:
    st['marker']=True
elif args[:1]==['bisync']:
    if not st['baseline'] and '--resync' not in args:
        print('No baseline: --resync required',file=sys.stderr)
        sys.exit(15)
    if os.environ.get('FAKE_FAIL_BISYNC') == '1' and '--dry-run' not in args:
        print('Simulated disconnect',file=sys.stderr)
        sys.exit(12)
    st['calls'].append(args)
    if '--resync' in args and '--dry-run' not in args:
        st['baseline']=True
else:
    print('Unexpected rclone request', args, file=sys.stderr)
    sys.exit(90)
state_file.write_text(json.dumps(st))
'''

@unittest.skipUnless(shutil.which('openssl'), 'requires openssl for local TLS')
class CliTlsTest(WebDavHttpsTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
    def setUp(self):
        if os.getenv("CKSYNC_SELFTEST_NESTED"):
            self.skipTest("Полные HTTPS проверки уже выполняются родительским тестовым прогоном")
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root/'bin'
        self.bin.mkdir()
        launcher = self.bin/'rclone'
        launcher.write_text(STUB.replace('#!PYTHON',f'#!{sys.executable}'))
        launcher.chmod(0o755)
        self.state_file=self.root/'fake-state.json'
        self.state_file.write_text(json.dumps({'marker':False,'baseline':False,'calls':[]}))
        (self.root/'source').mkdir()
        (self.root/'source'/'a.py').write_text('print("hello")')
        self.home=self.root/'appstate'
        self.home.mkdir()
        cfg={'version':3,'remote_root':'keenetic:Codex-Projects',
             'projects':[{'name':'alpha','local':str(self.root/'source')}]}
        (self.home/'config.json').write_text(json.dumps(cfg))
        self.env=dict(os.environ, PATH=str(self.bin)+os.pathsep+os.environ.get('PATH',''),
                      SSL_CERT_FILE=str(Path(self.temp.name)/'cert.pem'),
                      CODEX_SYNC_HOME=str(self.home),
                      FAKE_REMOTE_URL=f'https://localhost:{self.server.server_address[1]}/dav/',
                      FAKE_RCLONE_STATE=str(self.state_file))
    def command(self,*args,env=None):
        return subprocess.run([sys.executable,str(SRC),*args],env=env or self.env,
                              cwd=str(self.root),text=True,capture_output=True,timeout=25)
    def test_control_plane_initializes_once_and_runs(self):
        p=self.command('init','--project','alpha','--source','local','--apply')
        self.assertEqual(p.returncode,0,p.stdout+'\n'+p.stderr)
        st=json.loads(self.state_file.read_text())
        self.assertTrue(st['baseline'])
        self.assertTrue(any('--resync' in call and '--dry-run' not in call for call in st['calls']))
        p=self.command('run','--project','alpha')
        self.assertEqual(p.returncode,0,p.stdout+'\n'+p.stderr)
        st=json.loads(self.state_file.read_text())
        self.assertNotIn('--resync',st['calls'][-1])
        self.assertFalse(any(k.endswith('.codex-sync.lock') for k in Handler.files))
    def test_failed_baseline_stays_uninitialized(self):
        env={**self.env, 'FAKE_FAIL_BISYNC':'1'}
        p=self.command('init','--project','alpha','--source','local','--apply',env=env)
        self.assertNotEqual(p.returncode,0)
        self.assertFalse(list((self.home/'state').rglob('initialized.json')))
        self.assertFalse(any(k.endswith('.codex-sync.lock') for k in Handler.files))
    def test_bad_tls_ca_rejected_before_creation(self):
        env={**self.env,'SSL_CERT_FILE':str(self.root/'non-existent.pem')}
        p=self.command('init','--project','alpha','--source','local','--apply',env=env)
        self.assertNotEqual(p.returncode,0)
        self.assertFalse(list((self.home/'state').rglob('initialized.json')))

if __name__=='__main__': unittest.main()
