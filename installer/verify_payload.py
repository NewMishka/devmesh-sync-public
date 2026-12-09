"""Check the installed payload against the bundle; never follow nested links."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import stat


def snapshot(root: Path) -> dict[str, tuple]:
    root = Path(root)
    if not root.is_dir():
        raise ValueError(f'Payload directory does not exist: {root}')
    entries = {}

    def fail(error):
        raise error

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        for name in sorted(dirs + files):
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            metadata = path.lstat()
            mode = stat.S_IMODE(metadata.st_mode) if os.name != 'nt' else 0
            if stat.S_ISLNK(metadata.st_mode):
                entries[relative] = ('link', os.readlink(path))
            elif stat.S_ISDIR(metadata.st_mode):
                entries[relative] = ('directory', mode)
            elif stat.S_ISREG(metadata.st_mode):
                digest = hashlib.sha256()
                with path.open('rb') as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b''):
                        digest.update(block)
                entries[relative] = ('file', mode, metadata.st_size, digest.hexdigest())
            else:
                raise ValueError(f'Unsupported payload entry: {relative}')
    return entries


def verify_payload(source: Path, installed: Path) -> list[str]:
    expected = snapshot(source)
    if not any(entry[0] == 'file' for entry in expected.values()):
        raise ValueError('Expected payload is empty')
    actual = snapshot(installed)
    # Installers may add their own uninstall metadata. Every bundled entry is
    # mandatory, including empty directories, links and executable permissions.
    return [f'Missing or changed payload: {name}' for name, entry in expected.items()
            if actual.get(name) != entry]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('installed', type=Path)
    args = parser.parse_args(argv)
    try:
        errors = verify_payload(args.source, args.installed)
        if errors:
            print('\n'.join(errors))
            return 1
        entries = snapshot(args.source)
        files = [(entry[2], name) for name, entry in entries.items() if entry[0] == 'file']
        print(f'Verified {len(entries)} payload entries; {sum(size for size, _ in files)} bytes')
        for size, name in sorted(files, reverse=True)[:10]:
            print(f'  {size:>12}  {name}')
        return 0
    except (OSError, ValueError) as error:
        print(f'Payload verification failed: {error}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
