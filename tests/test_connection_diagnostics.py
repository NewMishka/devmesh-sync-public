"""Connection availability is independent from local project readiness."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import codex_sync as core
import gui_model


class ConnectionDiagnostics(unittest.TestCase):
    def test_gui_requests_connection_only(self):
        self.assertEqual(gui_model.command_args('doctor-online'), ['connection-check'])

    def test_connection_does_not_scan_local_projects_or_manifests(self):
        cfg = {'remote_root': 'keenetic:Storage', 'projects': [{'name': 'Large', 'local': '/missing'}]}
        dav = Mock()
        dav.request.return_value = (207, b'<d:multistatus xmlns:d="DAV:"><d:response><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>', None)
        with patch.object(core, 'prepare_dav', return_value=(dav, 'https://example.invalid/dav/')), \
             patch.object(core, 'rclone') as rclone, \
             patch.object(core, 'validate_project_tree', side_effect=AssertionError('local scan')), \
             contextlib.redirect_stdout(io.StringIO()):
            core.check_connection(cfg)
        self.assertEqual(dav.request.call_args.args[:2], ('PROPFIND', 'https://example.invalid/dav/Storage/'))
        self.assertEqual(dav.request.call_args.kwargs['headers']['Depth'], '0')
        rclone.assert_called_once_with('lsf', 'keenetic:Storage', '--max-depth', '1', capture=True)

    def test_basic_auth_failure_and_invalid_dav_response_fail_closed(self):
        for status, body in ((401, b'password=secret'), (403, b''), (404, b''), (207, b'not XML'),
                             (207, b'<multistatus xmlns="DAV:"><response><status>HTTP/1.1 403 Forbidden</status></response></multistatus>')):
            with self.subTest(status=status, body=body):
                dav = Mock(); dav.request.return_value = status, body, None
                with patch.object(core, 'prepare_dav', return_value=(dav, 'https://example.invalid/')), \
                     patch.object(core, 'rclone') as rclone:
                    with self.assertRaises(core.SyncError) as error:
                        core.check_connection({'remote_root': 'keenetic:Storage'})
                    self.assertNotIn('password=secret', str(error.exception))
                    rclone.assert_not_called()

    def test_large_tree_checks_names_beyond_old_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            names = [f'file{i}.py' for i in range(50001)]
            with patch.object(core.os, 'walk', return_value=iter([(tmp, [], names)])), \
                 patch.object(Path, 'is_symlink', return_value=False):
                self.assertEqual(core.validate_project_tree(root), 50001)
            with patch.object(core.os, 'walk', return_value=iter([(tmp, [], names + ['CON.txt'])])), \
                 patch.object(Path, 'is_symlink', return_value=False):
                with self.assertRaisesRegex(core.SyncError, 'Имя не переносится'):
                    core.validate_project_tree(root)

    def test_large_remote_tree_is_fully_checked_too(self):
        names = [f'file{i}.py' for i in range(50001)]
        with patch.object(core, 'remote_list', return_value=names):
            self.assertEqual(core.validate_remote_names('keenetic:Storage'), 50001)
        with patch.object(core, 'remote_list', return_value=names + ['CON.txt']):
            with self.assertRaisesRegex(core.SyncError, 'Недопустимое'):
                core.validate_remote_names('keenetic:Storage')
