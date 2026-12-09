#!/usr/bin/env python3
"""Build-only tool. Run only after all release files and logs are finalized."""
from pathlib import Path
import hashlib
root=Path(__file__).parent
skip={'__pycache__','.pytest_cache','.git','.venv','releases'}
files=sorted(p for p in root.rglob('*') if p.is_file() and p.name!='RELEASE_SHA256.txt' and not any(x in skip for x in p.relative_to(root).parts))
(root/'RELEASE_SHA256.txt').write_text(''.join(f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(root).as_posix()}\n' for p in files),encoding='utf-8')
print(f'{len(files)} hashes generated')
