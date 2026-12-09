"""Console entrypoint: same engine, no system Python required."""
from pathlib import Path
import os
import sys


def main():
    directory = Path(sys.executable).resolve().parent / 'tools'
    os.environ['PATH'] = str(directory) + os.pathsep + os.environ.get('PATH', '')
    import codex_sync
    codex_sync._configure_cli_encoding()
    codex_sync.main()

if __name__ == '__main__':
    main()
