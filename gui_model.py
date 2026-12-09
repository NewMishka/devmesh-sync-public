"""Testable, Qt-independent presentation layer for Codex Keenetic Sync.

Never launches the sync engine itself. GUI uses QProcess to run the existing CLI.
Settings writes are optimistic and atomic, and do not store WebDAV credentials.
"""
from __future__ import annotations

import copy
import csv
import io
import contextlib
import os
import time
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Optional

import codex_sync as engine


class UIError(Exception):
    pass


@dataclass(frozen=True)
class ProjectView:
    name: str
    local: str
    remote: str
    status: str
    conflict_count: int
    initialized: bool = False


def schedule_state():
    """Read the native scheduler without changing it; any ambiguity stays unknown."""
    if os.name == 'nt':
        args = ['schtasks.exe', '/Query', '/TN', 'CodexKeeneticSync', '/XML']
    elif sys.platform.startswith('linux'):
        args = ['systemctl', '--user', 'show', 'codex-keenetic-sync.timer',
                '--property=LoadState,UnitFileState,ActiveState']
    else:
        return None
    try:
        options = {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)} if os.name == 'nt' else {}
        result = subprocess.run(args, capture_output=True, timeout=3, **options)
        if result.returncode != 0:
            if os.name == 'nt':
                # A failed named query also means "absent" on Windows, but may
                # mean access denied. Only successful enumeration proves absence.
                listing = subprocess.run(['schtasks.exe', '/Query', '/FO', 'CSV', '/NH'],
                                         capture_output=True, timeout=3, **options)
                if listing.returncode == 0:
                    raw = listing.stdout
                    text = raw.decode('utf-8', errors='replace') if isinstance(raw, bytes) else raw
                    rows = [row for row in csv.reader(io.StringIO(text)) if row]
                    if not rows or any(len(row) != 3 for row in rows):
                        return None
                    names = [row[0].lstrip('\\').casefold() for row in rows]
                    if 'codexkeeneticsync' not in names:
                        return False
            return None
        if os.name == 'nt':
            root = ET.fromstring(result.stdout)
            enabled = root.find('{*}Settings/{*}Enabled')
            if enabled is not None and enabled.text in ('true', 'false'):
                return enabled.text == 'true'
            return None
        output = result.stdout.decode('utf-8') if isinstance(result.stdout, bytes) else result.stdout
        values = dict(line.split('=', 1) for line in output.splitlines() if '=' in line)
        if values.get('LoadState') == 'not-found':
            return False
        if values.get('LoadState') == 'loaded':
            pair = values.get('UnitFileState'), values.get('ActiveState')
            if pair == ('enabled', 'active'):
                return True
            if pair == ('disabled', 'inactive'):
                return False
    except (OSError, subprocess.TimeoutExpired, ValueError, ET.ParseError):
        pass
    return None


def read_settings():
    """Return validated config and digest, read-only; missing config is normal."""
    target = engine.CONFIG
    if not target.is_file():
        return None, None
    try:
        raw = target.read_bytes()
        data = json.loads(raw.decode('utf-8'))
        if not isinstance(data, dict):
            raise UIError("Корневой элемент config.json должен быть JSON-объектом")
        engine.safe_config(data)
    except (OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError, engine.SyncError) as exc:
        raise UIError(f"Конфигурация повреждена или несовместима: {exc}") from exc
    return data, hashlib.sha256(raw).hexdigest()


def validate_settings(remote_root: str, projects: list[dict]):
    cfg = {"version": 3, "remote_root": remote_root.strip(), "projects": projects}
    try:
        engine.safe_config(cfg)
    except (engine.SyncError, OSError, ValueError) as exc:
        raise UIError(str(exc)) from exc
    return cfg


def canonical_project(name: str, local: str):
    try:
        path = engine.safe_local(local)
    except (engine.SyncError, OSError, ValueError) as exc:
        raise UIError(str(exc)) from exc
    if not path.is_dir():
        raise UIError("Локальный каталог должен существовать. Для восстановления из SSD создайте пустую папку самостоятельно.")
    return {"name": name.strip(), "local": str(path)}


def proposed_project_name(path: str):
    base = re.sub(r'[^A-Za-z0-9_-]', '-', Path(path).name).strip('-')[:35]
    return base or 'Project'


@contextlib.contextmanager
def _configuration_lock(target=None):
    """Process-wide OS advisory lock. Released by the OS on crash.

    This prevents multiple GUI instances from losing updates. CLI writers that
    do not participate in this protocol remain an external limitation.
    """
    target = target if target is not None else engine.CONFIG
    lock_path = target.with_name(target.name + '.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+b') as f:
        if os.name == 'nt':
            import msvcrt
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                f.write(b'0'); f.flush()
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise UIError('Настройки уже сохраняет другой экземпляр приложения') from exc
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise UIError('Настройки уже сохраняет другой экземпляр приложения') from exc
            try:
                yield
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def save_settings(cfg, expected_digest: Optional[str]):
    """Atomic, cross-GUI compare-and-swap with backup and fail-closed errors."""
    engine.safe_config(cfg)
    with _configuration_lock():
        current, actual = read_settings()
        if actual != expected_digest:
            raise UIError('Настройки изменены другим процессом. Обновите окно перед сохранением.')
        if current == cfg:
            return read_settings()
        if actual is not None:
            stamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
            backup = engine.CONFIG.with_name(f'config.backup-{stamp}.json')
            try:
                shutil.copy2(engine.CONFIG, backup)
                if os.name != 'nt':
                    backup.chmod(0o600)
            except OSError as exc:
                raise UIError(f'Не удалось создать резервную копию настроек: {exc}') from exc
        # Recheck inside the lock: prevents an external direct editor which
        # changed the file while backup was being prepared from being ignored.
        _, checked = read_settings()
        if checked != actual:
            raise UIError('Настройки изменились во время сохранения. Повторите после обновления.')
        try:
            digest = engine.atomic_json(engine.CONFIG, cfg)
        except OSError as exc:
            raise UIError(f'Не удалось сохранить настройки: {exc}') from exc
        # No fallible filesystem read after committing: callers may roll back
        # a companion rclone write when saving raises. Digest is computed on
        # the temporary JSON bytes before atomic_json replaces the old file.
        return copy.deepcopy(cfg), digest


def add_project(cfg, name, local):
    project = canonical_project(name, local)
    return validate_settings(cfg['remote_root'], [*copy.deepcopy(cfg['projects']), project])


def attach_discovered_project(cfg, name: str, local: str, discovered: list[str]):
    """Register an SSD project only after explicit approval in the GUI.

    Do not create a directory, copy data, or initialize a baseline. Empty or
    absent local directories are allowed; non-empty directories are rejected
    to prevent two divergent versions from being silently merged.
    """
    if name not in discovered or not engine.SLUG.fullmatch(name):
        raise UIError('Проект не подтверждён результатом актуального поиска на SSD')
    try:
        directory = engine.safe_local(local)
        if directory.exists() and (not directory.is_dir() or any(directory.iterdir())):
            raise UIError('Каталог назначения не пуст. Выберите новый или пустой каталог')
    except (OSError, engine.SyncError) as exc:
        raise UIError(f'Недопустимый каталог назначения: {exc}') from exc
    return validate_settings(cfg['remote_root'],
                             [*copy.deepcopy(cfg['projects']), {"name": name, "local": str(directory),
                                                               "initial_source": "remote"}])


def remove_project(cfg, name):
    # Match the existing CLI invariant: cannot remove last project.
    if len(cfg['projects']) < 2:
        raise UIError("Нельзя удалить последний проект; используйте мастер полной настройки.")
    if name not in [p['name'] for p in cfg['projects']]:
        raise UIError("Проект не найден")
    return validate_settings(cfg['remote_root'], [p for p in cfg['projects'] if p['name'] != name])


def _local_state_status(local: Path, remote: str, state: Path) -> str:
    """Single source of truth shared by GUI and CLI; never writes state."""
    return engine.local_baseline_status(local, remote, state)


def scan_snapshot(cfg):
    """Read-only status and conflict inventory in one pass per project."""
    if cfg is None:
        return [], {}
    views, conflicts = [], {}
    for p in cfg['projects']:
        try:
            local, remote, state = engine.project_state(cfg, p, read_only=True)
            status = _local_state_status(local, remote, state)
            found = engine.project_conflicts(local, max_results=100) if local.is_dir() else []
            conflicts[p['name']] = found
            views.append(ProjectView(p['name'], str(local), remote, status, len(found),
                                     (state / 'initialized.json').is_file()))
        except (engine.SyncError, OSError, ValueError) as exc:
            conflicts[p['name']] = []
            views.append(ProjectView(p['name'], p['local'], engine.project_remote(cfg, p), f'Ошибка: {exc}', 0))
    return views, conflicts


def project_views(cfg):
    return scan_snapshot(cfg)[0]


def command_args(action, *, project='all', jobs=1, source=None, minutes=10, apply=False, acknowledged=False):
    """Allowlisted mapping; never interpolate paths or secrets into a shell."""
    if action in ('status', 'doctor', 'history'):
        return [action] + (['--project', project] if action == 'history' else [])
    if action == 'doctor-online':
        return ['connection-check']
    if action == 'history-online':
        return ['history', '--project', project, '--online']
    if action == 'plan':
        return ['plan', '--project', project]
    if action in ('run', 'preview'):
        if not isinstance(jobs, int) or jobs not in (1, 2, 3):
            raise UIError('Число параллельных заданий: 1–3')
        return ['run', '--project', project, '--jobs', str(jobs)] + (['--dry-run'] if action == 'preview' else [])
    if action in ('init-plan', 'init-apply'):
        if project == 'all':
            raise UIError('Первый запуск выполняется для одного проекта')
        if action == 'init-plan':
            return ['init', '--project', project]
        if source not in ('local', 'remote') or not acknowledged:
            raise UIError('Для инициализации нужно выбрать источник и подтвердить бэкапы')
        return ['init', '--project', project, '--source', source, '--apply']
    if action == 'check':
        return ['check', '--project', project]
    if action == 'lock-test':
        if not acknowledged or project == 'all':
            raise UIError('Для теста блокировки выберите проект и подтвердите операцию')
        return ['check', '--project', project, '--lock-test']
    if action == 'schedule-install':
        if not isinstance(minutes, int) or not 5 <= minutes <= 1440:
            raise UIError('Интервал расписания 5–1440 минут')
        return ['schedule', 'install', '--minutes', str(minutes)]
    if action == 'schedule-remove':
        return ['schedule', 'remove']
    if action in ('filters-upgrade', 'rebaseline', 'publish-legacy'):
        if project == 'all':
            raise UIError('Миграция выполняется для одного проекта')
        args = [action, '--project', project]
        if action == 'rebaseline' and source:
            if source not in ('local', 'remote'):
                raise UIError('Неверное направление инициализации')
            args.extend(['--source', source])
        if apply:
            if not acknowledged:
                raise UIError('Не подтверждена независимая резервная копия обеих сторон')
            args.extend(['--apply', '--ack-backup'])
        return args
    if action == 'selftest':
        return ['selftest']
    raise UIError('Недопустимое действие')
