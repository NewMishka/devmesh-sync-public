"""Real bundled rclone talking to a local authenticated TLS WebDAV fixture."""
import base64
import contextlib
import datetime
import importlib.util
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
import urllib.request
from urllib.parse import quote, unquote
from unittest.mock import patch

import webdav_setup as setup


class DavHandler(BaseHTTPRequestHandler):
    operations = []
    def log_message(self, *args): pass

    def do_PROPFIND(self):
        self.rfile.read(int(self.headers.get('Content-Length', '0')))
        self.operations.append('PROPFIND')
        expected = 'Basic ' + base64.b64encode('user:p%&! пароль'.encode()).decode()
        if self.headers.get('Authorization') != expected:
            self.send_response(401)
            self.send_header('WWW-Authenticate', 'Basic realm="test"')
            self.end_headers()
            return
        body = b'''<?xml version="1.0"?><d:multistatus xmlns:d="DAV:"><d:response>
<d:href>/dav/Codex-Projects/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype>
</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>'''
        self.send_response(207)
        self.send_header('Content-Type', 'application/xml')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_PUT(self):
        self.operations.append('PUT'); self.send_error(405)
    def do_MKCOL(self):
        self.operations.append('MKCOL'); self.send_error(405)
    def do_DELETE(self):
        self.operations.append('DELETE'); self.send_error(405)


class NavigationDavHandler(BaseHTTPRequestHandler):
    """Path-aware fixture: nonexistent directories really return HTTP 404."""
    operations = []
    directories = set()
    forbidden = set()

    def log_message(self, *args):
        pass

    def _authorized(self):
        expected = 'Basic ' + base64.b64encode('user:p%&! пароль'.encode()).decode()
        if self.headers.get('Authorization') == expected:
            return True
        self.send_response(401)
        self.send_header('WWW-Authenticate', 'Basic realm="test"')
        self.end_headers()
        return False

    def do_PROPFIND(self):
        self.rfile.read(int(self.headers.get('Content-Length', '0')))
        path = unquote(self.path).rstrip('/')
        self.operations.append(('PROPFIND', path))
        if not self._authorized():
            return
        if path in self.forbidden:
            self.send_error(403)
            return
        if path not in self.directories:
            self.send_error(404)
            return
        children = sorted(item for item in self.directories if item.rpartition('/')[0] == path)
        paths = [path, *children]
        responses = ''.join(
            '<d:response><d:href>' + quote(item, safe='/') + '/</d:href><d:propstat><d:prop>'
            '<d:resourcetype><d:collection/></d:resourcetype></d:prop>'
            '<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>' for item in paths)
        body = ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">' + responses + '</d:multistatus>').encode()
        self.send_response(207)
        self.send_header('Content-Type', 'application/xml')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_MKCOL(self):
        path = unquote(self.path).rstrip('/')
        self.operations.append(('MKCOL', path))
        if not self._authorized():
            return
        if path.rpartition('/')[0] not in self.directories:
            self.send_error(409)
        elif path in self.directories:
            self.send_error(405)
        else:
            self.directories.add(path)
            self.send_response(201)
            self.end_headers()

    def do_PUT(self):
        self.operations.append(('PUT', self.path))
        self.send_error(405)

    def do_DELETE(self):
        self.operations.append(('DELETE', self.path))
        self.send_error(405)


def write_certificate(cert, key):
    if shutil.which('openssl'):
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                        '-keyout', str(key), '-out', str(cert), '-days', '1', '-subj', '/CN=localhost',
                        '-addext', 'subjectAltName=DNS:localhost,IP:127.0.0.1'],
                       capture_output=True, check=True, timeout=15)
    else:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
        now = datetime.datetime.now(datetime.timezone.utc)
        certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(private.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
            .sign(private, hashes.SHA256()))
        cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        key.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))


@unittest.skipUnless(shutil.which('rclone') and (shutil.which('openssl') or importlib.util.find_spec('cryptography')),
                     'rclone and a certificate generator required')
class RealRcloneSetup(unittest.TestCase):
    def test_connection_only_command_checks_real_tls_basic_and_rclone(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); cert, key = root / 'cert.pem', root / 'key.pem'
            write_certificate(cert, key)
            server = ThreadingHTTPServer(('127.0.0.1', 0), DavHandler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                path = root / 'rclone.conf'; url = f'https://localhost:{server.server_port}/dav/'
                prepared = setup.prepare_connection(path, 'keenetic', url, 'user', 'p%&! пароль', 'Codex-Projects')
                setup.commit_connection(prepared, lambda: None)
                before = path.read_bytes(); DavHandler.operations = []
                cfg = {'remote_root': 'keenetic:Codex-Projects', 'projects': [{'name': 'Large', 'local': '/not-present'}]}
                with patch.dict(os.environ, {'RCLONE_CONFIG': str(path), 'RCLONE_CA_CERT': str(cert)}):
                    # Engine urllib uses the platform trust roots; inject only our fixture CA.
                    dav = setup.engine.HttpDav(('user', 'p%&! пароль'))
                    dav.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=str(cert))), setup.engine.NoRedirect())
                    output = io.StringIO()
                    with patch.object(setup.engine, 'prepare_dav', return_value=(dav, url)), contextlib.redirect_stdout(output):
                        setup.engine.check_connection(cfg)
                    self.assertIn('WebDAV доступен', output.getvalue())
                    wrong = setup.engine.HttpDav(('user', 'wrong'))
                    wrong.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=str(cert))), setup.engine.NoRedirect())
                    with patch.object(setup.engine, 'prepare_dav', return_value=(wrong, url)):
                        with self.assertRaises(setup.engine.SyncError): setup.engine.check_connection(cfg)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(set(DavHandler.operations), {'PROPFIND'})
            finally:
                server.shutdown(); server.server_close(); thread.join(3)

    def test_spaced_section_names_match_rclone_and_preserve_other_remotes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'rclone.conf'
            original = b'[ dav ]\ntype = local\n\n[ other ]\ntype = local\n'
            path.write_bytes(original)
            def dump():
                return json.loads(setup._run(['config', 'dump', '--config', str(path)]))
            self.assertEqual(dump()['dav']['type'], 'local')
            with patch.object(setup.engine, 'APP_DIR', root / 'state'):
                with self.assertRaises(setup.UIError):
                    setup.prepare_connection(path, 'dav', 'https://example.invalid/', 'user', 'password', 'Projects')
                self.assertEqual(path.read_bytes(), original)
                original = (b'[ dav ]\ntype = webdav\nurl = https://example.invalid/\nuser = user\npass = OLD\n\n'
                            b'[ other ]\ntype = local\n')
                path.write_bytes(original)
                prepared = setup.prepare_connection(path, 'dav', 'https://example.invalid/', 'user', 'new-password', 'Projects')
                setup.commit_connection(prepared, lambda: None)
            actual = dump()
            self.assertEqual(set(actual), {'dav', 'other'})
            self.assertEqual(actual['other'], {'type': 'local'})
            self.assertEqual(actual['dav']['user'], 'user')
            self.assertEqual(setup._run(['reveal', actual['dav']['pass']]).rstrip(), 'new-password')
            self.assertIn(b'[ other ]\ntype = local\n', path.read_bytes())

    def test_tls_auth_staging_failure_and_safe_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cert, key = root / 'cert.pem', root / 'key.pem'
            if shutil.which('openssl'):
                subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                                '-keyout', str(key), '-out', str(cert), '-days', '1', '-subj', '/CN=localhost',
                                '-addext', 'subjectAltName=DNS:localhost,IP:127.0.0.1'],
                               capture_output=True, check=True, timeout=15)
            else:
                from cryptography import x509
                from cryptography.hazmat.primitives import hashes, serialization
                from cryptography.hazmat.primitives.asymmetric import rsa
                from cryptography.x509.oid import NameOID
                private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
                name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
                now = datetime.datetime.now(datetime.timezone.utc)
                certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                    .public_key(private.public_key()).serial_number(x509.random_serial_number())
                    .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=1))
                    .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
                    .sign(private, hashes.SHA256()))
                cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
                key.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                       serialization.NoEncryption()))
            server = ThreadingHTTPServer(('127.0.0.1', 0), DavHandler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                path = root / 'rclone.conf'
                original = b'[unrelated]\ntype = local\n'
                path.write_bytes(original)
                url = f'https://localhost:{server.server_port}/dav/'
                prepared = setup.prepare_connection(path, 'keenetic', url, 'user', 'p%&! пароль', 'Codex-Projects')
                self.assertNotIn('p%&! пароль'.encode(), prepared.content)
                with patch.dict(os.environ, {'RCLONE_CA_CERT': str(cert)}):
                    DavHandler.operations.clear()
                    self.assertTrue(setup.check_connection(prepared))
                    self.assertEqual(set(DavHandler.operations), {'PROPFIND'})
                    bad = setup.prepare_connection(path, 'keenetic', url, 'user', 'wrong', 'Codex-Projects')
                    with self.assertRaises(setup.UIError):
                        setup.check_connection(bad)
                    # Old auth overrides must fail before probing, rather than
                    # making a wrong Basic password look valid to the wizard.
                    for option in ('headers = Authorization,Bearer fixture-token',
                                   'bearer_token_command = fixture-command'):
                        overridden = (f'[keenetic]\ntype = webdav\nurl = {url}\nuser = user\npass = OLD\n{option}\n').encode()
                        path.write_bytes(overridden)
                        before = list(DavHandler.operations)
                        with self.assertRaises(setup.UIError):
                            setup.prepare_connection(path, 'keenetic', url, 'user', 'wrong', 'Codex-Projects')
                        self.assertEqual(DavHandler.operations, before)
                        self.assertEqual(path.read_bytes(), overridden)
                    path.write_bytes(original)
                # The orchestration engine must authenticate with the same
                # Basic credentials validated by rclone, on the same trusted TLS.
                for password, expected in [('p%&! пароль', 207), ('wrong', 401)]:
                    dav = setup.engine.HttpDav(('user', password))
                    dav.opener = urllib.request.build_opener(
                        urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=str(cert))),
                        setup.engine.NoRedirect())
                    self.assertEqual(dav.request('PROPFIND', url + 'Codex-Projects/')[0], expected)
                self.assertEqual(path.read_bytes(), original)
                with patch.dict(os.environ, {'RCLONE_CA_CERT': ''}):
                    with self.assertRaises(setup.UIError):
                        setup.check_connection(prepared)
                setup.commit_connection(prepared, lambda: None)
                self.assertIn(original, path.read_bytes())
                # Test the committed configuration as rclone will use it after saving.
                with patch.dict(os.environ, {'RCLONE_CA_CERT': str(cert)}):
                    setup._run(['lsf', 'keenetic:Codex-Projects', '--config', str(path), '--retries', '1'])
            finally:
                server.shutdown(); server.server_close(); thread.join(3)

    def test_missing_folder_root_browsing_and_explicit_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cert, key = root / 'cert.pem', root / 'key.pem'
            write_certificate(cert, key)
            NavigationDavHandler.operations = []
            NavigationDavHandler.directories = {'/dav', '/dav/Archive', '/dav/Мои проекты'}
            NavigationDavHandler.forbidden = set()
            server = ThreadingHTTPServer(('127.0.0.1', 0), NavigationDavHandler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                path = root / 'rclone.conf'
                original = b'[unrelated]\ntype = local\n'
                path.write_bytes(original)
                url = f'https://localhost:{server.server_port}/dav/'
                with patch.object(setup.engine, 'APP_DIR', root / 'state'), \
                     patch.dict(os.environ, {'RCLONE_CA_CERT': str(cert)}):
                    def prepared(folder='Projects', base=url, password='p%&! пароль'):
                        return setup.prepare_connection(path, 'fixture', base, 'user', password, folder)
                    target = prepared()
                    with self.assertRaises(setup.RcloneError) as missing:
                        setup.check_connection(target)
                    self.assertEqual((missing.exception.kind, missing.exception.returncode), ('missing_folder', 3))
                    self.assertEqual(setup.list_remote_folders(target), [
                        {'name': 'Archive', 'path': 'Archive', 'supported': True},
                        {'name': 'Мои проекты', 'path': 'Мои проекты', 'supported': False},
                    ])
                    self.assertEqual({method for method, _ in NavigationDavHandler.operations}, {'PROPFIND'})
                    self.assertEqual(path.read_bytes(), original)

                    wrong_base = prepared(base=url.replace('/dav/', '/wrong-base/'))
                    with self.assertRaises(setup.RcloneError) as missing_root:
                        setup.list_remote_folders(wrong_base)
                    self.assertEqual(missing_root.exception.kind, 'missing_folder')
                    self.assertIn('адрес WebDAV', str(missing_root.exception))

                    bad = prepared(password='wrong')
                    with self.assertRaises(setup.RcloneError) as auth:
                        setup.list_remote_folders(bad)
                    self.assertEqual(auth.exception.kind, 'auth')

                    NavigationDavHandler.operations.clear()
                    self.assertTrue(setup.create_remote_folder(target))
                    self.assertEqual([p for method, p in NavigationDavHandler.operations if method == 'MKCOL'],
                                     ['/dav/Projects'])
                    self.assertIn('/dav/Projects', NavigationDavHandler.directories)
                    self.assertEqual(path.read_bytes(), original)
                    NavigationDavHandler.operations.clear()
                    self.assertTrue(setup.create_remote_folder(target))
                    self.assertEqual({method for method, _ in NavigationDavHandler.operations}, {'PROPFIND'})

                    NavigationDavHandler.forbidden.add('/dav')
                    NavigationDavHandler.operations.clear()
                    self.assertTrue(setup.check_connection(target))
                    self.assertNotIn(('PROPFIND', '/dav'), NavigationDavHandler.operations)
                    with self.assertRaises(setup.RcloneError) as forbidden:
                        setup.list_remote_folders(target)
                    self.assertEqual(forbidden.exception.kind, 'forbidden')
                    NavigationDavHandler.forbidden.clear()

                    NavigationDavHandler.operations.clear()
                    with self.assertRaises(setup.RcloneError):
                        setup.create_remote_folder(prepared(folder='Absent/Projects'))
                    self.assertNotIn('MKCOL', {method for method, _ in NavigationDavHandler.operations})
                    self.assertNotIn('/dav/Absent', NavigationDavHandler.directories)
                    self.assertEqual(path.read_bytes(), original)
            finally:
                server.shutdown(); server.server_close(); thread.join(3)
