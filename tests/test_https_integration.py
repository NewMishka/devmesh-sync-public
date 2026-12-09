"""Local HTTPS server integration tests for actual urllib/WebDAV wire behavior.
Real TLS with generated short-lived self-signed cert, verification enabled and local test CA.
No rclone or Keenetic is involved. Skip when openssl executable unavailable.
"""
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import threading
import urllib.request
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('codex_sync_https',Path(__file__).resolve().parents[1]/'codex_sync.py')
m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

class Handler(BaseHTTPRequestHandler):
    files={}
    mutex=threading.Lock()
    ignores_conditionals=False
    protocol_version='HTTP/1.1'
    def log_message(self,*args):pass
    def reply(self,status,content=b'',etag=None):
        self.send_response(status)
        self.send_header('Content-Length',str(len(content)))
        if etag:self.send_header('ETag',etag)
        self.end_headers()
        if content:self.wfile.write(content)
    def auth(self):
        if self.headers.get('Authorization')!='Basic dXNlcjpwYXNz':
            self.reply(401);return False
        return True
    def do_GET(self):
        if not self.auth(): return
        with self.mutex:
            record=self.files.get(self.path)
            if record is None:self.reply(404)
            else:self.reply(200,record[0],record[1])
    def do_PUT(self):
        if not self.auth():return
        content=self.rfile.read(int(self.headers.get('Content-Length','0')))
        with self.mutex:
            exists=self.path in self.files
            if not self.ignores_conditionals and exists and self.headers.get('If-None-Match')=='*':
                self.reply(412);return
            if not self.ignores_conditionals and self.headers.get('If-Match') and (not exists or self.headers.get('If-Match')!=self.files[self.path][1]):
                self.reply(412);return
            etag='"'+hashlib.sha256(content).hexdigest()+'"'
            self.files[self.path]=(content,etag)
            self.reply(204 if exists else 201,etag=etag)
    def do_DELETE(self):
        if not self.auth():return
        with self.mutex:
            record=self.files.get(self.path)
            if record is None:self.reply(404);return
            if not self.ignores_conditionals and self.headers.get('If-Match')!=record[1]:
                self.reply(412);return
            del self.files[self.path]
            self.reply(204)

@unittest.skipUnless(shutil.which('openssl'),'openssl unavailable')
class WebDavHttpsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cert=Path(cls.temp.name)/'cert.pem'
        key=Path(cls.temp.name)/'key.pem'
        p=subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes',
             '-keyout',str(key),'-out',str(cert),'-days','1','-subj','/CN=localhost',
             '-addext','subjectAltName=DNS:localhost,IP:127.0.0.1'],
            capture_output=True)
        if p.returncode:
            raise unittest.SkipTest('openssl cert generation unavailable')
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        server_context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(certfile=cert,keyfile=key)
        cls.server.socket=server_context.wrap_socket(cls.server.socket,server_side=True)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True)
        cls.thread.start()
        cls.tls_context=ssl.create_default_context(cafile=str(cert))
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join(3);cls.temp.cleanup()
    def setUp(self):
        Handler.files={}
        Handler.ignores_conditionals=False
        self.base=f'https://localhost:{self.server.server_address[1]}/dav/Codex-Projects/alpha/'
    def new_dav(self, user='user', password='pass'):
        dav=m.HttpDav((user,password))
        dav.opener=urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=self.tls_context),m.NoRedirect())
        return dav
    def test_verified_tls_real_http_lock(self):
        dav=self.new_dav()
        m.conditional_capabilities(dav,self.base)
        with m.remote_lock(dav,self.base):
            self.assertEqual(len(Handler.files),1)
            self.assertIn('.codex-sync.lock',next(iter(Handler.files)))
        self.assertEqual(Handler.files,{})
    def test_two_clients_wire_level_lock_race(self):
        d1=self.new_dav()
        d2=self.new_dav()
        with m.remote_lock(d1,self.base):
            with self.assertRaisesRegex(m.SyncError,'заблокирован'):
                with m.remote_lock(d2,self.base):pass
        self.assertEqual(Handler.files,{})
    def test_server_ignoring_preconditions_rejected_without_lock_file(self):
        Handler.ignores_conditionals=True
        with self.assertRaises(m.SyncError):
            m.conditional_capabilities(self.new_dav(),self.base)
        self.assertFalse(any('.codex-sync.lock' in k for k in Handler.files))
    def test_wrong_credentials_do_not_acquire_lock(self):
        with self.assertRaises(m.SyncError):
            m.conditional_capabilities(self.new_dav(password='bad'),self.base)
        self.assertEqual(Handler.files,{})


if __name__=='__main__':unittest.main()
