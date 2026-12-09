"""Download *pinned* official rclone build; verify BEFORE extracting."""
from __future__ import annotations
import hashlib
import io
import subprocess
import tempfile
from pathlib import Path
import sys
import urllib.request
import zipfile

VERSION = '1.75.2'
CHECKSUMS = {
    'windows-amd64': '8a9db2bad1dc79a65b3348fd857069598e2aab7cf4d118b77b1df23055aff818',
    'linux-amd64': '349ac8fba6ff65d6247043f1750cdcb518ec5d500ef91463a10d37c0ccdf3702',
}
BASE = f'https://github.com/rclone/rclone/releases/download/v{VERSION}/'


def extract_verified_archive(data: bytes, target: str, directory: Path) -> Path:
    expected = CHECKSUMS[target]
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise ValueError(f'rclone SHA-256 mismatch for {target}: expected {expected}; got {actual}')
    binary = 'rclone.exe' if target.startswith('windows') else 'rclone'
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        matches = [x for x in archive.namelist() if x.endswith('/' + binary)]
        if len(matches) != 1:
            raise ValueError('rclone archive is missing a single executable')
        directory.mkdir(parents=True, exist_ok=True)
        dest = directory / binary
        dest.write_bytes(archive.read(matches[0]))
        if target.startswith('linux'):
            dest.chmod(0o755)
        return dest


def download(target: str, directory: Path) -> Path:
    if target not in CHECKSUMS:
        raise ValueError(f'Unsupported target: {target}')
    name = f'rclone-v{VERSION}-{target}.zip'
    url = BASE + name
    print(f'Downloading official rclone {VERSION} for {target}...', flush=True)
    try:
        request = urllib.request.Request(url, headers={'User-Agent':'DevMeshSync-build/0.6.6'})
        with urllib.request.urlopen(request, timeout=120) as response:
            data = response.read(65_000_000 + 1)
    except OSError as exc:
        # GitHub Actions runners include gh CLI. Authenticated release API
        # is a fallback when the asset CDN refuses direct automation.
        print(f'Direct download failed ({exc}); trying GitHub release API.', flush=True)
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(['gh', 'release', 'download', f'v{VERSION}',
                            '--repo', 'rclone/rclone', '--pattern', name,
                            '--dir', tmp], check=True, timeout=180)
            data = (Path(tmp) / name).read_bytes()
    if len(data) > 65_000_000:
        raise ValueError('Unexpectedly large rclone archive')
    return extract_verified_archive(data, target, directory)

if __name__ == '__main__':
    platform=sys.argv[1]
    target_dir=Path(sys.argv[2])
    print(download(platform,target_dir))
