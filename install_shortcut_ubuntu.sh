#!/usr/bin/env bash
# Install DevMesh Sync shortcuts for current Ubuntu user (no root required).
set -euo pipefail
APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
LAUNCHER="$APP_DIR/start_gui_ubuntu.sh"
if [[ ! -f "$LAUNCHER" ]]; then
    printf 'ERROR: start_gui_ubuntu.sh not found in %s\n' "$APP_DIR" >&2
    exit 1
fi
chmod u+x "$LAUNCHER"
APP_MENU="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$APP_MENU"
DESKTOP_DIR=""
if command -v xdg-user-dir >/dev/null 2>&1; then
    DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
fi
if [[ -z "$DESKTOP_DIR" || "$DESKTOP_DIR" == "$HOME" ]]; then
    if [[ -d "$HOME/Рабочий стол" ]]; then
        DESKTOP_DIR="$HOME/Рабочий стол"
    else
        DESKTOP_DIR="$HOME/Desktop"
    fi
fi
mkdir -p "$DESKTOP_DIR"
python3 - "$APP_DIR" "$LAUNCHER" "$APP_MENU/devmesh-sync.desktop" "$DESKTOP_DIR/devmesh-sync.desktop" <<'PY'
import os
from pathlib import Path
import sys

app_dir, launcher, menu_file, desktop_file = map(Path, sys.argv[1:])
if not (app_dir / 'assets/branding/devmesh-sync.svg').is_file():
    raise SystemExit('DevMesh Sync icon is missing from the application folder')

def desktop_exec_quote(value: str) -> str:
    # Desktop Entry Specification: characters with special meaning in Exec
    # must be escaped within quoted arguments.
    return '"' + ''.join('\\' + ch if ch in '\\"$`' else ch for ch in value) + '"'

entry = '\n'.join((
    '[Desktop Entry]',
    'Version=1.0',
    'Type=Application',
    'Name=DevMesh Sync',
    'Comment=Project synchronization for Windows and Ubuntu',
    'Comment[ru]=Синхронизация проектов через Keenetic WebDAV',
    'Exec=' + desktop_exec_quote(str(launcher)),
    'Path=' + str(app_dir),
    'Icon=' + str(app_dir / 'assets' / 'branding' / 'devmesh-sync.svg'),
    'Terminal=false',
    'Categories=Development;Utility;',
    'StartupNotify=true',
    'StartupWMClass=devmesh-sync',
    '',
))
for file in (menu_file, desktop_file):
    file.write_text(entry, encoding='utf-8')
    file.chmod(0o755)
PY
# On GNOME with desktop icons, mark the user-created launcher as trusted.
if command -v gio >/dev/null 2>&1; then
    gio set "$DESKTOP_DIR/devmesh-sync.desktop" metadata::trusted true >/dev/null 2>&1 || true
fi
printf 'DevMesh Sync shortcut installed:\n  Applications: %s\n  Desktop: %s\n' \
    "$APP_MENU/devmesh-sync.desktop" "$DESKTOP_DIR/devmesh-sync.desktop"
