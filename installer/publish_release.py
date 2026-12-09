"""Validate and publish the installers produced by the same Actions run."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, method='GET', data=None, content_type='application/json', missing=False):
    if not url.startswith(('https://api.github.com/', 'https://uploads.github.com/')):
        raise RuntimeError('Unexpected GitHub API host')
    headers = {
        'Authorization': 'Bearer ' + os.environ['GH_TOKEN'],
        'Accept': 'application/vnd.github+json',
        'Content-Type': content_type,
        'X-GitHub-Api-Version': '2022-11-28',
    }
    if isinstance(data, dict):
        data = json.dumps(data).encode()
    try:
        with build_opener(NoRedirect()).open(Request(url, data, headers, method=method), timeout=600) as response:
            return None if response.status == 204 else json.load(response)
    except HTTPError as exc:
        if missing and exc.code == 404:
            return None
        raise RuntimeError(f'GitHub API returned HTTP {exc.code} for {method}') from None


def validate(version):
    if not re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', version):
        raise RuntimeError('Expected a version such as 0.6.12')
    if os.environ['GITHUB_REF'] != 'refs/heads/main':
        raise RuntimeError('Releases must be dispatched from main')
    sha = os.environ['GITHUB_SHA']
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip() != sha:
        raise RuntimeError('Checked-out commit does not match the workflow commit')
    for name, declaration in (
        ('gui.py', f"GUI_VERSION = '{version}'"),
        ('installer/devmesh.iss', f'#define MyVersion "{version}"'),
        ('installer/build_deb.py', f"VERSION = '{version}-1'"),
    ):
        if declaration not in (ROOT / name).read_text(encoding='utf-8').splitlines():
            raise RuntimeError(f'Release version mismatch in {name}')
    return sha


def asset_info(path):
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    return path.stat().st_size, f'sha256:{digest}'


def verify_assets(release, expected):
    actual = {a['name']: (a['size'], a.get('digest')) for a in release['assets'] if a['state'] == 'uploaded'}
    if actual != expected or len(release['assets']) != len(expected):
        raise RuntimeError('Release assets do not match the verified build')


def release(version, sha):
    directory = ROOT / 'release-assets'
    windows = directory / f'DevMeshSync-Setup-{version}-win-x64.exe'
    ubuntu = directory / f'devmesh-sync_{version}-1_amd64.deb'
    if set(directory.iterdir()) != {windows, ubuntu}:
        raise RuntimeError('Expected exactly the Windows and Ubuntu installers')
    with windows.open('rb') as stream:
        if stream.read(2) != b'MZ':
            raise RuntimeError('Invalid Windows installer')
    for field, expected in [('Package', 'devmesh-sync'), ('Version', version + '-1'), ('Architecture', 'amd64')]:
        if subprocess.check_output(['dpkg-deb', '--field', str(ubuntu), field], text=True).strip() != expected:
            raise RuntimeError(f'Ubuntu installer metadata mismatch: {field}')
    checksums = directory / 'SHA256SUMS.txt'
    files = [windows, ubuntu]
    checksums.write_text(''.join(f"{asset_info(p)[1].split(':')[1]}  {p.name}\n" for p in files), encoding='utf-8')
    files.append(checksums)
    expected = {p.name: asset_info(p) for p in files}

    api = 'https://api.github.com/repos/' + os.environ['GITHUB_REPOSITORY']
    tag = 'v' + version
    tag_url = f'{api}/git/ref/tags/{tag}'
    existing_tag = request(tag_url, missing=True)
    if existing_tag and (existing_tag['object']['type'], existing_tag['object']['sha']) != ('commit', sha):
        raise RuntimeError('Existing release tag is not a lightweight tag at the workflow commit')
    releases = []
    for page in range(1, 101):
        batch = request(f'{api}/releases?per_page=100&page={page}')
        releases.extend(item for item in batch if item['tag_name'] == tag)
        if len(batch) < 100:
            break
    else:
        raise RuntimeError('Release pagination limit reached')
    if len(releases) > 1:
        raise RuntimeError('Multiple releases use the requested tag')
    current = releases[0] if releases else request(f'{api}/releases', 'POST', {
        'tag_name': tag, 'target_commitish': sha, 'name': f'DevMesh Sync {version}',
        'draft': True, 'generate_release_notes': True,
    })
    if not current['draft']:
        if not existing_tag or current['prerelease']:
            raise RuntimeError('Unexpected published release')
        verify_assets(current, expected)
        print(current['html_url'])
        return
    if current['target_commitish'] != sha or current['prerelease']:
        raise RuntimeError('Existing draft does not match the workflow commit')
    existing = {a['name']: a for a in current['assets']}
    for name, item in existing.items():
        if name in expected and item['state'] == 'starter' and item['size'] == 0:
            continue
        if item['state'] != 'uploaded' or expected.get(name) != (item['size'], item.get('digest')):
            raise RuntimeError(f'Existing asset differs from the build: {name}')
    for path in files:
        item = existing.get(path.name)
        if item and item['state'] == 'starter':
            request(f"{api}/releases/assets/{item['id']}", 'DELETE')
        if item is None or item['state'] == 'starter':
            url = current['upload_url'].split('{', 1)[0] + '?' + urlencode({'name': path.name})
            request(url, 'POST', path.read_bytes(), 'application/octet-stream')
    release_url = f"{api}/releases/{current['id']}"
    current = request(release_url)
    if (current['tag_name'], current['target_commitish'], current['draft'], current['prerelease']) != (tag, sha, True, False):
        raise RuntimeError('Draft identity changed during staging')
    verify_assets(current, expected)
    current_tag = request(tag_url, missing=True)
    if current_tag and (current_tag['object']['type'], current_tag['object']['sha']) != ('commit', sha):
        raise RuntimeError('Release tag changed during staging')
    current = request(release_url, 'PATCH', {'draft': False})
    verify_assets(current, expected)
    published_tag = request(tag_url)['object']
    if (current['tag_name'], current['draft'], current['prerelease']) != (tag, False, False) or (
            published_tag['type'], published_tag['sha']) != ('commit', sha):
        raise RuntimeError('Published release verification failed')
    print(current['html_url'])


if __name__ == '__main__':
    version = os.environ['RELEASE_VERSION']
    sha = validate(version)
    if sys.argv[1:] == ['release']:
        release(version, sha)
    elif sys.argv[1:] != ['validate']:
        raise SystemExit('Expected validate or release')
