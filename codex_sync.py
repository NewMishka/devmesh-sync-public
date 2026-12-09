#!/usr/bin/env python3
"""DevMesh Sync: conservative rclone bisync orchestration.

Python stdlib only. Sync engine is rclone; this program never implements
filesystem reconciliation itself. This is not a substitute for backups.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import datetime as dt
from concurrent.futures import ThreadPoolExecutor, as_completed
import getpass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import signal
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET

VERSION = "0.6.5"
ROOT = Path(__file__).resolve().parent
HOME = Path.home()
APP_DIR = Path(os.environ.get("CODEX_SYNC_HOME", HOME / ".codex-keenetic-sync")).expanduser()
CONFIG = APP_DIR / "config.json"
FILTERS = ROOT / "filters.txt"
MARKER = "RCLONE_TEST"
LOCK = ".codex-sync.lock"
MANIFEST = ".codex-sync-manifest.json"
# Published OUTSIDE each synced project so existing filters/baselines stay unchanged.
READY_SUBDIR = "_Ready"
READY_FORMAT = 1
LEGACY_V05_FILTER_SHA256 = "cac35ff83500a4cd14486dbcadd4b7339fee7cbfa74c3210381b122c61fcf80b"
SLUG = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}\Z")
# rclone interprets single ASCII letters followed by ':' as local drives on
# Windows, even if the config contains a WebDAV section with that name. Reject
# them on both platforms so configurations remain portable and fail closed.
DRIVE_LETTER_REMOTE_RE = re.compile(r"[A-Za-z]:")
DRIVE_LETTER_REMOTE_ERROR = 'Имя подключения не может состоять из одной латинской буквы: Windows воспринимает его как диск. Выберите другое имя, например keenetic.'
REMOTE_ROOT_RE = re.compile(r"(?![A-Za-z]:)([A-Za-z0-9_-]+):([A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*)\Z")


class SyncError(Exception):
    pass


def abort(msg: str):
    raise SyncError(msg)


def process_timeout(args, capture=False):
    """Finite process deadlines; do not turn an offline scheduler into a hung job.

    These are *elapsed* deadlines, not inactivity timers. An overdue rclone
    process is terminated by subprocess.run; subsequent bisync must recover
    from its recorded state (never silently reinitialize it).
    """
    if capture:
        return 120
    if len(args) >= 2 and str(args[0]).lower().endswith("rclone") and args[1] == "bisync":
        raw = os.getenv("CODEX_SYNC_BISYNC_TIMEOUT_MINUTES", "240")
        try:
            minutes = int(raw)
        except ValueError:
            abort("CODEX_SYNC_BISYNC_TIMEOUT_MINUTES должен быть целым числом")
        if not 10 <= minutes <= 1440:
            abort("CODEX_SYNC_BISYNC_TIMEOUT_MINUTES: допустимо 10–1440 минут")
        return minutes * 60
    return 600


def run_process(args, *, input_text=None, check=True, capture=False):
    """Execute without shell; NEVER echo credentials, even obscured values."""
    deadline = process_timeout(args, capture=capture)
    cancel_file = os.environ.get('CODEX_SYNC_CANCEL_FILE')
    if cancel_file:
        return _run_process_cancellable(args, deadline, cancel_file, input_text=input_text,
                                        check=check, capture=capture)
    try:
        p = subprocess.run([str(x) for x in args], input=input_text, text=True,
                           encoding="utf-8", errors="replace", capture_output=capture,
                           timeout=deadline, check=False)
    except subprocess.TimeoutExpired:
        abort(f"Превышен лимит работы {args[0]} ({deadline} с). Процесс остановлен; проверьте лог и состояние bisync перед повтором")
    except OSError as ex:
        abort(f"Не удалось запустить {args[0]}: {ex}")
    if check and p.returncode:
        # rclone log file contains detailed errors; generic stderr may leak URL/token.
        abort(f"Ошибка {args[0]}, код {p.returncode}. Проверьте журнал задания")
    return p


def _run_process_cancellable(args, deadline, cancel_file, *, input_text=None, check=True, capture=False):
    """Poll a per-GUI cancellation file while waiting for the external command.

    The CLI owns WebDAV locks; cancellation unwinds through its normal finally.
    The parent GUI must not kill the CLI until its external child has exited.
    """
    if Path(cancel_file).exists():
        abort('Операция отменена до запуска команды')
    cmd = [str(x) for x in args]
    kwargs = {'text': True, 'encoding': 'utf-8', 'errors': 'replace',
              'stdout': subprocess.PIPE if capture else None,
              'stderr': subprocess.PIPE if capture else None,
              'stdin': subprocess.PIPE if input_text is not None else None}
    if os.name != 'nt':
        kwargs['start_new_session'] = True
    else:
        kwargs['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        child = subprocess.Popen(cmd, **kwargs)
    except OSError as ex:
        abort(f'Не удалось запустить {args[0]}: {ex}')
    start = time.monotonic()
    interrupted = None
    stdout, stderr = None, None
    pending_input = input_text
    try:
        while True:
            if Path(cancel_file).exists():
                interrupted = 'Операция отменена пользователем'
                break
            if time.monotonic() - start >= deadline:
                interrupted = f'Превышен лимит работы {args[0]} ({deadline} с)'
                break
            try:
                if capture or input_text is not None:
                    stdout, stderr = child.communicate(input=pending_input, timeout=0.25)
                else:
                    child.wait(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                # communicate() remembers already-sent input across retries.
                pending_input = None
                continue
        if interrupted:
            try:
                if os.name != 'nt':
                    os.killpg(child.pid, signal.SIGTERM)
                else:
                    child.terminate()
            except (ProcessLookupError, OSError):
                pass
            try:
                child.communicate(timeout=5) if (capture or input_text is not None) else child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                if os.name != 'nt':
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except (ProcessLookupError, OSError):
                        pass
                else:
                    child.kill()
                child.communicate() if (capture or input_text is not None) else child.wait()
            abort(interrupted + '. Проверьте состояние bisync перед повтором')
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    result = subprocess.CompletedProcess(cmd, child.returncode, stdout, stderr)
    if check and result.returncode:
        abort(f'Ошибка {args[0]}, код {result.returncode}. Проверьте журнал задания')
    return result


def rclone(*args, capture=False, check=True, input_text=None):
    return run_process(["rclone", *args], capture=capture, check=check, input_text=input_text)


def ensure_rclone():
    if not shutil.which("rclone"):
        abort("rclone не найден. Установите с https://rclone.org/install/")
    p = rclone("version", capture=True)
    m = re.search(r"rclone v(\d+)\.(\d+)", p.stdout)
    if not m or (int(m[1]), int(m[2])) < (1, 66):
        abort("Нужен rclone версии 1.66 или новее")


def safe_local(value):
    if not isinstance(value, str) or not value.strip():
        abort("Не указан путь локального каталога")
    path = Path(os.path.expandvars(os.path.expanduser(value))).resolve()
    if path == Path(path.anchor) or path == HOME.resolve():
        abort("Нельзя синхронизировать корень диска или весь домашний каталог")
    if path == APP_DIR.resolve() or APP_DIR.resolve() in path.parents or path in APP_DIR.resolve().parents:
        abort("Папка состояния синхронизации не может быть проектом")
    return path


def safe_config(cfg):
    if not isinstance(cfg, dict):
        abort("Корень конфигурации должен быть JSON-объектом")
    if cfg.get("version") != 3:
        abort("Неверная версия конфигурации. Сначала запустите setup; v0.2 не мигрируется автоматически")
    root = cfg.get("remote_root", "")
    if isinstance(root, str) and DRIVE_LETTER_REMOTE_RE.match(root):
        abort(DRIVE_LETTER_REMOTE_ERROR)
    m = REMOTE_ROOT_RE.fullmatch(root) if isinstance(root, str) else None
    if not m:
        abort("remote_root должен выглядеть как keenetic:Codex-Projects")
    projects = cfg.get("projects")
    if not isinstance(projects, list):
        abort("Список проектов должен быть массивом")
    names, local_paths = set(), []
    for proj in projects:
        if not isinstance(proj, dict) or not SLUG.fullmatch(str(proj.get("name", ""))):
            abort("Недопустимое имя проекта (латиница, цифры, - и _)")
        name = proj["name"]
        if proj.get('initial_source') not in (None, 'local', 'remote'):
            abort('Недопустимое направление первого переноса проекта')
        if name.casefold() in names or name.casefold() in ("_versions", "_ready", "_lock", "_locks"):
            abort("Повторное или зарезервированное имя проекта")
        names.add(name.casefold())
        local = safe_local(proj.get("local", ""))
        if any(local == old or local in old.parents or old in local.parents for old in local_paths):
            abort("Локальные каталоги разных проектов не должны пересекаться")
        local_paths.append(local)
    return cfg


def load_config():
    if not CONFIG.is_file():
        abort("Настройка отсутствует. Запустите 'setup' или меню")
    try:
        return safe_config(json.loads(CONFIG.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError) as ex:
        abort(f"Не удалось прочитать конфигурацию: {ex}")


def atomic_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("x", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        if os.name != "nt":
            temp.chmod(0o600)
        digest = hashlib.sha256(temp.read_bytes()).hexdigest()
        temp.replace(path)
        return digest
    finally:
        temp.unlink(missing_ok=True)


def get_host_id(*, create=True):
    path = APP_DIR / "host-id"
    if not path.is_file() and not create:
        return None
    if not path.is_file():
        ident = f"{re.sub(r'[^A-Za-z0-9_-]', '-', socket.gethostname())[:18]}-{uuid.uuid4().hex[:10]}"
        APP_DIR.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="ascii") as f:
                f.write(ident)
            if os.name != "nt":
                path.chmod(0o600)
        except FileExistsError:
            pass
    return path.read_text(encoding="ascii").strip()


def project_remote(cfg, p):
    return cfg["remote_root"] + "/" + p["name"]


def project_state(cfg, p, *, read_only=False):
    local = safe_local(p["local"])
    remote = project_remote(cfg, p)
    host = get_host_id(create=not read_only)
    # If this ARM has not yet been initialized, diagnostics are strictly
    # read-only; a placeholder digest cannot accidentally mark it ready.
    if host is None:
        return local, remote, APP_DIR / "state" / "__not_initialized__"
    digest = hashlib.sha256((str(local) + "\n" + remote + "\n" + host).encode()).hexdigest()[:24]
    directory = APP_DIR / "state" / digest
    return local, remote, directory


def remote_details(cfg):
    """Validate identity; auth comes from rclone config, not plaintext config.json."""
    ensure_rclone()
    root = cfg["remote_root"]
    name = root.split(":", 1)[0]
    data = rclone("config", "dump", capture=True)
    try:
        entry = json.loads(data.stdout)[name]
    except (KeyError, ValueError, TypeError):
        abort(f"Не найден remote '{name}' в rclone")
    if entry.get("type") != "webdav" or entry.get("vendor", "other") not in ("other", ""):
        abort("Требуется прямой WebDAV remote (vendor=other) без alias/crypt")
    url = str(entry.get("url", ""))
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.netloc or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        abort("WebDAV remote обязан использовать HTTPS без логина и параметров в URL")
    if not entry.get("user") or not entry.get("pass"):
        abort("У WebDAV отсутствуют учётные данные")
    # rclone env overrides have precedence over the config dump and could
    # silently change the target after the lock is created elsewhere.
    prefix = "RCLONE_CONFIG_" + name.upper() + "_"
    if any(key.startswith(prefix) or key.startswith("RCLONE_WEBDAV_")
           for key in os.environ):
        abort("Переопределения WebDAV через RCLONE_CONFIG_*/RCLONE_WEBDAV_* запрещены")
    return entry, url.rstrip("/") + "/"


def webdav_credentials(entry):
    # rclone 'reveal' is a hidden but supported CLI command; only stdout is captured.
    password = rclone("reveal", entry["pass"], capture=True).stdout.rstrip("\r\n")
    if not password:
        abort("Не удалось получить пароль для блокировки из конфигурации rclone")
    return (entry["user"], password)


def build_remote_url(base, remote):
    path = remote.split(":", 1)[1]
    if any(part in ("", ".", "..") for part in path.split("/")):
        abort("Некорректный путь удалённого каталога")
    return base + "/".join(urllib.parse.quote(part, safe="") for part in path.split("/")) + "/"


class HttpDav:
    def __init__(self, credentials):
        auth = base64.b64encode((credentials[0] + ":" + credentials[1]).encode()).decode()
        self.auth = "Basic " + auth
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, method, url, *, content=None, headers=None):
        if not url.startswith("https://"):
            abort("Небезопасный WebDAV URL")
        h = {"Authorization": self.auth, "User-Agent": "CodexKeeneticSync/0.5.1"}
        h.update(headers or {})
        req = urllib.request.Request(url, data=content, headers=h, method=method)
        try:
            with self.opener.open(req, timeout=30) as response:
                return response.status, response.read(65536), response.headers.get("ETag")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(65536), exc.headers.get("ETag")
        except (urllib.error.URLError, TimeoutError, OSError) as ex:
            abort(f"WebDAV недоступен при {method}: {ex}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def assert_http(status, expected, stage):
    if status not in expected:
        abort(f"WebDAV {stage}: HTTP {status}, ожидалось {sorted(expected)}")


def conditional_capabilities(dav: HttpDav, base_dir: str):
    """Non-destructive probe on a UNIQUE disposable file, not the real lock."""
    url = base_dir + ".codex-probe-" + uuid.uuid4().hex
    payload = uuid.uuid4().hex.encode()
    created = False
    try:
        status, _, etag = dav.request("PUT", url, content=payload,
                                      headers={"If-None-Match": "*"})
        assert_http(status, {201}, "создание тестового файла")
        created = True
        status, body, etag = dav.request("GET", url)
        if status != 200 or body != payload or not etag:
            abort("WebDAV не подтверждает владение тестовым файлом и ETag")
        status, _, _ = dav.request("PUT", url, content=b"do-not-overwrite",
                                   headers={"If-None-Match": "*"})
        assert_http(status, {409, 412, 423}, "проверка защиты от перезаписи")
        status, body, etag = dav.request("GET", url)
        if status != 200 or body != payload or not etag:
            abort("Тест условного PUT изменил содержимое — сервер несовместим")
        status, _, _ = dav.request("PUT", url, content=b"do-not-overwrite",
                                   headers={"If-Match": '"intentionally-wrong-etag"'})
        assert_http(status, {409, 412, 423}, "проверка условного PUT If-Match")
        status, body, etag = dav.request("GET", url)
        if status != 200 or body != payload or not etag:
            abort("If-Match на PUT проигнорирован — сервер несовместим")
        status, _, _ = dav.request("DELETE", url, headers={"If-Match": '"intentionally-wrong-etag"'})
        assert_http(status, {409, 412, 423}, "проверка условного удаления")
        status, body, etag = dav.request("GET", url)
        if status != 200 or body != payload or not etag:
            abort("Тест условного DELETE удалил файл — сервер несовместим")
    finally:
        if created:
            # Only delete when owner payload and ETag still match.
            status, body, etag = dav.request("GET", url)
            if status == 200 and body == payload and etag:
                removed, _, _ = dav.request("DELETE", url, headers={"If-Match": etag})
                if removed not in (200, 202, 204):
                    print("ВНИМАНИЕ: тестовый файл WebDAV не удалён", file=sys.stderr)


@contextlib.contextmanager
def remote_lock(dav: HttpDav, project_url: str):
    """Fail closed; never delete a lock unless its body AND ETag match.

    Even a failed initial owner verification must attempt safe cleanup. A
    failed release is reported as an error instead of a false success.
    """
    url = project_url + LOCK
    token = uuid.uuid4().hex
    payload = json.dumps({"token": token, "host": get_host_id(),
                          "created_utc": dt.datetime.now(dt.timezone.utc).isoformat()}).encode()
    created = False
    try:
        status, _, _ = dav.request("PUT", url, content=payload,
                                   headers={"If-None-Match": "*", "Content-Type": "application/json"})
        if status in (409, 412, 423):
            abort("Проект заблокирован другим АРМ или осталась блокировка после сбоя. Не удаляйте её вслепую")
        assert_http(status, {201}, "захват блокировки")
        created = True
        status, body, _ = dav.request("GET", url)
        if status != 200 or body != payload:
            abort("Владение блокировкой не подтверждено; запуск запрещён")
        yield
        status, body, _ = dav.request("GET", url)
        if status != 200 or body != payload:
            abort("Во время синхронизации удалённая блокировка изменилась!")
    finally:
        if created:
            existing_error = sys.exc_info()[0] is not None
            issue = None
            try:
                status, body, etag = dav.request("GET", url)
                if status == 200 and body == payload and etag:
                    removed, _, _ = dav.request("DELETE", url, headers={"If-Match": etag})
                    if removed not in (200, 202, 204):
                        issue = f"Не удалось снять блокировку: HTTP {removed}"
                else:
                    issue = "Блокировка изменена или недоступна: автоматическое удаление запрещено"
            except SyncError as ex:
                issue = f"Не удалось проверить освобождение блокировки: {ex}"
            if issue:
                if existing_error:
                    print("ВНИМАНИЕ: " + issue, file=sys.stderr)
                else:
                    abort(issue)


def filter_digest():
    if not FILTERS.is_file():
        abort("Не найден filters.txt")
    return hashlib.sha256(FILTERS.read_bytes()).hexdigest()


def manifest_expected(project_name):
    return {"format": 3, "project": project_name, "filters_sha256": filter_digest(),
            "compare": "size,checksum", "check_access": True}


def ensure_manifest(dav: HttpDav, project_url: str, project_name: str, *, create=False):
    """All computers must use identical filters and sync schema. Lock must be held."""
    url = project_url + MANIFEST
    expected = manifest_expected(project_name)
    status, body, _ = dav.request("GET", url)
    if status == 404 and create:
        payload = json.dumps(expected, sort_keys=True).encode()
        status, _, _ = dav.request("PUT", url, content=payload, headers={"If-None-Match": "*"})
        assert_http(status, {201}, "создание манифеста")
        status, body, _ = dav.request("GET", url)
    if status != 200:
        abort(f"Манифест проекта недоступен (HTTP {status}). Запуск запрещён")
    try:
        actual = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        abort("Повреждён манифест проекта")
    if actual != expected:
        abort("Фильтры/версия проекта не совпадают с SSD. Для существующего v0.5: "
              "остановите расписание на ВСЕХ АРМ, сохраните независимые бэкапы, "
              "затем filters-upgrade и rebaseline по инструкции MIGRATION.md")


def ready_remote(cfg, project_name):
    """A completed initial sync is published outside the bisync roots."""
    if not SLUG.fullmatch(project_name):
        abort("Неверное имя проекта")
    return cfg["remote_root"] + "/" + READY_SUBDIR + "/" + project_name + ".json"


def ready_payload(project_name):
    return {"format": READY_FORMAT, "project": project_name,
            "manifest_sha256": hashlib.sha256(
                json.dumps(manifest_expected(project_name), sort_keys=True).encode()).hexdigest()}


def ready_is_valid(body, project_name):
    """Reject stale, tampered or malformed completion metadata."""
    try:
        data = json.loads(body)
    except (ValueError, TypeError, UnicodeError):
        return False
    if not isinstance(data, dict):
        return False
    expected = ready_payload(project_name)
    return all(data.get(k) == v for k, v in expected.items()) and isinstance(data.get("generation"), str) and bool(
        re.fullmatch(r"[0-9a-f]{32}", data["generation"]))


def fetch_ready(dav, base, cfg, project_name, *, required=True):
    url = build_remote_url(base, ready_remote(cfg, project_name))[:-1]
    status, body, _ = dav.request("GET", url)
    if status == 404 and not required:
        return None
    if status != 200 or not ready_is_valid(body, project_name):
        abort(f"Проект {project_name} не опубликован после успешной первичной синхронизации; импорт запрещён")
    return body


def revoke_ready(dav, base, cfg, project_name, *, allow_stale=False):
    """Atomically retire a published snapshot BEFORE changing remote files.

    A crash leaves the project unpublishable until an operator verifies and
    explicitly re-publishes it. This runs with the per-project lock held.
    """
    url = build_remote_url(base, ready_remote(cfg, project_name))[:-1]
    status, body, etag = dav.request("GET", url)
    valid = ready_is_valid(body, project_name)
    if status != 200 or not etag:
        abort("Нельзя отозвать публикацию: маркер/ETag недоступен")
    if not valid:
        if not allow_stale:
            abort("Нельзя отозвать публикацию: повреждённый или устаревший маркер")
        # rebaseline after an explicit filters-upgrade may legitimately have
        # the old digest. Do not touch a marker owned by another project.
        try:
            previous = json.loads(body)
        except (ValueError, TypeError, UnicodeError):
            abort("Повреждённый маркер публикации нельзя автоматически удалить")
        if not isinstance(previous, dict) or previous.get("project") != project_name or previous.get("format") != READY_FORMAT:
            abort("Чужой маркер публикации нельзя удалять")
    removed, _, _ = dav.request("DELETE", url, headers={"If-Match": etag})
    assert_http(removed, {200, 202, 204}, "отзыв публикации перед изменением SSD")
    check, _, _ = dav.request("GET", url)
    if check != 404:
        abort("SSD продолжает показывать старую публикацию: запуск передачи запрещён")


def publish_ready(dav, base, cfg, project_name, *, refresh=False):
    """Only call under project-specific remote lock and after verified rclone check."""
    remote = ready_remote(cfg, project_name)
    rclone("mkdir", cfg["remote_root"] + "/" + READY_SUBDIR)
    url = build_remote_url(base, remote)[:-1]
    status, body, previous_etag = dav.request("GET", url)
    if status == 200:
        if ready_is_valid(body, project_name):
            return  # Repeated publish does not overwrite an intact marker.
        if not refresh or not previous_etag:
            abort("Существующая публикация проекта повреждена или использует другие настройки")
        try:
            previous = json.loads(body)
        except (TypeError, ValueError, UnicodeError):
            abort("Повреждён маркер завершения: принудительная перезапись запрещена")
        if not isinstance(previous, dict) or previous.get("project") != project_name or previous.get("format") != READY_FORMAT:
            abort("Чужой маркер завершения: перезапись запрещена")
    elif status != 404:
        abort(f"Не удалось проверить публикацию: HTTP {status}")
    payload = {**ready_payload(project_name), "generation": uuid.uuid4().hex,
               "published_at": dt.datetime.now(dt.timezone.utc).isoformat()}
    raw = json.dumps(payload, sort_keys=True).encode()
    headers = {"If-Match": previous_etag} if status == 200 else {"If-None-Match": "*"}
    headers["Content-Type"] = "application/json"
    created, _, _ = dav.request("PUT", url, content=raw, headers=headers)
    assert_http(created, {200, 204} if status == 200 else {201}, "публикация завершённого проекта")
    verified, result, _ = dav.request("GET", url)
    if verified != 200 or result != raw:
        abort("WebDAV не подтвердил публикацию проекта; импорт на других АРМ запрещён")


def verify_copied_files(local, remote, *, check_empty_dirs=True):
    """Read-only full content + (for new baselines) directory comparison.

    WebDAV often has no hashes: --download is deliberately expensive.
    rclone check alone does not examine empty directories.
    """
    rclone("check", str(local), remote, "--download", "--filter-from", str(FILTERS))
    if check_empty_dirs:
        def directories(path):
            proc = rclone("lsf", "--dirs-only", "--recursive", "--filter-from",
                          str(FILTERS), str(path), capture=True)
            return {line.strip().rstrip("/") for line in proc.stdout.splitlines() if line.strip()}
        if directories(local) != directories(remote):
            abort("После передачи пустые каталоги на SSD и АРМ не совпадают: публикация запрещена")


def bisync_lists_status(state):
    """rclone's previous Path1/Path2 snapshots are required for safe bisync.

    Empty listings are valid (an entirely empty project is permitted); the
    files must exist as matching pairs. .lst-err signals an unsafe state.
    """
    wd = state / "rclone"
    if not wd.is_dir():
        return "Отсутствует рабочая база rclone bisync"
    try:
        entries = [p for p in wd.iterdir() if p.is_file()]
        if any(p.name.endswith((".lst-err", ".lst-new", ".lst-dry")) for p in entries):
            return "База rclone bisync требует проверки после сбоя"
        path1 = {p.name[:-len(".path1.lst")] for p in entries if p.name.endswith(".path1.lst")}
        path2 = {p.name[:-len(".path2.lst")] for p in entries if p.name.endswith(".path2.lst")}
        if not path1 or path1 != path2 or len(path1) != 1:
            return "Отсутствует согласованная пара списков rclone bisync"
    except OSError:
        return "Рабочая база rclone bisync недоступна"
    return None


def local_baseline_status(local, remote, state):
    """Unified read-only validation used by both CLI and graphical status.

    This is only the LOCAL state, never proof of server reachability.
    """
    if not local.is_dir():
        return "Нет локальной папки"
    marker = state / "initialized.json"
    if not marker.is_file():
        return "Нужна инициализация"
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
        host = get_host_id(create=False)
        if not isinstance(payload, dict) or not host:
            return "Повреждена локальная база"
        expected = (str(local), remote, host, filter_digest())
        actual = (payload.get("local"), payload.get("remote"), payload.get("host"),
                  payload.get("filters_sha256"))
        if payload.get("filters_sha256") != filter_digest():
            return "Нужен rebaseline: фильтры изменены"
        if actual != expected:
            return "Нужна проверка/переинициализация"
        if not (local / MARKER).is_file():
            return "Контрольный маркер отсутствует — нужна проверка"
        if payload.get("empty_dirs") is not True:
            return "Нужен rebaseline для поддержки пустых папок"
        invalid = bisync_lists_status(state)
        if invalid:
            return invalid
        return "Локальная база корректна; WebDAV не проверен"
    except (OSError, ValueError, TypeError, UnicodeError, SyncError):
        return "Повреждена локальная база"


def remote_list(path, *, filtered=False):
    args = ["lsf", "--recursive"]
    if filtered:
        args.extend(["--filter-from", str(FILTERS)])
    args.append(path)
    p = rclone(*args, capture=True)
    return [x for x in p.stdout.splitlines() if x]


def discover_remote_projects(cfg, *, reader=None):
    """Read-only discovery of already initialized SSD projects.

    Directory names alone are not trusted: accept only a project with the
    expected current per-project manifest and access marker. Never create
    directories, initialize bisync or modify the local configuration here.
    """
    if reader is None:
        remote_details(cfg)  # Verify identity of the WebDAV remote, not an alias.
        reader = lambda *args: rclone(*args, capture=True).stdout
    # A supplied reader must use a validated direct WebDAV connection. The GUI
    # uses its private trial config, never environment/global config overrides.
    listing = reader("lsf", "--dirs-only", cfg["remote_root"]).splitlines()
    if len(listing) > 250:
        abort("На SSD слишком много каталогов для безопасного обнаружения (>250)")
    valid, seen = [], set()
    for raw in listing:
        # --dirs-only lists only direct children by default; no recursive flag.
        name = raw[:-1] if raw.endswith("/") else raw
        if not SLUG.fullmatch(name) or name.casefold() in ("_versions", "_ready", "_lock", "_locks"):
            continue
        if name.casefold() in seen:
            abort("На SSD обнаружены каталоги проектов, отличающиеся только регистром")
        seen.add(name.casefold())
        remote = cfg["remote_root"] + "/" + name
        # Failed/half-created projects are not offered to a second computer.
        try:
            metadata = json.loads(reader("cat", remote + "/" + MANIFEST))
        except (SyncError, ValueError, TypeError, UnicodeError):
            continue
        if metadata != manifest_expected(name):
            continue
        try:
            marker = reader("lsf", "--files-only", remote).splitlines()
        except SyncError:
            continue
        if MARKER not in marker:
            continue
        # Only confirmed completed projects may be offered to another ARM.
        try:
            completion = reader("cat", ready_remote(cfg, name))
        except SyncError:
            continue
        if not ready_is_valid(completion, name):
            continue
        valid.append(name)
    # The same project already registered locally should not be suggested.
    configured = {p["name"].casefold() for p in cfg["projects"]}
    return [name for name in sorted(valid, key=str.casefold) if name.casefold() not in configured]


def has_files_local(path):
    if not path.exists():
        return False
    return any(p.is_file() and p.name != MARKER for p in path.rglob("*"))


def has_files_remote(remote):
    p = rclone("lsf", "--recursive", "--files-only", remote, capture=True)
    return any(item.strip() not in (MARKER, LOCK) and item.strip() != MANIFEST and not item.strip().startswith(".codex-probe-")
               for item in p.stdout.splitlines())


def make_bisync_args(cfg, project, *, initial=False, source="local", dry=False):
    local, remote, state = project_state(cfg, project)
    host = get_host_id()
    versions = APP_DIR / "versions" / project["name"] / host
    remote_versions = cfg["remote_root"] + "/_Versions/" + project["name"] + "/" + host
    working = state / "rclone"
    log = APP_DIR / "logs" / (project["name"] + "-" + dt.date.today().isoformat() + ".log")
    if not FILTERS.is_file():
        abort("Не найден filters.txt")
    for d in (versions, working, log.parent):
        d.mkdir(parents=True, exist_ok=True)
    args = ["bisync", str(local), remote, "--workdir", str(working),
            "--filters-file", str(FILTERS), "--check-access", "--max-delete", "10",
            "--create-empty-src-dirs",
            "--compare", "size,checksum", "--download-hash",
            "--conflict-resolve", "none", "--conflict-loser", "num",
            "--resilient", "--recover", "--transfers", "2", "--checkers", "4",
            "--backup-dir1", str(versions), "--backup-dir2", remote_versions,
            "--suffix", "-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
            "--suffix-keep-extension", "--log-level", "INFO", "--log-file", str(log)]
    if initial:
        # rclone will NOT initialize its baseline with --resync-mode alone.
        args.extend(["--resync", "--resync-mode", "path1" if source == "local" else "path2"])
    if dry:
        args.append("--dry-run")
    return args


def local_space_check(path: Path, min_free_mb: int = 512):
    """Refuse large writes if local disk critically low; filesystem still may fill.

    For a missing target use its nearest existing parent, e.g. before init.
    Does not estimate the incoming transfer size.
    """
    closest = path
    while not closest.exists() and closest != closest.parent:
        closest = closest.parent
    try:
        usage = shutil.disk_usage(closest)
    except OSError as ex:
        abort(f"Не удалось определить свободное место: {ex}")
    available_mb = usage.free // (1024 * 1024)
    if available_mb < min_free_mb:
        abort(f"Мало места на локальном диске: {available_mb} МиБ (минимум {min_free_mb} МиБ)")
    return available_mb


def init_marker(local, remote):
    local.mkdir(parents=True, exist_ok=True)
    marker = local / MARKER
    if not marker.exists():
        marker.write_text("Codex Keenetic Sync access check\n", encoding="utf-8")
    if MARKER not in remote_list(remote):
        rclone("copyto", str(marker), remote + "/" + MARKER)


def select_projects(cfg, name):
    if not cfg['projects']:
        abort('Добавьте локальный проект или выберите проект с SSD перед синхронизацией')
    if name in (None, "all"):
        return cfg["projects"]
    selected = [x for x in cfg["projects"] if x["name"] == name]
    if not selected:
        abort(f"Проект '{name}' отсутствует")
    return selected


def prepare_dav(cfg):
    entry, base = remote_details(cfg)
    return HttpDav(webdav_credentials(entry)), base


def sync_one(cfg, project, action, *, source=None, apply=False, dry_run=False):
    local, remote, state = project_state(cfg, project)
    print(f"\n=== {project['name']}: {local}  <->  {remote} ===", flush=True)
    if action == "check":
        if not local.is_dir():
            print("Локальный каталог отсутствует")
        else:
            print("Локальный каталог доступен")
        print("Файлов на верхнем уровне WebDAV:", remote_list(remote)[:15])
        print("Инициализирован:", (state / "initialized.json").is_file())
        return
    if action == "init" and not apply:
        print("ПЛАН: создаст удалённую папку, контрольные маркеры и первичную историю bisync")
        print("Действия с файлами не выполнялись. Для запуска укажите --apply --source local|remote")
        return
    if action == "init" and source not in ("local", "remote"):
        abort("Для первой инициализации нужен выбор --source local или --source remote")
    if action == "init" and (state / "initialized.json").exists():
        abort("Проект уже инициализирован на этом АРМ; повторный resync запрещён")
    if action == "run":
        if not local.is_dir():
            abort("Локальная папка пропала — синхронизация запрещена")
        status = local_baseline_status(local, remote, state)
        if status != "Локальная база корректна; WebDAV не проверен":
            abort("Невозможно запустить синхронизацию: " + status)
    if action == "run" and not local.is_dir():
        abort("Локальная папка пропала — синхронизация запрещена")
    if local.is_dir():
        validate_project_tree(local)
    local_space_check(local)
    dav, base = prepare_dav(cfg)
    if action == "init":
        # Benign mkdir before lock allows first-time setup. Never purges content.
        rclone("mkdir", remote)
    else:
        remote_list(remote)  # Abort before locking if SSD is inaccessible.
    url = build_remote_url(base, remote)
    conditional_capabilities(dav, url)
    with remote_lock(dav, url):
        # Do not leave a new manifest behind after a rejected first run.
        validate_remote_names(remote)
        if action == "init":
            if source == "remote":
                # Metadata alone is not sufficient, but without it even an
                # apparently complete directory must not be imported.
                fetch_ready(dav, base, cfg, project["name"])
            else:
                # Existing published project must never be accidentally re-seeded.
                if fetch_ready(dav, base, cfg, project["name"], required=False) is not None:
                    abort("Проект уже опубликован на SSD; подключите его через source=remote")
            if has_files_local(local) and has_files_remote(remote):
                abort("Обе стороны уже содержат файлы! Ручное объединение обязательно")
            if source == "local" and has_files_remote(remote):
                abort("Удалённый каталог не пуст; выберите source=remote только при пустом локальном каталоге")
            if source == "remote" and has_files_local(local):
                abort("Локальный каталог не пуст; выберите source=local только при пустом удалённом каталоге")
            ensure_manifest(dav, url, project["name"], create=True)
            remote_versions = cfg["remote_root"] + "/_Versions/" + project["name"] + "/" + get_host_id()
            rclone("mkdir", remote_versions)
            init_marker(local, remote)
        else:
            ensure_manifest(dav, url, project["name"], create=False)
            fetch_ready(dav, base, cfg, project["name"])
            expected = json.loads((state / "initialized.json").read_text(encoding="utf-8"))
            if (expected.get("local"), expected.get("remote"), expected.get("host")) != (str(local), remote, get_host_id()):
                abort("Состояние проекта не соответствует этому АРМ")
            if expected.get("filters_sha256") != filter_digest():
                abort("Локальный bisync создан со старыми фильтрами; "
                      "выполните rebaseline --source remote|local после резервной копии")
            if not (local / MARKER).is_file() or MARKER not in remote_list(remote):
                abort("Отсутствует контрольный маркер. Возможна недоступность данных")
        args = make_bisync_args(cfg, project, initial=(action == "init"), source=source or "local", dry=dry_run)
        if action == "init":
            print("Предварительный просмотр...", flush=True)
            rclone(*(args + ["--dry-run"]))
        # Mutating a published remote invalidates its verified snapshot.
        # This is performed under its project lock, before the transfer.
        if action == "run" and not dry_run:
            revoke_ready(dav, base, cfg, project["name"])
        print("Выполняется синхронизация (может потребоваться время)...", flush=True)
        rclone(*args)
        if action == "run" and not dry_run:
            verify_copied_files(local, remote)
            publish_ready(dav, base, cfg, project["name"])
        if action == "init" and not dry_run:
            # Do not announce a half-uploaded project to any other ARM.
            verify_copied_files(local, remote)
            if source == "local":
                publish_ready(dav, base, cfg, project["name"])
            else:
                fetch_ready(dav, base, cfg, project["name"])
            atomic_json(state / "initialized.json", {"local": str(local), "remote": remote,
                                                     "host": get_host_id(), "filters_sha256": filter_digest(), "empty_dirs": True})
    if dry_run:
        print(f"Предварительный просмотр завершён: {project['name']} (без копирования)", flush=True)
    else:
        print(f"Успешно: {project['name']}", flush=True)


def publish_legacy_project(cfg, project, *, apply=False, ack_backup=False):
    """Conservative one-time onboarding for projects initialized before v0.6.3."""
    if not apply:
        print("ПЛАН: проверить существующую базу и СОДЕРЖИМОЕ на обеих сторонах, затем опубликовать", project["name"])
        return
    if not ack_backup:
        abort("Нужен --ack-backup: перед публикацией сохраните независимую копию проекта")
    local, remote, state = project_state(cfg, project, read_only=True)
    if local_baseline_status(local, remote, state) not in (
            "Локальная база корректна; WebDAV не проверен",
            "Нужен rebaseline для поддержки пустых папок"):
        abort("Нельзя публиковать: отсутствует исправная локальная база")
    validate_project_tree(local)
    dav, base = prepare_dav(cfg)
    url = build_remote_url(base, remote)
    conditional_capabilities(dav, url)
    with remote_lock(dav, url):
        validate_remote_names(remote)
        ensure_manifest(dav, url, project["name"], create=False)
        if MARKER not in remote_list(remote):
            abort("Отсутствует RCLONE_TEST на SSD")
        # Old baselines never promised empty folders; next explicit rebaseline
        # enables those safely instead of silently rewriting the baseline.
        verify_copied_files(local, remote, check_empty_dirs=False)
        publish_ready(dav, base, cfg, project["name"])
    print("Существующий проект опубликован после проверки:", project["name"])


def filters_upgrade(cfg, project, *, apply=False, ack_backup=False):
    """Explicit one-time v0.5 manifest transition. No file sync or resync here.

    All machines must have schedules paused; other hosts will refuse the new
    fingerprint until they explicitly rebaseline. Never silently unlock.
    """
    if not apply:
        print("ПЛАН миграции:", project["name"], "старый фильтр -> новый; "
              "после этого rebaseline ОБЯЗАТЕЛЕН на каждом АРМ")
        return
    if not ack_backup:
        abort("Для изменения профиля фильтров требуется --ack-backup (независимые резервные копии)")
    local, remote, state = project_state(cfg, project)
    if not (state / "initialized.json").is_file() or not local.is_dir():
        abort("Миграция разрешена только на уже инициализированном АРМ")
    validate_project_tree(local)
    dav, base = prepare_dav(cfg)
    remote_list(remote)
    url = build_remote_url(base, remote)
    conditional_capabilities(dav, url)
    with remote_lock(dav, url):
        validate_remote_names(remote)
        manifest_url = url + MANIFEST
        status, body, etag = dav.request("GET", manifest_url)
        if status != 200 or not etag:
            abort("Манифест v0.5 не найден или сервер не поддерживает ETag")
        try:
            previous = json.loads(body)
        except (UnicodeDecodeError, ValueError):
            abort("Повреждён прежний манифест")
        old_expected = {**manifest_expected(project["name"]),
                        "filters_sha256": LEGACY_V05_FILTER_SHA256}
        if previous != old_expected:
            abort("Неизвестная версия фильтров: автоматическая миграция запрещена")
        # Store old metadata before changing the shared manifest.
        atomic_json(APP_DIR / "migration-backups" / (project["name"] + ".json"), previous)
        new_manifest = manifest_expected(project["name"])
        status, _, _ = dav.request("PUT", manifest_url,
                                   content=json.dumps(new_manifest, sort_keys=True).encode(),
                                   headers={"If-Match": etag, "Content-Type": "application/json"})
        assert_http(status, {200, 204}, "обновление манифеста")
        ensure_manifest(dav, url, project["name"], create=False)
    print("Профиль фильтров обновлён. НЕ запускайте run до rebaseline на КАЖДОМ АРМ.")


def rebaseline(cfg, project, *, source=None, apply=False, ack_backup=False):
    """Rebuild an existing local rclone bisync baseline with explicit authority."""
    if source not in ("local", "remote"):
        abort("Укажите --source local или --source remote")
    if not apply:
        print("ПЛАН: rebaseline", project["name"], "источник:", source,
              "(только после резервного копирования обеих сторон)")
        return
    if not ack_backup:
        abort("Для rebaseline требуется --ack-backup")
    local, remote, state = project_state(cfg, project)
    if not local.is_dir() or not (state / "initialized.json").is_file():
        abort("Нет существующего проекта/базового состояния; используйте init")
    validate_project_tree(local)
    local_space_check(local)
    dav, base = prepare_dav(cfg)
    remote_list(remote)
    url = build_remote_url(base, remote)
    conditional_capabilities(dav, url)
    with remote_lock(dav, url):
        validate_remote_names(remote)
        ensure_manifest(dav, url, project["name"], create=False)
        # The ready marker may be absent/stale after a deliberate filter upgrade;
        # --ack-backup + full check + conditional refresh is the only recovery.
        if not (local / MARKER).is_file() or MARKER not in remote_list(remote):
            abort("Отсутствует RCLONE_TEST, невозможно безопасно перестроить baseline")
        args = make_bisync_args(cfg, project, initial=True, source=source)
        print("Предварительный просмотр rebaseline...")
        rclone(*(args + ["--dry-run"]))
        # For already published projects make a failure non-importable.
        # A stale digest is expected after a deliberate filters-upgrade.
        # Only project ownership and matching ETag permit its retirement.
        ready_url = build_remote_url(base, ready_remote(cfg, project["name"]))[:-1]
        ready_status, _, _ = dav.request("GET", ready_url)
        if ready_status == 200:
            revoke_ready(dav, base, cfg, project["name"], allow_stale=True)
        elif ready_status != 404:
            abort(f"Невозможно проверить публикацию перед rebaseline: HTTP {ready_status}")
        print("Выполняется подтверждённый rebaseline...")
        rclone(*args)
        verify_copied_files(local, remote)
        publish_ready(dav, base, cfg, project["name"], refresh=True)
        atomic_json(state / "initialized.json", {"local": str(local), "remote": remote,
                                                   "host": get_host_id(), "filters_sha256": filter_digest(), "empty_dirs": True})
    print("Rebaseline выполнен:", project["name"])


# Portability gate: we deliberately reject projects whose ordinary source files
# cannot round-trip between Linux (case-sensitive) and Windows. No file changes.
WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                *(f"LPT{i}" for i in range(1, 10))}
WIN_SUPERSCRIPT = str.maketrans("¹²³", "123")
SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".pytest_cache",
             ".next", "dist", "build", ".idea"}


def _rclone_exclude_pattern(pattern):
    """Translate the subset of rclone glob syntax used by filters.txt.

    `**/` matches zero or more directory components, while `*` never crosses
    directory boundaries. Reject any unsupported filter expression rather
    than accidentally including sensitive files in a portability decision.
    """
    if any(x in pattern for x in ("[", "]", "{", "}", "?")):
        abort(f"Неподдерживаемое правило в filters.txt: {pattern}")
    out = ["^"]
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append(r"(?:[^/]+/)*")
            i += 3
        elif pattern.startswith("**", i):
            out.append(r".*")
            i += 2
        elif pattern[i] == "*":
            out.append(r"[^/]*")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _excluded_patterns():
    """Consult the SAME filter file used by rclone; never a second skip list.

    This handles the current all-exclude glob subset. A future new syntax
    must be explicitly supported before either side is validated.
    """
    if not FILTERS.is_file():
        abort("Отсутствует filters.txt")
    patterns = []
    for line in FILTERS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if not line.startswith("- "):
            abort(f"Неподдерживаемое включающее правило в filters.txt: {line}")
        # A leading slash anchors a rule at the root of the transfer.
        # Our paths are already relative to that root.
        rule = line[2:].strip()
        patterns.append(_rclone_exclude_pattern(rule[1:] if rule.startswith("/") else rule))
    return patterns


def _is_excluded(rel_path, *, directory=False, patterns=None):
    patterns = patterns if patterns is not None else _excluded_patterns()
    # A `dir/**` rule excludes everything IN the directory. Test a synthetic
    # child to decide whether the entire directory can be pruned safely.
    names = [rel_path]
    if directory:
        names.append(rel_path.rstrip("/") + "/__devmesh_probe__")
    return any(regex.fullmatch(candidate) for regex in patterns for candidate in names)


def windows_portable_component(name: str) -> bool:
    if not name or name in (".", "..") or name.endswith((" ", ".")):
        return False
    if any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name):
        return False
    if name.split(".", 1)[0].translate(WIN_SUPERSCRIPT).upper() in WIN_RESERVED:
        return False
    return True


def validate_project_tree(path: Path, max_entries=None):
    """Portable names validation for exactly the files rclone would transfer.

    Excluded directories are pruned BEFORE checking names and collisions;
    filenames excluded by filters.txt are similarly ignored. No file writes.
    """
    if not path.is_dir():
        abort(f"Локальный каталог отсутствует: {path}")
    filters = _excluded_patterns()
    found = 0
    for parent, dirs, files in os.walk(
            path, topdown=True, followlinks=False,
            onerror=lambda ex: abort(f"Не удалось прочитать каталог: {ex}")):
        parent_path = Path(parent)
        visible_dirs = [name for name in dirs if not _is_excluded(
            (parent_path / name).relative_to(path).as_posix(), directory=True, patterns=filters)]
        visible_files = [name for name in files if not _is_excluded(
            (parent_path / name).relative_to(path).as_posix(), patterns=filters)]
        entries = visible_dirs + visible_files
        if max_entries is not None and len(entries) + found > max_entries:
            abort("Слишком много файлов для проверки имён; требуется ручная диагностика")
        keys = set()
        for name in entries:
            if name.casefold() in keys:
                abort(f"Конфликт регистра имён в {parent}: {name}")
            keys.add(name.casefold())
            if not windows_portable_component(name):
                abort(f"Имя не переносится между Windows и Linux: {parent_path / name}")
            if (parent_path / name).is_symlink():
                abort(f"Символическая ссылка в исходниках: {parent_path / name}")
        dirs[:] = visible_dirs
        found += len(entries)
    return found


def validate_remote_names(remote: str, max_entries=None):
    """Cross-platform validation of the remote's filtered rclone listing."""
    patterns = _excluded_patterns()
    seen = {}
    count = 0
    for line in remote_list(remote, filtered=True):
        item = line.rstrip("/")
        if not item or _is_excluded(item, directory=line.endswith("/"), patterns=patterns):
            continue
        # Filtering also defends against a backend accidentally exposing
        # children of excluded directories in its listing.
        parts = item.split("/")
        if any(_is_excluded("/".join(parts[:i]), directory=True, patterns=patterns)
               for i in range(1, len(parts))):
            continue
        if max_entries is not None and count >= max_entries:
            abort("Слишком много удалённых объектов для проверки имён")
        count += 1
        for part in parts:
            if not windows_portable_component(part):
                abort(f"Недопустимое для Windows имя в WebDAV: {item}")
        for level in range(1, len(parts) + 1):
            prefix = "/".join(parts[:level])
            norm = prefix.casefold()
            if norm in seen and seen[norm] != prefix:
                abort(f"Различающийся регистр имён на WebDAV: {seen[norm]} и {prefix}")
            seen[norm] = prefix
    return count


def project_conflicts(local: Path, max_results: int = 100):
    """Read-only scan for rclone bisync conflict artifacts (not a definitive detector).

    The rclone suffix convention is configurable, so matching files here may
    include unrelated user files and cannot replace checking bisync logs.
    """
    matches = []
    if not local.is_dir():
        return matches
    for directory, dirs, files in os.walk(local, topdown=True, followlinks=False):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if re.search(r"\.conflict(?:[12]|\d+)?(?:\.|$)", name, flags=re.I):
                matches.append(str(Path(directory) / name))
                if len(matches) >= max_results:
                    return matches
    return matches


def show_history(cfg, project_name="all", online=False):
    """Read-only inventory. Never deletes archived versions automatically."""
    for project in select_projects(cfg, project_name):
        # Inventory must not create a host-id or state directory.
        local = safe_local(project["local"])
        host_file = APP_DIR / "host-id"
        host = host_file.read_text(encoding="ascii").strip() if host_file.is_file() else None
        versions = APP_DIR / "versions" / project["name"] / host if host else APP_DIR / "versions" / project["name"] / "__not_configured__"
        files = []
        if versions.is_dir():
            for root, dirs, names in os.walk(versions):
                for item in names:
                    files.append(Path(root) / item)
                    if len(files) >= 10000:
                        break
                if len(files) >= 10000:
                    break
        print(f"\n{project['name']}: локальных исторических версий: {len(files)}"
              + (" (список ограничен 10000)" if len(files) >= 10000 else ""))
        conflicts = project_conflicts(local)
        print(f"Потенциальные конфликтные файлы: {len(conflicts)}"
              + (" (показаны первые 100)" if len(conflicts) >= 100 else ""))
        for path in conflicts[:20]:
            print("  КОНФЛИКТ?", path)
        if online:
            if not host:
                abort("Отсутствует host-id — сначала настройте хотя бы один проект")
            remote = cfg["remote_root"] + "/_Versions/" + project["name"] + "/" + host
            print("Удалённая история (первые 20 записей):", remote_list(remote)[:20])
    print("Проверка истории только на чтение. Для точного разрешения конфликтов изучите журнал rclone.")


def check_connection(cfg):
    """Read-only connection probe, independent of local files and sync readiness."""
    dav, base = prepare_dav(cfg)
    status, body, _ = dav.request('PROPFIND', build_remote_url(base, cfg['remote_root']),
                                headers={'Depth': '0', 'Content-Type': 'application/xml'},
                                content=b'<?xml version="1.0"?><propfind xmlns="DAV:"><prop><resourcetype/></prop></propfind>')
    if status != 207:
        reasons = {401: 'Неверный логин или пароль', 403: 'Нет доступа к выбранной папке',
                   404: 'Выбранная папка SSD не найдена'}
        abort(reasons.get(status, 'WebDAV не подтвердил чтение папки') + f' (HTTP {status})')
    try:
        document = ET.fromstring(body)
        statuses = [item.text or '' for item in document.findall('.//{DAV:}status')]
        valid = (document.tag == '{DAV:}multistatus' and bool(statuses)
                 and all(re.fullmatch(r'HTTP/\S+ 200(?: .*)?', item.strip()) for item in statuses)
                 and document.find('.//{DAV:}collection') is not None)
    except ET.ParseError:
        valid = False
    if not valid:
        abort('WebDAV не подтвердил доступ к папке: некорректный ответ PROPFIND')
    # Also certify the rclone path without recursively checking project readiness.
    rclone('lsf', cfg['remote_root'], '--max-depth', '1', capture=True)
    print('WebDAV доступен: проверены авторизация движка и чтение папки через rclone.')
    print('Файлы не изменялись. Готовность проектов проверяется отдельно.')


def doctor(cfg, *, online=False):
    """Safe preflight: by default does not require network or write anything."""
    print(f"\n=== Диагностика DevMesh Sync {VERSION} ===")
    print("ОС:", platform.system(), "| Python:", platform.python_version())
    print("Конфигурация:", CONFIG)
    errors = []
    if not FILTERS.is_file():
        errors.append("Отсутствует filters.txt")
    else:
        print("SHA256 фильтров:", filter_digest()[:16])
    local_statuses = {}
    for project in cfg["projects"]:
        local, remote, state = project_state(cfg, project, read_only=True)
        print(f"\n{project['name']} | локально: {local}")
        print("Удалённо:", remote)
        status = local_baseline_status(local, remote, state)
        local_statuses[project["name"]] = status
        print("Состояние:", status)
        if (state / "initialized.json").is_file() and status != "Локальная база корректна; WebDAV не проверен":
            errors.append(f"{project['name']}: {status}")
        if local.is_dir():
            try:
                count = validate_project_tree(local)
                print(f"Проверка имён: OK ({count} объектов)")
                print(f"Свободно локально: {local_space_check(local)} МиБ")
            except SyncError as ex:
                errors.append(f"{project['name']}: {ex}")
        else:
            print("Локальная папка отсутствует: допустимо до первого init --source remote")
    if online:
        try:
            remote_details(cfg)
            print("rclone и WebDAV: параметры совместимы")
            # list only, never mkdir/copy/lock in doctor
            root = cfg["remote_root"]
            count = validate_remote_names(root)
            print(f"Удалённый каталог доступен для чтения: {root} ({count} объектов)")
            dav, base = prepare_dav(cfg)
            for proj in cfg["projects"]:
                url = build_remote_url(base, project_remote(cfg, proj)) + MANIFEST
                status, body, _ = dav.request("GET", url)
                if status == 404:
                    if local_statuses[proj["name"]] == "Локальная база корректна; WebDAV не проверен":
                        errors.append(f"{proj['name']}: манифест отсутствует при наличии локальной базы")
                    else:
                        print(f"{proj['name']}: манифест отсутствует, возможно новый проект")
                elif status != 200:
                    errors.append(f"{proj['name']}: WebDAV манифест HTTP {status}")
                else:
                    try:
                        existing = json.loads(body)
                    except (ValueError, UnicodeDecodeError):
                        errors.append(f"{proj['name']}: повреждён манифест")
                    else:
                        if existing != manifest_expected(proj["name"]):
                            errors.append(f"{proj['name']}: фильтры не совпадают — см. MIGRATION.md")
                        elif local_statuses[proj["name"]] == "Локальная база корректна; WebDAV не проверен":
                            try:
                                fetch_ready(dav, base, cfg, proj["name"])
                                print(f"{proj['name']}: публикация _Ready подтверждена")
                            except SyncError as exc:
                                errors.append(f"{proj['name']}: {exc}")
        except SyncError as ex:
            errors.append(str(ex))
    if errors:
        for err in errors:
            print("ОШИБКА:", err, file=sys.stderr)
        abort(f"Диагностика: {len(errors)} ошибок, синхронизация не рекомендована")
    print("Диагностика завершена без ошибок. Это НЕ проверка полного цикла rclone bisync.")


def load_discovery_roots():
    path = APP_DIR / 'discovery-roots.json'
    try:
        values = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    except (ValueError, OSError) as exc:
        abort(f'Не удалось прочитать папки поиска: {exc}')
    if not isinstance(values, list) or len(values) > 16 or any(
            not isinstance(value, str) or not Path(value).is_absolute() for value in values):
        abort('Некорректный список папок поиска')
    return [Path(value) for value in values]


def save_discovery_roots(roots):
    resolved = list(dict.fromkeys(safe_local(str(root)) for root in roots))
    if len(resolved) > 16:
        abort('Можно сохранить до 16 папок поиска')
    atomic_json(APP_DIR / 'discovery-roots.json', [str(path) for path in resolved])


def discover_candidates(search_roots=None, *, include_plain=False, include_hints=True, explain=False):
    """Bounded search, no arbitrary walking of user disks."""
    roots = list(search_roots) if search_roots is not None else [HOME / n for n in ("Projects", "projects", "Code", "code", "dev", "Development", "GitHub",
                                    "source/repos", "Documents/GitHub", "Documents/Codex", "Documents/Projects", "Desktop", "Codex-Projects", "Claude-Projects", "AI-Projects")]
    if os.name == "nt" and search_roots is None:
        roots += [Path(f"{drive}:/{p}") for drive in "CD" for p in ("Projects", "Code", "GitHub", "Development")]
    if search_roots is None:
        try:
            roots = load_discovery_roots() + roots
        except SyncError as exc:
            print(f'Папки поиска: {exc}. Используются стандартные папки.', file=sys.stderr)
    signals = ('.git', 'pyproject.toml', 'setup.py', 'package.json', 'Cargo.toml', 'go.mod',
               'pom.xml', 'build.gradle', 'build.gradle.kts', 'Makefile', 'CMakeLists.txt',
               'composer.json', 'Gemfile', 'pubspec.yaml', 'mix.exs')
    hints = ('AGENTS.md', 'CLAUDE.md', 'GEMINI.md', '.claude', '.cursor', '.cursorrules')
    ignored = {'node_modules', '.venv', 'venv', '__pycache__', 'build', 'dist'}
    found = {}
    plain = {}
    visited = {}
    scanned = 0
    deadline = time.monotonic() + 10
    for root in map(Path, roots):
        if not root.is_dir():
            continue
        try:
            candidates = [(root.resolve(), 0)]
        except (OSError, RuntimeError):
            continue
        while candidates and scanned < 1500 and time.monotonic() < deadline:
            d, depth = candidates.pop(0)
            try:
                if d.is_symlink():
                    continue
                resolved = str(d.resolve())
                key = os.path.normcase(resolved)
                if key in found or visited.get(key, 4) <= depth:
                    continue
                visited[key] = depth
                scanned += 1
                reason = next((flag for flag in signals if (d / flag).exists()), None)
                if reason is None:
                    solution = next(d.glob('*.sln'), None)
                    reason = solution.name if solution else None
                if reason:
                    found[key] = (resolved, reason)
                    continue  # Do not suggest nested projects inside an existing project.
                hint = next((name for name in hints if (d / name).exists()), None) if include_hints else None
                if hint or (include_plain and depth == 1):
                    plain[key] = (resolved, f'Дополнительный признак: {hint}' if hint else '')
                if depth < 3:
                    with os.scandir(d) as entries:
                        for i, entry in enumerate(entries):
                            if i >= 150:
                                break
                            if entry.name.startswith('.') or entry.name.casefold() in ignored:
                                continue
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                            if os.name == 'nt' and entry.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                                continue
                            candidates.append((Path(entry.path), depth + 1))
            except (OSError, PermissionError):
                pass
    ancestors = {parent for path, _ in found.values() for parent in Path(path).parents}
    candidates = list(found.values()) + [item for key, item in plain.items()
                                         if key not in found and Path(item[0]) not in ancestors]
    return candidates[:100] if explain else [path for path, _ in candidates[:100]]


def ask(prompt, default=None):
    val = input(f"{prompt}" + (f" [{default}]" if default is not None else "") + ": ").strip()
    return val or default or ""


def wizard():
    ensure_rclone()
    print("\nМастер настройки Codex Keenetic Sync v" + VERSION)
    print("Не подключайте одновременно два АРМ к одним файлам во время первой инициализации.\n")
    remote_name = ask("Имя WebDAV в rclone (латиница)", "keenetic")
    if not SLUG.fullmatch(remote_name):
        abort("Некорректное имя remote")
    existing = rclone("config", "dump", capture=True)
    try:
        remotes = json.loads(existing.stdout)
    except ValueError:
        abort("Некорректный вывод rclone config dump")
    if remote_name not in remotes:
        url = ask("HTTPS WebDAV (полный адрес)")
        x = urllib.parse.urlsplit(url)
        if x.scheme != "https" or not x.netloc or x.username or x.password or x.query or x.fragment:
            abort("Требуется HTTPS без логина и параметров URL")
        username = ask("Логин WebDAV", "codexsync")
        password = getpass.getpass("Пароль WebDAV (не отображается): ")
        if not password or "\n" in password:
            abort("Пароль не задан")
        obscure = rclone("obscure", "-", input_text=password + "\n", capture=True).stdout.strip()
        # Only obscured value appears on command line; rclone config remains reversible.
        rclone("config", "create", remote_name, "webdav", "url", url, "vendor", "other",
               "user", username, "pass", obscure, "--no-obscure", "--no-output")
    else:
        print("Используется существующий remote. Пароль не меняется.")
    remote_root = remote_name + ":" + ask("Имя корневой папки на SSD", "Codex-Projects")
    if not REMOTE_ROOT_RE.fullmatch(remote_root):
        abort("Некорректный удалённый путь")
    candidates = discover_candidates()
    if candidates:
        print("\nНайдены возможные проекты (ограниченный поиск):")
        for i, path in enumerate(candidates, 1):
            print(f" {i:2}. {path}")
    else:
        print("\nАвтоматически проекты не найдены — можно указать пути вручную.")
    print("Добавьте проекты (по одному каталогу). Пустой ввод завершает выбор.")
    projects = []
    while True:
        selection = ask("Номер из списка или полный путь (Enter = готово)")
        if not selection:
            break
        path = candidates[int(selection)-1] if selection.isdigit() and 0 < int(selection) <= len(candidates) else selection
        local = safe_local(path)
        if not local.is_dir():
            print("Каталога пока нет. Он будет создан при инициализации.")
        candidate_name = re.sub(r"[^a-zA-Z0-9_-]", "-", local.name).strip("-")[:35] or "project"
        name = ask("Уникальное имя проекта на SSD", candidate_name)
        proposed = {"name": name, "local": str(local)}
        safe_config({"version": 3, "remote_root": remote_root, "projects": projects + [proposed]})
        projects.append(proposed)
    if not projects:
        abort("Нет выбранных проектов; конфигурация не изменена")
    cfg = safe_config({"version": 3, "remote_root": remote_root, "projects": projects})
    remote_details(cfg)
    if CONFIG.exists() and ask("Заменить текущий список проектов? (введите REPLACE)") != "REPLACE":
        abort("Настройка отменена. Существующая конфигурация не изменена")
    atomic_json(CONFIG, cfg)
    print("\nСохранено:", CONFIG)
    print("Первое действие: меню → Диагностика, затем инициализация каждого проекта")


def add_project(cfg):
    loc = ask("Полный путь к каталогу (может существовать)")
    local = safe_local(loc)
    name = ask("Имя на SSD (латиница)", re.sub(r"[^A-Za-z0-9_-]", "-", local.name).strip("-")[:35] or "Project")
    cfg2 = {**cfg, "projects": cfg["projects"] + [{"name": name, "local": str(local)}]}
    safe_config(cfg2)
    atomic_json(CONFIG, cfg2)
    print("Добавлен", name, "; перед синхронизацией инициализируйте его")


def remove_project(cfg):
    show_status(cfg)
    name = ask("Имя проекта для удаления ТОЛЬКО из конфигурации")
    matching = [p for p in cfg["projects"] if p["name"] == name]
    if not matching:
        abort("Проект не найден")
    if len(cfg["projects"]) < 2:
        abort("Нельзя удалить последний проект. Используйте setup для полной перенастройки")
    if ask("Файлы на АРМ и SSD НЕ удаляются. Подтвердите REMOVE") != "REMOVE":
        print("Отменено")
        return
    new_cfg = {**cfg, "projects": [p for p in cfg["projects"] if p["name"] != name]}
    atomic_json(CONFIG, new_cfg)
    print("Проект удалён из списка. Сами файлы и локальное состояние сохранены")


def schedule_install(minutes=10):
    if not 5 <= minutes <= 1440:
        abort("Интервал расписания: от 5 до 1440 минут")
    cfg = load_config()
    for p in cfg["projects"]:
        local, remote, state = project_state(cfg, p, read_only=True)
        status = local_baseline_status(local, remote, state)
        if status != "Локальная база корректна; WebDAV не проверен":
            abort(f"Расписание не включено: {p['name']}: {status}. "
                  "Сначала инициализируйте ВСЕ проекты и проверьте их состояние")
    python = Path(sys.executable).resolve()
    script = Path(__file__).resolve()
    # Frozen CLI has the entrypoint bundled into the executable: never pass
    # codex_sync.py as a script to a packaged executable.
    frozen = bool(getattr(sys, 'frozen', False))
    executable = f'"{python}"' if frozen else f'"{python}" "{script}"'
    if os.name == "nt":
        wrapper = APP_DIR / "run_scheduled.cmd"
        # cmd path quoting, no password on command line
        if any(c in str(APP_DIR) for c in ('\r', '\n', '"', '%', '!', '^', '&', '|', '<', '>')):
            abort('Неподдерживаемые спецсимволы в CODEX_SYNC_HOME для Windows-планировщика')
        wrapper.write_text(f'@echo off\r\nset "CODEX_SYNC_HOME={APP_DIR}"\r\n'
                           f'{executable} run --project all >> "{APP_DIR / "scheduler.log"}" 2>&1\r\n', encoding="utf-8")
        action = f'cmd.exe /c ""{wrapper}""'
        run_process(["schtasks.exe", "/Create", "/TN", "CodexKeeneticSync", "/SC", "MINUTE",
                     "/MO", str(minutes), "/TR", action, "/IT", "/F"])
        print("Планировщик Windows создан. Запуск под текущей учётной записью.")
    elif sys.platform.startswith("linux"):
        user_dir = HOME / ".config/systemd/user"
        user_dir.mkdir(parents=True, exist_ok=True)
        service = user_dir / "codex-keenetic-sync.service"
        timer = user_dir / "codex-keenetic-sync.timer"
        # systemd argument quoting: paths with % special escape, reject newlines.
        for s in (str(python), str(script), str(APP_DIR)):
            if any(x in s for x in ("\n", "\r", "\"", "%", "\\")):
                abort("Неподдерживаемые символы в путях для systemd")
        service.write_text("[Unit]\nDescription=Codex Keenetic project sync\n"
                           "[Service]\nType=oneshot\n"
                           f'Environment="CODEX_SYNC_HOME={APP_DIR}"\n'
                           f'ExecStart={executable} run --project all\n', encoding="utf-8")
        timer.write_text("[Unit]\nDescription=Codex Keenetic sync timer\n"
                         f"[Timer]\nOnBootSec=3min\nOnUnitInactiveSec={minutes}min\nPersistent=true\n"
                         "[Install]\nWantedBy=timers.target\n", encoding="utf-8")
        run_process(["systemctl", "--user", "daemon-reload"])
        run_process(["systemctl", "--user", "enable", "--now", "codex-keenetic-sync.timer"])
        print("systemd user timer включён (пока активна пользовательская сессия)")
    else:
        abort("Расписание поддерживается только в Windows и Linux")


def schedule_remove():
    if os.name == "nt":
        run_process(["schtasks.exe", "/Delete", "/TN", "CodexKeeneticSync", "/F"], check=False)
    elif sys.platform.startswith("linux"):
        run_process(["systemctl", "--user", "disable", "--now", "codex-keenetic-sync.timer"], check=False)
    print("Автоматический запуск выключен")


def show_readonly_plan(cfg, project_name='all'):
    """Read-only, offline project plan: no host creation, no subprocess or WebDAV writes."""
    for p in select_projects(cfg, project_name):
        local, remote, state = project_state(cfg, p, read_only=True)
        print(f"ПЛАН (ТОЛЬКО ЧТЕНИЕ): {p['name']}")
        print(f'  Локальная папка: {local}')
        print(f'  SSD WebDAV: {remote}')
        print(f'  Папка существует: {local.is_dir()}')
        marker = state / 'initialized.json'
        print(f'  Есть локальная база: {marker.is_file()}')
        print('  НЕ проверяет удалённую сторону, не рассчитывает точный diff, '
              'не создаёт файлов и не запускает rclone')


def show_status(cfg):
    print("\nВерсия", VERSION, "|", platform.system(), "| Конфигурация:", CONFIG)
    print("SSD:", cfg["remote_root"])
    for p in cfg["projects"]:
        loc, remote, st = project_state(cfg, p, read_only=True)
        status = local_baseline_status(loc, remote, st)
        print(f"  {p['name']}: {loc}  →  {remote} | {status}")


def cli(args):
    if args.action == "setup":
        wizard(); return
    if args.action == "selftest":
        if not (ROOT / "tests").is_dir():
            abort("Отсутствует каталог tests")
        run_process([sys.executable, "-m", "unittest", "discover", "-s", str(ROOT / "tests"), "-v", "-t", str(ROOT)])
        return
    if args.action == "publish-legacy":
        cfg = load_config()
        projects = select_projects(cfg, args.project)
        if len(projects) != 1:
            abort("Публикация требует выбора одного проекта")
        publish_legacy_project(cfg, projects[0], apply=args.apply, ack_backup=args.ack_backup)
        return
    if args.action in ("filters-upgrade", "rebaseline"):
        cfg = load_config()
        projects = select_projects(cfg, args.project)
        if len(projects) != 1:
            abort("Миграция выполняется строго для одного проекта за раз")
        if args.action == "filters-upgrade":
            filters_upgrade(cfg, projects[0], apply=args.apply, ack_backup=args.ack_backup)
        else:
            rebaseline(cfg, projects[0], source=args.source, apply=args.apply,
                       ack_backup=args.ack_backup)
        return
    if args.action == "schedule":
        if args.schedule_action == "install":
            schedule_install(args.minutes)
        else:
            schedule_remove()
        return
    cfg = load_config()
    if args.action == "discover-remote":
        result = discover_remote_projects(cfg)
        if args.json:
            print(json.dumps({"projects": result}, ensure_ascii=False))
        else:
            print("Новые проекты на SSD:", ", ".join(result) if result else "не найдены")
        return
    if args.action == "discover-projects":
        # Independent discovery: an offline router does not hide local projects.
        local = []
        registered = {str(safe_local(p["local"])).casefold() for p in cfg["projects"]}
        for path in discover_candidates(include_hints=False):
            if str(safe_local(path)).casefold() not in registered:
                local.append(path)
        remote, remote_error = [], None
        try:
            remote = discover_remote_projects(cfg)
        except (SyncError, OSError, ValueError):
            remote_error = "SSD/WebDAV недоступен или список проектов не прошёл проверку"
        result = {"local_projects": local, "remote_projects": remote, "remote_error": remote_error}
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print("Локальные кандидаты:", ', '.join(local) if local else 'не найдены')
            print("Новые на SSD:", ', '.join(remote) if remote else remote_error or 'не найдены')
        return
    if args.action == "plan":
        show_readonly_plan(cfg, args.project); return
    if args.action == "status":
        show_status(cfg); return
    if args.action == "doctor":
        doctor(cfg, online=args.online); return
    if args.action == "connection-check":
        check_connection(cfg); return
    if args.action == "history":
        show_history(cfg, args.project, online=args.online); return
    if args.action == "add":
        add_project(cfg); return
    if args.action == "remove":
        remove_project(cfg); return
    if args.action == "check":
        remote_details(cfg)
        if getattr(args, "lock_test", False):
            dav, base = prepare_dav(cfg)
            for p in select_projects(cfg, args.project):
                remote = project_remote(cfg, p)
                rclone("mkdir", remote)
                print("Проверяю условные операции WebDAV:", remote)
                conditional_capabilities(dav, build_remote_url(base, remote))
                print("Проверка условных операций успешно завершена")
        else:
            for p in select_projects(cfg, args.project):
                sync_one(cfg, p, "check")
        return
    if args.action in ("init", "run"):
        jobs = int(getattr(args, "jobs", 1))
        if not 1 <= jobs <= 3:
            abort("Число параллельных заданий должно быть от 1 до 3")
        projects = select_projects(cfg, args.project)
        # Initial baseline setup is deliberately sequential. Independent run
        # jobs can overlap: every project has its own remote lock/state/workdir.
        if args.action == "init" and jobs > 1:
            abort("Первичная инициализация выполняется только последовательно (--jobs 1)")

        def work(proj):
            sync_one(cfg, proj, args.action, source=getattr(args, "source", None), apply=getattr(args, "apply", False),
                     dry_run=getattr(args, "dry_run", False))
            return proj["name"]

        failures = []
        if jobs == 1 or len(projects) < 2:
            for p in projects:
                try:
                    work(p)
                except (SyncError, OSError, ValueError) as ex:
                    print(f"ОШИБКА в проекте {p['name']}: {ex}", file=sys.stderr)
                    failures.append(p["name"])
        else:
            with ThreadPoolExecutor(max_workers=min(jobs, len(projects))) as pool:
                pending = {pool.submit(work, p): p["name"] for p in projects}
                for task in as_completed(pending):
                    try:
                        task.result()
                    except (SyncError, OSError, ValueError) as ex:
                        name = pending[task]
                        print(f"ОШИБКА в проекте {name}: {ex}", file=sys.stderr)
                        failures.append(name)
        if failures:
            abort("Не завершены проекты: " + ", ".join(sorted(failures)))
        return
    abort("Неизвестное действие")


def menu():
    while True:
        print("\n" + "="*52)
        print(" Codex Keenetic Sync", VERSION, "— Windows / Ubuntu")
        print("="*52)
        print(" 1  Настройка с обнаружением проектов")
        print(" 2  Список проектов и состояние")
        print(" 3  Добавить ещё один каталог")
        print(" 4  Проверить подключение (только чтение)")
        print(" 5  Первый запуск проекта")
        print(" 6  Синхронизировать все готовые проекты")
        print(" 7  Установить расписание")
        print(" 8  Отключить расписание")
        print(" 9  Убрать проект из списка (без удаления файлов)")
        print("10  Предварительный просмотр синхронизации")
        print("11  Самопроверка программы (автотесты)")
        print("12  Проверить поддержку блокировок WebDAV")
        print("13  Диагностика путей и совместимости Windows/Linux")
        print("14  Синхронизация независимых проектов параллельно (2 задания)")
        print("15  История версий и возможные конфликты (только чтение)")
        print("16  Миграция фильтров v0.5 (только после резервной копии)")
        print("17  Перестроить baseline после миграции (rebaseline)")
        print("18  Найти новые проекты на SSD (только чтение)")
        print("19  Опубликовать старый проект после проверки (v0.6.2)")
        print(" 0  Выход")
        choice = ask("Пункт меню")
        try:
            if choice == "0":
                return
            if choice == "1":
                wizard()
            elif choice == "2":
                show_status(load_config())
            elif choice == "3":
                add_project(load_config())
            elif choice == "4":
                cli(argparse.Namespace(action="check", project="all"))
            elif choice == "5":
                cfg = load_config(); show_status(cfg)
                name = ask("Имя проекта")
                direction = ask("Источник данных: local (этот АРМ) / remote (SSD)", "local")
                if ask("ВНИМАНИЕ: перед началом сделана отдельная резервная копия? (введите YES)") == "YES":
                    cli(argparse.Namespace(action="init", project=name, source=direction, apply=True))
            elif choice == "6":
                cli(argparse.Namespace(action="run", project="all", source=None, apply=False))
            elif choice == "7":
                schedule_install(int(ask("Интервал в минутах", "10")))
            elif choice == "8":
                schedule_remove()
            elif choice == "9":
                remove_project(load_config())
            elif choice == "10":
                cli(argparse.Namespace(action="run", project="all", source=None,
                                       apply=False, dry_run=True))
            elif choice == "11":
                cli(argparse.Namespace(action="selftest"))
            elif choice == "12":
                if ask("Будет создан и удалён временный файл на SSD. Подтвердите TEST") == "TEST":
                    cli(argparse.Namespace(action="check", project="all", lock_test=True))
            elif choice == "13":
                cli(argparse.Namespace(action="doctor", online=False))
            elif choice == "14":
                cli(argparse.Namespace(action="run", project="all", source=None, apply=False, jobs=2))
            elif choice == "15":
                cli(argparse.Namespace(action="history", project="all", online=False))
            elif choice == "16":
                cfg = load_config()
                name = ask("Имя ОДНОГО проекта для обновления профиля")
                filters_upgrade(cfg, select_projects(cfg, name)[0], apply=False)
                if ask("Отключены расписания на ВСЕХ АРМ, сделаны независимые бэкапы? Введите YES") == "YES":
                    filters_upgrade(cfg, select_projects(cfg, name)[0], apply=True, ack_backup=True)
            elif choice == "17":
                cfg = load_config()
                name = ask("Имя ОДНОГО проекта")
                direction = ask("Чья версия приоритетна: remote (SSD) или local (этот ПК)?", "remote")
                rebaseline(cfg, select_projects(cfg, name)[0], source=direction, apply=False)
                if ask("Сделаны резервные копии ОБЕИХ сторон? Введите YES") == "YES":
                    rebaseline(cfg, select_projects(cfg, name)[0], source=direction, apply=True, ack_backup=True)
            elif choice == "18":
                cli(argparse.Namespace(action="discover-remote", json=False))
            elif choice == "19":
                cfg = load_config()
                name = ask("Имя существующего проекта")
                project = select_projects(cfg, name)[0]
                publish_legacy_project(cfg, project)
                if ask("Сохранена независимая резервная копия? Введите YES") == "YES":
                    publish_legacy_project(cfg, project, apply=True, ack_backup=True)
        except (SyncError, ValueError, OSError, EOFError) as ex:
            print("ОШИБКА:", ex, file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description="Codex Keenetic Sync v" + VERSION + ": синхронизация проектов Windows/Ubuntu")
    sub = parser.add_subparsers(dest="action")
    for act in ("setup", "status", "add", "remove", "selftest"):
        sub.add_parser(act)
    discovery = sub.add_parser("discover-remote", help="Read-only discovery of initialized SSD projects")
    discovery.add_argument("--json", action="store_true", help="Machine-readable project list")
    discoveries = sub.add_parser("discover-projects", help="Read-only discovery of new local and SSD projects")
    discoveries.add_argument("--json", action="store_true", help="Machine-readable project candidates")
    h = sub.add_parser("history", help="Список сохранённых версий и возможных конфликтов (без удаления)")
    h.add_argument("--project", default="all")
    h.add_argument("--online", action="store_true", help="Дополнительно прочитать удалённую историю")
    d = sub.add_parser("doctor", help="Проверка конфигурации и совместимости каталогов")
    d.add_argument("--online", action="store_true", help="Проверить чтение WebDAV без записи")
    sub.add_parser('connection-check', help='Проверить WebDAV без проверки локальных проектов и без записи')
    for act in ("check", "init", "run"):
        s = sub.add_parser(act)
        s.add_argument("--project", default="all", help="Имя проекта или all")
        if act == "check":
            s.add_argument("--lock-test", action="store_true", help="Проверить WebDAV условные PUT/DELETE (временная запись)")
        if act == "run":
            s.add_argument("--jobs", type=int, default=1, help="Параллельных независимых проектов (1-3, по умолчанию 1)")
            s.add_argument("--dry-run", action="store_true", help="Без передачи пользовательских файлов, но с временными WebDAV PUT/DELETE")
        if act == "init":
            s.add_argument("--source", choices=("local", "remote"))
            s.add_argument("--apply", action="store_true")
    f = sub.add_parser("filters-upgrade", help="Миграция старого v0.5 фильтра (проверить MIGRATION.md)")
    f.add_argument("--project", required=True)
    f.add_argument("--apply", action="store_true")
    f.add_argument("--ack-backup", action="store_true")
    pub = sub.add_parser("publish-legacy", help="Подтвердить готовность старого проекта после сверки содержимого")
    pub.add_argument("--project", required=True)
    pub.add_argument("--apply", action="store_true")
    pub.add_argument("--ack-backup", action="store_true")
    rb = sub.add_parser("rebaseline", help="Явное перестроение базы bisync после смены фильтров/пустых папок")
    rb.add_argument("--project", required=True)
    rb.add_argument("--source", choices=("local", "remote"))
    rb.add_argument("--apply", action="store_true")
    rb.add_argument("--ack-backup", action="store_true")
    p = sub.add_parser("plan", help="Read-only offline plan; no temporary WebDAV writes")
    p.add_argument("--project", default="all")
    s = sub.add_parser("schedule")
    s.add_argument("schedule_action", choices=("install", "remove"))
    s.add_argument("--minutes", type=int, default=10)
    args = parser.parse_args()
    try:
        if args.action is None:
            menu()
        else:
            cli(args)
    except (SyncError, OSError, ValueError) as ex:
        print("ОШИБКА:", ex, file=sys.stderr)
        raise SystemExit(1)


def _configure_cli_encoding():
    """Use UTF-8 for redirected output and legacy Windows code pages.

    Windows installations and CI runners may otherwise select cp1252/cp866,
    which cannot print our Russian help and diagnostic messages. Only the CLI
    process is changed; imports and embedded test streams are not modified.
    """
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError, AttributeError):
                pass


if __name__ == "__main__":
    _configure_cli_encoding()
    main()
