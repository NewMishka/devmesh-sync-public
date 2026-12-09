"""Publication resumes an interrupted upload and never replaces a good asset."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from installer import publish_release as release


class ReleaseWorkflowTests(unittest.TestCase):
    def test_resume_draft_then_publish_verified_assets(self):
        sha = 'a' * 40
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / 'release-assets'
            directory.mkdir()
            windows = directory / 'DevMeshSync-Setup-0.6.12-win-x64.exe'
            windows.write_bytes(b'MZ test fixture')
            ubuntu = directory / 'devmesh-sync_0.6.12-1_amd64.deb'
            ubuntu.write_bytes(b'Ubuntu fixture')
            size, digest = release.asset_info(windows)
            draft = {'id': 1, 'tag_name': 'v0.6.12', 'target_commitish': sha,
                     'draft': True, 'prerelease': False, 'html_url': 'test release',
                     'upload_url': 'https://uploads.github.com/test{?name}',
                     'assets': [
                         {'name': windows.name, 'size': size, 'digest': digest, 'state': 'uploaded'},
                         {'id': 7, 'name': ubuntu.name, 'size': 0, 'state': 'starter'},
                     ]}
            requests = []

            def api(url, method='GET', data=None, *args, **kwargs):
                requests.append((url, method))
                if '/git/ref/' in url:
                    return None if draft['draft'] else {'object': {'type': 'commit', 'sha': sha}}
                if '/releases?' in url:
                    return [draft]
                if method == 'DELETE':
                    self.assertTrue(url.endswith('/assets/7'))
                    draft['assets'].pop()
                elif method == 'POST':
                    name = url.split('?name=')[1]
                    size, digest = release.asset_info(directory / name)
                    draft['assets'].append({'name': name, 'size': size, 'digest': digest, 'state': 'uploaded'})
                elif method == 'PATCH':
                    self.assertEqual(len(draft['assets']), 3)
                    draft['draft'] = False
                return draft

            with patch.object(release, 'ROOT', root), patch.object(release, 'request', side_effect=api), \
                 patch.object(release.subprocess, 'check_output', side_effect=['devmesh-sync', '0.6.12-1', 'amd64']), \
                 patch.dict(os.environ, {'GITHUB_REPOSITORY': 'owner/project'}):
                release.release('0.6.12', sha)
            self.assertFalse(draft['draft'])
            self.assertFalse(any(windows.name in url for url, _ in requests))

    def test_wrong_upload_hash_blocks_verification(self):
        with self.assertRaisesRegex(RuntimeError, 'do not match'):
            release.verify_assets({'assets': [
                {'name': 'setup.exe', 'size': 5, 'state': 'uploaded', 'digest': 'sha256:wrong'},
            ]}, {'setup.exe': (5, 'sha256:expected')})
