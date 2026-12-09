#!/usr/bin/env python3
"""Verify all release files by SHA-256 without third-party packages.

Exit nonzero for a missing, modified or extra file. This command does not
read or modify the user's application state or WebDAV server.
"""
from pathlib import Path
import hashlib
import sys


def verify(root: Path) -> tuple[int, list[str]]:
    manifest = root / 'RELEASE_SHA256.txt'
    if not manifest.is_file():
        return 1, ['Missing RELEASE_SHA256.txt']
    expected = {}
    errors = []
    for ln in manifest.read_text(encoding='utf-8').splitlines():
        if not ln.strip():
            continue
        try:
            digest, name = ln.split('  ', 1)
            path = (root / name).resolve()
            if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                raise ValueError('bad digest')
            if not path.is_relative_to(root.resolve()) or name in expected:
                raise ValueError('duplicate or escaped path')
            expected[name] = digest
        except ValueError:
            errors.append(f'Invalid manifest entry: {ln[:150]}')
    actual = {}
    for file in root.rglob('*'):
        if file.is_file() and file.name != 'RELEASE_SHA256.txt':
            if any(segment in {'.git', '.venv', '__pycache__', '.pytest_cache', 'releases'} for segment in file.relative_to(root).parts):
                continue
            rel = file.relative_to(root).as_posix()
            actual[rel] = hashlib.sha256(file.read_bytes()).hexdigest()
    for name in sorted(set(expected) | set(actual)):
        if name not in expected:
            errors.append(f'Extra file: {name}')
        elif name not in actual:
            errors.append(f'Missing file: {name}')
        elif actual[name] != expected[name]:
            errors.append(f'Wrong SHA-256: {name}')
    return len(errors), errors


if __name__ == '__main__':
    root = Path(__file__).resolve().parent
    count, errors = verify(root)
    if errors:
        print('\n'.join(errors), file=sys.stderr)
        sys.exit(1)
    print(f'OK: {len((root / "RELEASE_SHA256.txt").read_text().splitlines())} release files verified')
