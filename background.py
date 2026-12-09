"""GUI timer preferences and user-owned login startup; no transfer scheduling."""
import json
import os
from pathlib import Path
import subprocess
import sys

import codex_sync as engine

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
RUN_NAME = 'DevMeshSync'
OWNER = 'X-DevMesh-Autostart=true'


def _preferences(enabled, minutes):
    if type(enabled) is not bool or type(minutes) is not int or not 5 <= minutes <= 1440:
        raise engine.SyncError('Некорректные настройки фоновой синхронизации')
    return {'enabled': enabled, 'minutes': minutes}


def load_preferences(path):
    if not path.exists():
        return _preferences(False, 10)
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return _preferences(value['enabled'], value['minutes'])
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise engine.SyncError('Не удалось прочитать настройки фоновой синхронизации') from exc


def save_preferences(path, *, enabled, minutes):
    engine.atomic_json(path, _preferences(enabled, minutes))


def startup_command():
    if getattr(sys, 'frozen', False):
        return [str(Path(sys.executable).resolve()), '--background']
    interpreter = Path(sys.executable).resolve()
    if sys.platform == 'win32':
        interpreter = interpreter.with_name('pythonw.exe')
    return [str(interpreter), str(Path(__file__).with_name('gui.py')), '--background']


def autostart_path():
    base = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config')))
    if not base.is_absolute():
        base = Path.home() / '.config'
    return base / 'autostart' / 'devmesh-sync.desktop'


def _command():
    argv = startup_command()
    if any(any(ord(c) < 32 or ord(c) == 127 for c in arg) for arg in argv):
        raise engine.SyncError('Путь автозапуска содержит недопустимые символы')
    return argv


def _registry_value(registry):
    try:
        with registry.OpenKey(registry.HKEY_CURRENT_USER, RUN_KEY, 0, registry.KEY_READ) as key:
            value, kind = registry.QueryValueEx(key, RUN_NAME)
            return value, kind
    except FileNotFoundError:
        return None


def autostart_enabled():
    if sys.platform == 'win32':
        import winreg
        return _registry_value(winreg) == (subprocess.list2cmdline(_command()), winreg.REG_SZ)
    if sys.platform.startswith('linux'):
        path = autostart_path()
        if not path.exists():
            return False
        text = _read_desktop(path)
        return OWNER in text.splitlines() and 'Hidden=true' not in text.splitlines()
    return False


def _read_desktop(path):
    try:
        return path.read_text(encoding='utf-8')
    except UnicodeError as exc:
        raise engine.SyncError('Файл автозапуска повреждён; он сохранён без изменений') from exc


def _desktop_quote(arg):
    for old, new in (('\\', '\\\\'), ('"', '\\"'), ('`', '\\`'), ('$', '\\$'), ('%', '%%')):
        arg = arg.replace(old, new)
    # Desktop-entry string escaping precedes Exec argument unquoting.
    return '"' + arg.replace('\\', '\\\\') + '"'


def set_autostart(enabled):
    argv = _command()
    if sys.platform == 'win32':
        import winreg
        command = subprocess.list2cmdline(argv)
        current = _registry_value(winreg)
        if current is not None and current != (command, winreg.REG_SZ):
            raise engine.SyncError('Запись автозапуска DevMeshSync занята другой командой; она сохранена')
        if enabled:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, command)
        elif current is not None:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, RUN_NAME)
        return
    if not sys.platform.startswith('linux'):
        raise engine.SyncError('Автозапуск поддерживается в Windows и Ubuntu')
    path = autostart_path()
    if path.is_symlink() or (path.exists() and OWNER not in _read_desktop(path).splitlines()):
        raise engine.SyncError('Файл автозапуска занят другой программой; он сохранён')
    if not enabled:
        path.unlink(missing_ok=True)
        return
    text = ('[Desktop Entry]\nType=Application\nName=DevMesh Sync\nTerminal=false\n'
            + OWNER + '\nExec=' + ' '.join(_desktop_quote(arg) for arg in argv)
            + '\nX-GNOME-Autostart-enabled=true\n')
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + os.urandom(8).hex() + '.tmp')
    try:
        with temp.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(text)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
