"""GUI WebDAV setup. Probes are read-only; folder creation is an explicit action.

Only the selected INI section is changed. Encrypted/ambiguous configurations
fail closed. rclone obscure is reversible, as required by rclone itself.
Credentials are never passed in argv or echoed in errors.
"""
from __future__ import annotations

import configparser
from contextlib import contextmanager
import json
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import subprocess
import tempfile
import uuid
import unicodedata
from urllib.parse import urlsplit

import codex_sync as engine
from gui_model import UIError, _configuration_lock


class RcloneError(UIError):
    """Only allowlisted categories reach the UI, never rclone/server output."""
    _MESSAGES = {
        'missing_folder': 'Папка не найдена или недоступна. Проверьте адрес WebDAV и выберите существующую папку на SSD либо создайте её отдельной кнопкой.',
        'auth': 'Сервер не принял логин или пароль WebDAV. Проверьте учётные данные.',
        'forbidden': 'У пользователя нет доступа к папке WebDAV. Проверьте права на сервере.',
        'tls': 'Не удалось проверить HTTPS-сертификат WebDAV. Проверьте адрес, срок действия сертификата и доверие к нему.',
        'network': 'Не удалось связаться с WebDAV. Проверьте адрес, сеть и доступность роутера.',
        'other': 'Не удалось выполнить операцию WebDAV. Проверьте параметры подключения и доступ к папке.',
    }

    def __init__(self, kind, returncode=None, location='folder'):
        self.kind = kind if kind in self._MESSAGES else 'other'
        self.returncode = returncode
        message = self._MESSAGES[self.kind]
        if self.kind == 'missing_folder' and location == 'root':
            message = 'Указанный адрес WebDAV не найден или недоступен. Проверьте полный HTTPS адрес сервиса, включая путь после имени сервера.'
        elif self.kind == 'missing_folder' and location == 'parent':
            message = 'Родительская папка не найдена или недоступна. Сначала выберите существующую родительскую папку на SSD.'
        if returncode is not None:
            message += f' Код rclone: {int(returncode)}.'
        super().__init__(message)


def _failure_kind(returncode, stderr):
    """Use output only for classification; retain no raw message on the error."""
    text = stderr.casefold() if isinstance(stderr, str) else ''
    if re.search(r'\b401\s+(?:unauthorized|authorization required)\b', text):
        return 'auth'
    if re.search(r'\b403\s+forbidden\b', text):
        return 'forbidden'
    if any(marker in text for marker in ('x509:', 'tls handshake', 'certificate signed by unknown authority',
                                          'certificate has expired', 'certificate verify failed')):
        return 'tls'
    if any(marker in text for marker in ('no such host', 'dial tcp', 'network is unreachable',
                                          'connection refused', 'connection reset', 'i/o timeout',
                                          'context deadline exceeded', 'request timed out')):
        return 'network'
    if returncode == 3:
        return 'missing_folder'
    return 'other'


def _run(args, input_text=None):
    try:
        result = subprocess.run(
            ['rclone', *args], input=input_text, capture_output=True, text=True,
            encoding='utf-8', errors='replace', timeout=35, shell=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    except subprocess.TimeoutExpired:
        raise RcloneError('network') from None
    except OSError:
        raise UIError('Не удалось запустить rclone. Проверьте установку приложения.') from None
    if result.returncode:
        # stdout/stderr may contain passwords, usernames or bearer tokens.
        raise RcloneError(_failure_kind(result.returncode, result.stderr), result.returncode)
    return result.stdout


def config_path():
    lines = _run(['config', 'file']).strip().splitlines()
    if not lines or not Path(lines[-1]).is_absolute():
        raise UIError('Не удалось определить файл настроек rclone.')
    path = Path(lines[-1])
    if path.is_symlink():
        raise UIError('Файл настроек rclone является ссылкой. Изменение отменено.')
    return path


def _read(path):
    if path.is_symlink():
        raise UIError('Файл настроек rclone является ссылкой. Изменение отменено.')
    return path.read_bytes() if path.exists() else None


def _parse(raw):
    parser = configparser.RawConfigParser(interpolation=None, strict=True)
    # rclone trims section-name whitespace. Normalize before strict duplicate
    # detection, otherwise [ remote ] could bypass a collision with remote.
    parser.SECTCRE = re.compile(r'\[[^\S\r\n]*(?P<header>[^\]\r\n]*?)[^\S\r\n]*\]')
    try:
        text = (raw or b'').decode('utf-8-sig')
        parser.read_string(text)
        if parser.defaults():
            raise ValueError('defaults')
    except (ValueError, configparser.Error):
        raise UIError('Файл rclone зашифрован или имеет неподдерживаемый формат. Существующие настройки не изменены.') from None
    return parser, text


def connection_defaults(path, name):
    parser, _ = _parse(_read(path))
    if not parser.has_section(name):
        return {}
    if parser.get(name, 'type', fallback='') != 'webdav':
        raise UIError('Это имя уже занято другим типом подключения. Выберите другое имя remote.')
    _compatible(parser[name])
    # Never return the password to a GUI field.
    return {key: parser.get(name, key, fallback='') for key in ('url', 'user')}


@dataclass(frozen=True)
class PreparedConnection:
    path: Path
    original: bytes | None = field(repr=False)
    content: bytes = field(repr=False)
    remote_root: str


def _compatible(values):
    if values.get('vendor', 'other') not in ('other', '') or values.get('bearer_token'):
        raise UIError('Требуется прямое WebDAV подключение с vendor=other и логином/паролем. Выберите новое имя remote.')
    if values.get('headers') or values.get('bearer_token_command'):
        raise UIError('Дополнительные заголовки и команды получения токена не поддерживаются движком. Создайте подключение с новым именем и логином/паролем.')
    if values.get('auth_redirect', '').strip().casefold() not in ('', 'false', '0', 'no', 'off'):
        raise UIError('Перенаправление авторизации не поддерживается. Укажите прямой HTTPS адрес WebDAV и новое имя подключения.')


def _target_identity(name, before, after):
    if before.get('url') == after.get('url') and before.get('user') == after.get('user'):
        return
    # Same name:path with a different endpoint must not reuse bisync history.
    for marker in (engine.APP_DIR / 'state').glob('*/initialized.json'):
        try:
            state = json.loads(marker.read_text(encoding='utf-8'))
            remote = state['remote']
            if not isinstance(remote, str):
                raise ValueError('remote')
        except (ValueError, KeyError, TypeError, OSError):
            raise UIError('Невозможно проверить прежнюю базу синхронизации. Для другого адреса или логина выберите новое имя remote.') from None
        if remote.startswith(name + ':'):
            raise UIError('У подключения есть прежняя база синхронизации. Для другого адреса или логина выберите новое имя remote и заново инициализируйте проекты.')


def prepare_connection(path, name, url, login, password, folder):
    name, url, login, folder = name.strip(), url.strip(), login.strip(), folder.strip()
    if any(any(ord(c) < 32 or ord(c) == 127 for c in value)
           for value in (name, url, login, password, folder)):
        raise UIError('Поля подключения не должны содержать управляющие символы.')
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme == 'https' and parsed.hostname and parsed.port != 0
                 and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment
                 and not any(c.isspace() for c in url))
    except ValueError:
        valid = False
    root = name + ':' + folder
    if engine.DRIVE_LETTER_REMOTE_RE.match(root):
        raise UIError(engine.DRIVE_LETTER_REMOTE_ERROR)
    if not valid or not engine.SLUG.fullmatch(name) or not engine.REMOTE_ROOT_RE.fullmatch(root) or not login:
        raise UIError('Укажите HTTPS URL без пароля и параметров, имя remote и папку (латиница, цифры, - и _), а также логин.')
    if any((key.upper().startswith('RCLONE_CONFIG_') and key.upper() != 'RCLONE_CONFIG_PASS')
           or key.upper().startswith('RCLONE_WEBDAV_')
           for key in os.environ):
        raise UIError('Параметры remote переопределены переменными RCLONE_CONFIG_*/RCLONE_WEBDAV_*. Уберите переопределения перед настройкой в GUI.')
    path = Path(path)
    original = _read(path)
    parser, text = _parse(original)
    existing = parser.has_section(name)
    if existing and parser.get(name, 'type', fallback='') != 'webdav':
        raise UIError('Имя remote занято другим типом хранилища. Выберите новое имя.')
    values = dict(parser.items(name)) if existing else {}
    if existing:
        _compatible(values)
    _target_identity(name, values, {'url': url, 'user': login})
    if password:
        obscured = _run(['obscure', '-'], input_text=password + '\n').strip()
        if not re.fullmatch(r'[A-Za-z0-9_-]+', obscured):
            raise UIError('rclone вернул некорректный результат обработки пароля.')
    else:
        obscured = values.get('pass', '')
        if not obscured:
            raise UIError('Введите пароль для нового подключения.')
        # Do not silently send an existing credential to a different endpoint/user.
        if values.get('url', '') != url or values.get('user', '') != login:
            raise UIError('При смене адреса или логина введите пароль заново.')
    values.update(type='webdav', url=url, user=login)
    values.setdefault('vendor', 'other')
    values['pass'] = obscured
    newline = '\r\n' if '\r\n' in text else '\n'
    section = '[' + name + ']' + newline + ''.join(f'{k} = {v}{newline}' for k, v in values.items())
    if existing:
        pattern = re.compile(r'^\[[^\S\r\n]*' + re.escape(name) + r'[^\S\r\n]*\][^\n]*(?:\n|$).*?(?=^\[|\Z)', re.M | re.S)
        updated, count = pattern.subn(lambda _: section + newline, text)
        if count != 1:
            raise UIError('Неоднозначный раздел rclone. Изменение отменено.')
    else:
        updated = text + (newline if text and not text.endswith('\n') else '') + section
    return PreparedConnection(path, original, updated.encode('utf-8'), root)


def _private_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != 'nt':
            temp.chmod(0o600)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def _trial_config(prepared):
    # TemporaryDirectory is private (0700 on Unix; user TEMP ACL on Windows).
    with tempfile.TemporaryDirectory(prefix='devmesh-webdav-') as directory:
        trial = Path(directory) / 'rclone.conf'
        _private_write(trial, prepared.content)
        yield trial


def _probe_args(trial):
    return ['--config', str(trial), '--contimeout', '10s', '--timeout', '15s',
            '--retries', '1', '--low-level-retries', '1', '--webdav-auth-redirect=false']


def _remote_parts(prepared):
    if isinstance(prepared.remote_root, str) and engine.DRIVE_LETTER_REMOTE_RE.match(prepared.remote_root):
        raise UIError(engine.DRIVE_LETTER_REMOTE_ERROR)
    if not isinstance(prepared.remote_root, str) or not engine.REMOTE_ROOT_RE.fullmatch(prepared.remote_root):
        raise UIError('Некорректный путь папки SSD. Выберите папку с допустимым именем.')
    return prepared.remote_root.split(':', 1)


def check_connection(prepared):
    """Verify only the selected folder: root access is not required."""
    _remote_parts(prepared)
    with _trial_config(prepared) as trial:
        _run(['lsf', prepared.remote_root, '--max-depth', '1', *_probe_args(trial)])
    return True


def list_remote_folders(prepared, parent=''):
    """List one level without writes; unsupported names cannot become parents."""
    name, _ = _remote_parts(prepared)
    if not isinstance(parent, str) or (parent and not engine.REMOTE_ROOT_RE.fullmatch(name + ':' + parent)):
        raise UIError('Недопустимая родительская папка SSD.')
    with _trial_config(prepared) as trial:
        try:
            raw = _run(['lsjson', name + ':' + parent, '--dirs-only', '--max-depth', '1', *_probe_args(trial)])
        except RcloneError as exc:
            if exc.kind == 'missing_folder' and not parent:
                raise RcloneError(exc.kind, exc.returncode, location='root') from None
            raise
    try:
        if len(raw) > 1024 * 1024:
            raise ValueError('oversized listing')
        data = json.loads(raw)
        if not isinstance(data, list) or len(data) > 500:
            raise ValueError('invalid listing')
        folders = []
        names = set()
        for row in data:
            if not isinstance(row, dict) or row.get('IsDir') is not True:
                raise ValueError('invalid folder')
            folder = row.get('Name')
            if (not isinstance(folder, str) or not folder or folder in ('.', '..')
                    or any(c in folder for c in ('/', '\\'))
                    or any(unicodedata.category(c).startswith('C') for c in folder)
                    or row.get('Path') != folder or folder in names):
                raise ValueError('unsafe folder')
            names.add(folder)
            path = parent + '/' + folder if parent else folder
            folders.append({'name': folder, 'path': path,
                            'supported': bool(engine.REMOTE_ROOT_RE.fullmatch(name + ':' + path))})
    except (ValueError, TypeError):
        raise UIError('Сервер вернул неподдерживаемый список папок. Выберите папку вручную или уточните адрес WebDAV.') from None
    return sorted(folders, key=lambda folder: folder['name'].casefold())


def discover_projects(prepared, configured=()):
    """Read initialized SSD projects using unsaved, validated GUI credentials."""
    _remote_parts(prepared)
    cfg = engine.safe_config({'version': 3, 'remote_root': prepared.remote_root,
                              'projects': list(configured)})
    with _trial_config(prepared) as trial:
        def read(*args):
            try:
                return _run([*args, *_probe_args(trial)])
            except RcloneError as exc:
                # Engine discovery skips missing/unreadable project metadata;
                # root listing failures still propagate before its probe loop.
                raise engine.SyncError(str(exc)) from None
        return engine.discover_remote_projects(cfg, reader=read)


def create_remote_folder(prepared):
    """Explicit action only; never called by checking or saving settings.

    No project files, manifests or sync state are created here. Checking the
    parent first prevents ordinary recursive creation of intermediate folders.
    """
    name, folder = _remote_parts(prepared)
    try:
        return check_connection(prepared)
    except RcloneError as exc:
        if exc.kind != 'missing_folder':
            raise
    parent = folder.rpartition('/')[0]
    with _trial_config(prepared) as trial:
        try:
            _run(['lsf', name + ':' + parent, '--max-depth', '1', *_probe_args(trial)])
        except RcloneError as exc:
            if exc.kind == 'missing_folder':
                raise RcloneError(exc.kind, exc.returncode, location='parent') from None
            raise
        _run(['mkdir', prepared.remote_root, *_probe_args(trial)])
    return check_connection(prepared)


def commit_connection(prepared, save_app):
    """Compare-and-swap, private backup, and rollback on app save failure.

    Serializes DevMesh GUI writers using an OS lock. External
    rclone editors do not honor it; compare again immediately before replace.
    """
    path = prepared.path
    path.parent.mkdir(parents=True, exist_ok=True)
    with _configuration_lock(path):
        if _read(path) != prepared.original:
            raise UIError('Настройки rclone изменены другим процессом. Откройте мастер заново.')
        name = prepared.remote_root.split(':', 1)[0]
        previous, _ = _parse(prepared.original)
        updated, _ = _parse(prepared.content)
        _target_identity(name, previous[name] if previous.has_section(name) else {}, updated[name])
        if prepared.original is not None and prepared.original != prepared.content:
            backup = path.with_name(path.name + '.backup-' + uuid.uuid4().hex)
            _private_write(backup, prepared.original)
        if _read(path) != prepared.original:
            raise UIError('Настройки rclone изменились во время сохранения.')
        _private_write(path, prepared.content)
        try:
            return save_app()
        except Exception:
            if _read(path) != prepared.content:
                raise UIError('Настройки приложения не сохранены; rclone изменён другим процессом. Восстановите резервную копию вручную.') from None
            if prepared.original is None:
                path.unlink()
            else:
                _private_write(path, prepared.original)
            raise
