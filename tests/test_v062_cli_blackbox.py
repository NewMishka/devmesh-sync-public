"""Separate-process smoke test for discovery CLI, using a fake rclone executable.
It verifies the real Python CLI / config / JSON contract, not live rclone transfer.
"""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(os.name == 'nt', 'POSIX fake executable fixture; Windows requires separate smoke test')
class DiscoverCliWire(unittest.TestCase):
    def test_fake_rclone_boundary_and_read_only_remote_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            fakebin = tmp / 'bin'; fakebin.mkdir()
            private = tmp/'state'; private.mkdir()
            local = tmp/'LocalProject'; local.mkdir()
            cfg = {'version':3,'remote_root':'keenetic:Codex-Projects',
                   'projects':[{'name':'Existing','local':str(local)}]}
            (private/'config.json').write_text(json.dumps(cfg), encoding='utf-8')
            manifest = {
                'format':3, 'project':'NewApp',
                'filters_sha256': hashlib.sha256((ROOT/'filters.txt').read_bytes()).hexdigest(),
                'compare':'size,checksum','check_access': True,
            }
            (tmp/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
            rclone = fakebin/'rclone'
            rclone.write_text('''#!/usr/bin/env python3
import sys, json, os
from pathlib import Path
args=sys.argv[1:]
with open(os.environ['FAKE_LOG'], 'a') as f: f.write(json.dumps(args)+'\\n')
if args == ['version']:
    print('rclone v1.70.0')
elif args == ['config', 'dump']:
    print(json.dumps({'keenetic':{'type':'webdav','vendor':'other','url':'https://example.test/webdav/','user':'u','pass':'redacted'}}))
elif args[:2] == ['lsf','--dirs-only']:
    print('NewApp/\\nAborted/\\n_Versions/')
elif args[0] == 'cat' and args[1].endswith('/NewApp/.codex-sync-manifest.json'):
    print(Path(os.environ['FAKE_MANIFEST']).read_text())
elif args[0] == 'cat' and args[1].endswith('/_Ready/NewApp.json'):
    import hashlib
    manifest=json.loads(Path(os.environ['FAKE_MANIFEST']).read_text())
    print(json.dumps({'format':1,'project':'NewApp',
          'manifest_sha256':hashlib.sha256(json.dumps(manifest,sort_keys=True).encode()).hexdigest(),
          'generation':'1'*32}))
elif args[:2] == ['lsf','--files-only']:
    print('RCLONE_TEST\\nmain.py')
else:
    sys.exit(1)
''', encoding='utf-8')
            rclone.chmod(rclone.stat().st_mode | stat.S_IXUSR)
            env = os.environ.copy()
            env.update({'CODEX_SYNC_HOME':str(private), 'FAKE_LOG':str(tmp/'commands.log'),
                        'FAKE_MANIFEST':str(tmp/'manifest.json'),
                        'PATH':str(fakebin)+os.pathsep+env.get('PATH','')})
            result = subprocess.run([sys.executable,str(ROOT/'codex_sync.py'),'discover-remote','--json'],
                                    env=env,capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(result.stdout),{'projects':['NewApp']})
            commands=[json.loads(x) for x in (tmp/'commands.log').read_text().splitlines()]
            self.assertFalse(any(x[0] in ('mkdir','copy','copyto','bisync','rcat','delete') for x in commands))
            self.assertFalse((private/'host-id').exists())
            self.assertEqual(json.loads((private/'config.json').read_text()),cfg)


if __name__=='__main__':
    unittest.main()
