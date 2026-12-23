"""Безопасное автообновление Отклик (Otklik) через GitHub Releases с SSL fallback через хранилище ОС."""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import zipfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import certifi
import requests
from requests.adapters import HTTPAdapter

from job_radar import __version__

logger = logging.getLogger(__name__)

GITHUB_REPO = "owl-builds/job-radar"
RELEASES_LATEST_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
REQUEST_TIMEOUT_SEC = 6.0
CACHE_TTL_SEC = 24 * 60 * 60
UPDATE_STATE_FILENAME = ".update_state.json"
BACKUPS_DIRNAME = ".backups"
MAX_PRE_UPDATE_BACKUPS = 3
ALLOWED_DOWNLOAD_HOSTS: frozenset[str] = frozenset(
    {"github.com", "objects.githubusercontent.com"}
)
REQUIRED_ARCHIVE_FILES: tuple[str, ...] = (
    "job_radar/__init__.py",
    "job_radar/web_dist/index.html",
)

PRESERVED_ROOT_ENTRIES: frozenset[str] = frozenset(
    {
        ".env",
        "config.yaml",
        "vacancies.db",
        "vacancies.db-wal",
        "vacancies.db-shm",
        ".venv",
        "venv",
        "output",
        "logs",
        ".backups",
        "backups",
        ".update_state.json",
        ".git",
        ".state",
    }
)
PRESERVED_GLOBS: tuple[str, ...] = (
    "*.local.yaml",
    "*.otklik-keys",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "*.credentials.json",
    "google_credentials.json",
    "*.pdf",
    "*.docx",
    "*.doc",
    "*.rtf",
)
PRESERVED_PATHS: frozenset[str] = PRESERVED_ROOT_ENTRIES | frozenset(PRESERVED_GLOBS)
ALLOWED_PROFILE_TEMPLATE = "profiles/example_universal.yaml"

_GIT_BLOCK_MSG = (
    "Запущено из Git-репозитория: обновитесь через git pull, чтобы не затереть локальные правки"
)
_NO_ASSET_MSG = "В релизе на GitHub не найден архив Otklik-v*.zip"
_HOST_BLOCK_MSG = "Загрузка разрешена только с github.com и objects.githubusercontent.com"
SSL_OR_NETWORK_ERROR_MSG = (
    "Не удалось подключиться к GitHub для проверки обновлений (ошибка SSL-сертификата или сети)."
)
_RAW_ERROR_MARKERS: tuple[str, ...] = (
    "<urlopen error",
    "certificate_verify_failed",
    "_ssl.c",
    "traceback",
    "sslerror",
    "maxretryerror",
    "connectionerror",
)

_DASH_RE = re.compile(r"[\u2012\u2013\u2014\u2015\u2212]")
_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")
_SEMVER_RE = re.compile(r"^[vV]?(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.\-]+)?$")
_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")
_ASSET_ZIP_RE = re.compile(r"^Otklik-v.*\.zip$", re.IGNORECASE)

_MEM_CACHE_LOCK = threading.Lock()
_MEM_CACHE: dict[str, dict[str, Any]] = {}

_CREATE_NO_WINDOW = 0x08000000
_DETACHED_PROCESS = 0x00000008
_MAX_JSON_BYTES = 2 * 1024 * 1024
_MAX_ZIP_BYTES = 150 * 1024 * 1024
_MAX_ZIP_FILES = 15_000


class UpdaterError(RuntimeError):
    """Базовая ошибка проверки или применения обновления."""

    def __init__(self, message: str, *, reason: str = "update_error") -> None:
        super().__init__(_sanitize_text(message))
        self.reason = reason


class GitCheckoutBlockedError(UpdaterError):
    """Блокировка автообновления из ZIP внутри Git-репозитория разработчика."""

    def __init__(self, message: str = _GIT_BLOCK_MSG) -> None:
        super().__init__(message, reason="git_repo")


def _sanitize_text(value: Any) -> str:
    txt = str(value or "")
    if not txt:
        return ""
    txt = _EMOJI_RE.sub("", txt)
    txt = _DASH_RE.sub("-", txt)
    return txt.replace("\r\n", "\n").replace("\r", "\n").strip()


def _normalize_version_str(version: str) -> str:
    major, minor, patch = parse_semver(version)
    return f"{major}.{minor}.{patch}"


def parse_semver(version: str) -> tuple[int, int, int]:
    """Разбирает строку версии формата `v4.3.0` или `4.3.0` в кортеж `(major, minor, patch)`."""
    raw = str(version or "").strip()
    m = _SEMVER_RE.match(raw)
    if not m:
        raise UpdaterError(f"Некорректный формат версии: {raw}", reason="invalid_version")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def is_newer_version(latest: str, current: str) -> bool:
    """Возвращает True, если `latest` строго новее `current` по semver."""
    try:
        return parse_semver(latest) > parse_semver(current)
    except UpdaterError:
        return False


def is_allowed_download_url(url: str) -> bool:
    """Проверяет URL скачивания по строгому allowlist хостов GitHub HTTPS."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if host not in ALLOWED_DOWNLOAD_HOSTS:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port is not None and port != 443:
        return False
    return True


def is_git_checkout(root_dir: Path) -> bool:
    """Проверяет, является ли папка Git-репозиторием разработки."""
    return (Path(root_dir) / ".git").exists()


def is_preserved_relpath(rel_path: str | Path) -> bool:
    """Возвращает True, если относительный путь относится к защищённым данным пользователя."""
    norm = str(rel_path).replace("\\", "/").lstrip("/")
    if not norm or norm == ".":
        return True
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True
    if any(p == ".." for p in parts):
        return True

    first_low = parts[0].lower()
    if first_low in PRESERVED_ROOT_ENTRIES:
        return True

    norm_low = "/".join(parts).lower()
    name_low = parts[-1].lower()
    for pat in PRESERVED_GLOBS:
        pat_low = pat.lower()
        if fnmatch.fnmatch(name_low, pat_low) or fnmatch.fnmatch(norm_low, pat_low):
            return True

    # В папке profiles/ обновляется только публичный шаблон example_universal.yaml
    if first_low == "profiles" and len(parts) > 1 and norm_low != ALLOWED_PROFILE_TEMPLATE:
        return True

    return False


class _SystemSSLAdapter(HTTPAdapter):
    """HTTP-адаптер requests с системным хранилищем сертификатов ОС (без verify=False)."""

    @staticmethod
    def _build_system_context() -> ssl.SSLContext:
        ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
        ctx.load_default_certs(ssl.Purpose.SERVER_AUTH)
        return ctx

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> Any:
        kwargs["ssl_context"] = self._build_system_context()
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, *args: Any, **kwargs: Any) -> Any:
        kwargs["ssl_context"] = self._build_system_context()
        return super().proxy_manager_for(*args, **kwargs)


def _safe_user_error_message(exc: Exception) -> str:
    """Преобразует исключение в короткое понятное сообщение на русском без технических деталей."""
    if isinstance(exc, UpdaterError):
        raw = _sanitize_text(str(exc))
        low = raw.lower()
        if raw and not any(marker in low for marker in _RAW_ERROR_MARKERS):
            return raw
        return SSL_OR_NETWORK_ERROR_MSG
    return SSL_OR_NETWORK_ERROR_MSG


def _requests_get_with_ssl_fallback(
    url: str,
    *,
    headers: dict[str, str],
    timeout: float,
    stream: bool = False,
    enforce_allowlist: bool = False,
    max_redirects: int = 5,
) -> requests.Response:
    """Выполняет GET через certifi, а при SSLError повторяет через системное хранилище сертификатов."""
    cur_url = str(url or "").strip()
    for _ in range(max_redirects + 1):
        if enforce_allowlist and not is_allowed_download_url(cur_url):
            raise UpdaterError(_HOST_BLOCK_MSG, reason="blocked_host")

        resp: requests.Response
        try:
            with requests.Session() as sess:
                resp = sess.get(
                    cur_url,
                    headers=headers,
                    timeout=timeout,
                    verify=certifi.where(),
                    stream=stream,
                    allow_redirects=not enforce_allowlist,
                )
        except requests.exceptions.SSLError as ssl_exc:
            logger.warning(
                "SSL-ошибка через certifi для %s: %s. Повторяю через системное хранилище сертификатов.",
                cur_url,
                ssl_exc,
            )
            with requests.Session() as sys_sess:
                sys_sess.mount("https://", _SystemSSLAdapter())
                resp = sys_sess.get(
                    cur_url,
                    headers=headers,
                    timeout=timeout,
                    verify=True,
                    stream=stream,
                    allow_redirects=not enforce_allowlist,
                )

        if enforce_allowlist and resp.status_code in (301, 302, 303, 307, 308):
            location = str(resp.headers.get("Location") or "").strip()
            resp.close()
            if not location:
                raise UpdaterError(_HOST_BLOCK_MSG, reason="blocked_host")
            next_url = urllib.parse.urljoin(cur_url, location)
            if not is_allowed_download_url(next_url):
                raise UpdaterError(_HOST_BLOCK_MSG, reason="blocked_host")
            cur_url = next_url
            continue

        try:
            resp.raise_for_status()
        except Exception:
            resp.close()
            raise
        return resp

    raise UpdaterError("Превышено число перенаправлений при загрузке обновления", reason="too_many_redirects")


def _state_path(base_dir: Path) -> Path:
    return Path(base_dir).resolve() / UPDATE_STATE_FILENAME


def _read_state(base_dir: Path) -> dict[str, Any]:
    path = _state_path(base_dir)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(base_dir: Path, state: dict[str, Any]) -> None:
    path = _state_path(base_dir)
    try:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning("Не удалось сохранить %s: %s", UPDATE_STATE_FILENAME, exc)


def clear_update_cache(base_dir: Path | None = None) -> None:
    """Сбрасывает кэш проверок в памяти (используется тестами)."""
    with _MEM_CACHE_LOCK:
        if base_dir is None:
            _MEM_CACHE.clear()
        else:
            _MEM_CACHE.pop(str(Path(base_dir).resolve()), None)


def _default_fetch_json(url: str, headers: dict[str, str], timeout: float) -> dict[str, Any]:
    resp = _requests_get_with_ssl_fallback(
        url,
        headers=headers,
        timeout=timeout,
        stream=True,
        enforce_allowlist=False,
    )
    try:
        buf = bytearray()
        for chunk in resp.iter_content(chunk_size=32 * 1024):
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > _MAX_JSON_BYTES:
                raise UpdaterError("Ответ GitHub API превышает допустимый размер", reason="bad_response")
        data = json.loads(bytes(buf).decode("utf-8", errors="replace"))
    finally:
        resp.close()
    if not isinstance(data, dict):
        raise UpdaterError("GitHub API вернул неожиданный формат ответа", reason="bad_response")
    return data


def _default_download_to_file(
    url: str,
    dest_path: Path,
    headers: dict[str, str],
    timeout: float,
    max_bytes: int = _MAX_ZIP_BYTES,
) -> None:
    if not is_allowed_download_url(url):
        raise UpdaterError(_HOST_BLOCK_MSG, reason="blocked_host")
    resp = _requests_get_with_ssl_fallback(
        url,
        headers=headers,
        timeout=timeout,
        stream=True,
        enforce_allowlist=True,
    )
    total = 0
    try:
        with dest_path.open("wb") as out:
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise UpdaterError(
                        "Размер загружаемого файла превышает допустимый лимит",
                        reason="too_large",
                    )
                out.write(chunk)
    finally:
        resp.close()


def _default_download_text(url: str, headers: dict[str, str], timeout: float) -> str:
    if not is_allowed_download_url(url):
        raise UpdaterError(_HOST_BLOCK_MSG, reason="blocked_host")
    resp = _requests_get_with_ssl_fallback(
        url,
        headers=headers,
        timeout=timeout,
        stream=True,
        enforce_allowlist=True,
    )
    try:
        buf = bytearray()
        for chunk in resp.iter_content(chunk_size=32 * 1024):
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > _MAX_JSON_BYTES:
                raise UpdaterError("Файл контрольных сумм превышает допустимый размер", reason="too_large")
        return bytes(buf).decode("utf-8", errors="replace")
    finally:
        resp.close()


def _extract_release_meta(payload: dict[str, Any]) -> dict[str, Any]:
    tag_name = str(payload.get("tag_name") or "").strip()
    latest_version = _normalize_version_str(tag_name)
    html_url = str(payload.get("html_url") or "").strip()
    if html_url and not is_allowed_download_url(html_url):
        html_url = f"https://github.com/{GITHUB_REPO}/releases/tag/v{latest_version}"
    if not html_url:
        html_url = f"https://github.com/{GITHUB_REPO}/releases/tag/v{latest_version}"

    notes = _sanitize_text(payload.get("body") or "")
    if len(notes) > 4000:
        notes = notes[:4000].rstrip() + "..."

    asset_name = ""
    asset_url = ""
    asset_size = 0
    sha256sums_url = ""

    raw_assets = payload.get("assets")
    if isinstance(raw_assets, list):
        for item in raw_assets:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            dl_url = str(item.get("browser_download_url") or "").strip()
            if not name or not dl_url:
                continue
            if _ASSET_ZIP_RE.match(name) and not asset_url:
                if not is_allowed_download_url(dl_url):
                    raise UpdaterError(_HOST_BLOCK_MSG, reason="blocked_host")
                asset_name = name
                asset_url = dl_url
                try:
                    asset_size = max(0, int(item.get("size") or 0))
                except (TypeError, ValueError):
                    asset_size = 0
            elif name.upper() == "SHA256SUMS.TXT":
                if not is_allowed_download_url(dl_url):
                    raise UpdaterError(_HOST_BLOCK_MSG, reason="blocked_host")
                sha256sums_url = dl_url

    return {
        "latest_version": latest_version,
        "release_url": html_url,
        "release_notes": notes,
        "asset_name": asset_name,
        "asset_url": asset_url,
        "asset_size": asset_size,
        "sha256sums_url": sha256sums_url,
    }


def _build_status_payload(
    base_dir: Path,
    *,
    current_version: str,
    cached: dict[str, Any],
    ok: bool = True,
    error: str = "",
) -> dict[str, Any]:
    latest_version = str(cached.get("latest_version") or "").strip()
    dismissed_version = str(cached.get("dismissed_version") or "").strip()
    update_available = bool(latest_version) and is_newer_version(latest_version, current_version)

    dismissed = False
    if update_available and dismissed_version:
        try:
            dismissed = parse_semver(dismissed_version) == parse_semver(latest_version)
        except UpdaterError:
            dismissed = False

    asset_name = str(cached.get("asset_name") or "")
    asset_url = str(cached.get("asset_url") or "")
    try:
        asset_size = max(0, int(cached.get("asset_size") or 0))
    except (TypeError, ValueError):
        asset_size = 0

    if is_git_checkout(base_dir):
        can_auto_apply = False
        reason = "git_repo"
        block_reason = _GIT_BLOCK_MSG
    elif not asset_url:
        can_auto_apply = False
        reason = "no_asset"
        block_reason = _NO_ASSET_MSG
    else:
        can_auto_apply = True
        reason = ""
        block_reason = ""

    payload: dict[str, Any] = {
        "ok": ok,
        "current_version": _normalize_version_str(current_version),
        "latest_version": latest_version,
        "update_available": update_available,
        "dismissed": dismissed,
        "release_url": str(cached.get("release_url") or ""),
        "release_notes": _sanitize_text(cached.get("release_notes") or ""),
        "asset_name": asset_name,
        "asset_size": asset_size,
        "can_auto_apply": can_auto_apply,
        "reason": reason,
        "block_reason": block_reason,
        "checked_at": str(cached.get("checked_at") or ""),
    }
    if error:
        payload["error"] = _sanitize_text(error)
    return payload


def _is_cache_fresh(state: dict[str, Any], now_ts: float) -> bool:
    if not state.get("latest_version"):
        return False
    raw_ts = state.get("checked_ts")
    try:
        checked_ts = float(raw_ts)
    except (TypeError, ValueError):
        return False
    return 0 <= (now_ts - checked_ts) < CACHE_TTL_SEC


def check_for_updates(
    base_dir: Path,
    *,
    force: bool = False,
    current_version: str | None = None,
    fetch_fn: Callable[[str, dict[str, str], float], dict[str, Any]] | None = None,
    now_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Проверяет последний релиз на GitHub с 24-часовым кэшем в памяти и `.update_state.json`."""
    root = Path(base_dir).resolve()
    cur_ver = _normalize_version_str(current_version or __version__)
    cache_key = str(root)
    now_ts = float(now_fn()) if now_fn is not None else time.time()

    state: dict[str, Any] = {}
    with _MEM_CACHE_LOCK:
        mem = _MEM_CACHE.get(cache_key)
        if mem:
            state = dict(mem)
    disk_state = _read_state(root)
    if not state:
        state = dict(disk_state)
    elif disk_state.get("dismissed_version") and not state.get("dismissed_version"):
        state["dismissed_version"] = disk_state["dismissed_version"]

    if not force and _is_cache_fresh(state, now_ts):
        return _build_status_payload(root, current_version=cur_ver, cached=state, ok=True)

    headers = {
        "User-Agent": f"Otklik-Updater/{cur_ver}",
        "Accept": "application/vnd.github+json",
    }
    fetcher = fetch_fn or _default_fetch_json
    try:
        release_json = fetcher(RELEASES_LATEST_URL, headers, REQUEST_TIMEOUT_SEC)
        meta = _extract_release_meta(release_json)
    except (UpdaterError, requests.RequestException, urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        logger.warning("Проверка обновлений завершилась ошибкой: %s", exc)
        return _build_status_payload(
            root,
            current_version=cur_ver,
            cached=state,
            ok=not force,
            error=_safe_user_error_message(exc),
        )

    checked_iso = datetime.fromtimestamp(now_ts, tz=timezone.utc).isoformat()
    new_state = {
        **meta,
        "dismissed_version": str(disk_state.get("dismissed_version") or state.get("dismissed_version") or ""),
        "checked_at": checked_iso,
        "checked_ts": now_ts,
    }
    _write_state(root, new_state)
    with _MEM_CACHE_LOCK:
        _MEM_CACHE[cache_key] = dict(new_state)

    return _build_status_payload(root, current_version=cur_ver, cached=new_state, ok=True)


def dismiss_update_version(base_dir: Path, version: str) -> str:
    """Помечает указанную версию как пропущенную до выхода следующей."""
    root = Path(base_dir).resolve()
    norm = _normalize_version_str(version)
    state = _read_state(root)
    state["dismissed_version"] = norm
    _write_state(root, state)
    with _MEM_CACHE_LOCK:
        key = str(root)
        mem = dict(_MEM_CACHE.get(key) or {})
        mem.update(state)
        _MEM_CACHE[key] = mem
    return norm


def parse_sha256sums(content: str, asset_name: str) -> str | None:
    """Извлекает ожидаемый SHA-256 (hex) для указанного имени файла из `SHA256SUMS.txt`."""
    target_low = asset_name.strip().lower()
    for raw_line in (content or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = _SHA256_LINE_RE.match(line)
        if not m:
            continue
        digest = m.group(1).lower()
        fname = m.group(2).strip().replace("\\", "/").split("/")[-1].lower()
        if fname == target_low:
            return digest
    return None


def compute_file_sha256(file_path: Path) -> str:
    """Вычисляет SHA-256 файла в потоковом режиме."""
    h = hashlib.sha256()
    with Path(file_path).open("rb") as fh:
        while True:
            chunk = fh.read(64 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def verify_file_sha256(file_path: Path, expected_hex: str) -> bool:
    """Сверяет SHA-256 файла с ожидаемым hex-значением в constant-time режиме."""
    clean_expected = (expected_hex or "").strip().lower()
    if len(clean_expected) != 64:
        return False
    actual = compute_file_sha256(file_path)
    return hmac.compare_digest(actual, clean_expected)


def _is_symlink_zipinfo(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xF000
    return mode == 0xA000


def validate_and_extract_zip(zip_path: Path, extract_dir: Path) -> Path:
    """Проверяет ZIP на валидность, Zip Slip и структуру, затем распаковывает в `extract_dir`."""
    zpath = Path(zip_path)
    dest_root = Path(extract_dir).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    try:
        zf = zipfile.ZipFile(zpath, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise UpdaterError(f"Повреждённый архив обновления: {exc}", reason="bad_zip") from exc

    with zf:
        infos = zf.infolist()
        if not infos:
            raise UpdaterError("Архив обновления пуст", reason="bad_zip")
        if len(infos) > _MAX_ZIP_FILES:
            raise UpdaterError("Архив обновления содержит слишком много файлов", reason="bad_zip")

        total_uncompressed = 0
        for info in infos:
            raw_name = info.filename.replace("\\", "/")
            if not raw_name or "\x00" in raw_name:
                raise UpdaterError("Недопустимый путь внутри архива обновления", reason="zip_slip")
            if raw_name.startswith("/") or re.match(r"^[A-Za-z]:", raw_name):
                raise UpdaterError(f"Обнаружен абсолютный путь в архиве: {raw_name}", reason="zip_slip")
            parts = [p for p in raw_name.split("/") if p]
            if any(p == ".." for p in parts):
                raise UpdaterError(f"Обнаружен опасный путь в архиве (Zip Slip): {raw_name}", reason="zip_slip")
            if _is_symlink_zipinfo(info):
                raise UpdaterError(f"Символические ссылки в архиве запрещены: {raw_name}", reason="zip_slip")

            total_uncompressed += max(0, int(info.file_size))
            if total_uncompressed > _MAX_ZIP_BYTES * 2:
                raise UpdaterError("Распакованный архив превышает допустимый размер", reason="too_large")

            target_path = (dest_root / Path(*parts)).resolve() if parts else dest_root
            try:
                target_path.relative_to(dest_root)
            except ValueError as exc:
                raise UpdaterError(
                    f"Выход за пределы папки распаковки (Zip Slip): {raw_name}",
                    reason="zip_slip",
                ) from exc

        for info in infos:
            raw_name = info.filename.replace("\\", "/")
            parts = [p for p in raw_name.split("/") if p]
            if not parts:
                continue
            target_path = (dest_root / Path(*parts)).resolve()
            if info.is_dir():
                target_path.mkdir(parents=True, exist_ok=True)
                continue
            target_path.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target_path.open("wb") as dst:
                shutil.copyfileobj(src, dst)

    # Определяем корень проекта внутри архива (сам корень или единственная верхняя директория)
    content_root = dest_root
    top_entries = list(dest_root.iterdir())
    if len(top_entries) == 1 and top_entries[0].is_dir():
        if not (dest_root / REQUIRED_ARCHIVE_FILES[0]).is_file():
            content_root = top_entries[0]

    for rel_req in REQUIRED_ARCHIVE_FILES:
        if not (content_root / rel_req).is_file():
            raise UpdaterError(
                f"В архиве обновления отсутствует обязательный файл: {rel_req}",
                reason="invalid_layout",
            )
    return content_root


def _backup_sqlite_file(src_db: Path, dst_db: Path) -> None:
    try:
        with contextlib.closing(sqlite3.connect(str(src_db), timeout=5.0)) as src_conn:
            with contextlib.closing(sqlite3.connect(str(dst_db))) as dst_conn:
                src_conn.backup(dst_conn)
    except sqlite3.Error:
        shutil.copy2(src_db, dst_db)


def create_pre_update_backup(
    root_dir: Path,
    current_version: str,
    *,
    max_backups: int = MAX_PRE_UPDATE_BACKUPS,
) -> Path:
    """Создаёт резервную копию данных пользователя перед обновлением и хранит не более 3 последних."""
    root = Path(root_dir).resolve()
    backups_root = root / BACKUPS_DIRNAME
    backups_root.mkdir(parents=True, exist_ok=True)

    ver_clean = _normalize_version_str(current_version)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup_dir = backups_root / f"pre-update-{ver_clean}-{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=True)

    db_path = root / "vacancies.db"
    if db_path.is_file():
        _backup_sqlite_file(db_path, backup_dir / "vacancies.db")

    for name in ("vacancies.db-wal", "vacancies.db-shm", "config.yaml", ".env"):
        src = root / name
        if src.is_file():
            shutil.copy2(src, backup_dir / name)

    profiles_dir = root / "profiles"
    if profiles_dir.is_dir():
        for local_prof in profiles_dir.glob("*.local.yaml"):
            dst_prof = backup_dir / "profiles" / local_prof.name
            dst_prof.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(local_prof, dst_prof)

    # Ротация: оставляем только max_backups самых свежих папок pre-update-*
    existing = sorted(
        (p for p in backups_root.iterdir() if p.is_dir() and p.name.startswith("pre-update-")),
        key=lambda p: p.name,
        reverse=True,
    )
    keep = max(1, int(max_backups))
    for old_dir in existing[keep:]:
        shutil.rmtree(old_dir, ignore_errors=True)

    return backup_dir


def _sha256_if_exists(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        return compute_file_sha256(path)
    except OSError:
        return None


def apply_extracted_tree(extracted_root: Path, target_root: Path) -> dict[str, Any]:
    """Копирует файлы из распакованного обновления в корень, строго обходя защищённые данные."""
    src_root = Path(extracted_root).resolve()
    dst_root = Path(target_root).resolve()

    req_file = dst_root / "requirements.txt"
    old_req_hash = _sha256_if_exists(req_file)

    updated_files = 0
    skipped_preserved = 0

    for src_path in src_root.rglob("*"):
        if not src_path.is_file():
            continue
        rel = src_path.relative_to(src_root)
        if is_preserved_relpath(rel):
            skipped_preserved += 1
            continue
        dst_path = dst_root / rel
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(5):
            try:
                shutil.copy2(src_path, dst_path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.4)
        updated_files += 1

    new_req_hash = _sha256_if_exists(req_file)
    requirements_changed = old_req_hash != new_req_hash
    if requirements_changed:
        for marker in (
            dst_root / ".venv" / ".requirements.synced",
            dst_root / ".requirements.synced",
        ):
            if marker.is_file():
                try:
                    marker.unlink()
                except OSError:
                    pass

    return {
        "updated_files": updated_files,
        "skipped_preserved": skipped_preserved,
        "requirements_changed": requirements_changed,
    }


def _render_helper_script() -> str:
    """Формирует автономный Windows helper-скрипт `_apply_otklik_update.py` на чистом stdlib."""
    return '''"""Временный скрипт применения обновления Отклик (stdlib only)."""
import contextlib
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008


def _is_preserved(rel_path: str, preserved_entries: set[str], preserved_globs: list[str]) -> bool:
    norm = rel_path.replace("\\\\", "/").lstrip("/")
    if not norm or norm == ".":
        return True
    parts = [p for p in norm.split("/") if p]
    if not parts or any(p == ".." for p in parts):
        return True
    first_low = parts[0].lower()
    if first_low in preserved_entries:
        return True
    norm_low = "/".join(parts).lower()
    name_low = parts[-1].lower()
    for pat in preserved_globs:
        pl = pat.lower()
        if fnmatch.fnmatch(name_low, pl) or fnmatch.fnmatch(norm_low, pl):
            return True
    if first_low == "profiles" and len(parts) > 1 and norm_low != "profiles/example_universal.yaml":
        return True
    return False


def _sha256_if_exists(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def _wait_parent_exit(parent_pid: int, extra_timeout: float = 3.0) -> None:
    if not parent_pid or os.name != "nt":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        SYNCHRONIZE = 0x00100000
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(parent_pid))
        if handle:
            try:
                kernel32.WaitForSingleObject(handle, int(extra_timeout * 1000))
            finally:
                kernel32.CloseHandle(handle)
    except Exception:
        pass


def _relaunch(target_root: Path) -> None:
    bat_path = target_root / "Otklik_App.bat"
    pyw_path = target_root / "launch_otklik.pyw"
    venv_pyw = target_root / ".venv" / "Scripts" / "pythonw.exe"
    flags = (CREATE_NO_WINDOW | DETACHED_PROCESS) if os.name == "nt" else 0
    if bat_path.is_file() and os.name == "nt":
        subprocess.Popen(
            ["cmd.exe", "/c", str(bat_path)],
            cwd=str(target_root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
        )
    elif pyw_path.is_file():
        exe = str(venv_pyw) if venv_pyw.is_file() else sys.executable
        subprocess.Popen(
            [exe, str(pyw_path)],
            cwd=str(target_root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
        )


def main() -> int:
    job_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("job.json")
    job = json.loads(job_path.read_text(encoding="utf-8"))
    extracted_root = Path(job["extracted_root"]).resolve()
    target_root = Path(job["target_root"]).resolve()
    temp_root = Path(job["temp_root"]).resolve()
    parent_pid = int(job.get("parent_pid") or 0)
    preserved_entries = {str(x).lower() for x in job.get("preserved_root_entries", [])}
    preserved_globs = [str(x) for x in job.get("preserved_globs", [])]

    time.sleep(2.0)
    _wait_parent_exit(parent_pid, extra_timeout=3.0)

    req_file = target_root / "requirements.txt"
    old_req = _sha256_if_exists(req_file)

    for src in extracted_root.rglob("*"):
        if not src.is_file():
            continue
        rel = src.relative_to(extracted_root)
        if _is_preserved(str(rel), preserved_entries, preserved_globs):
            continue
        dst = target_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(5):
            try:
                shutil.copy2(src, dst)
                break
            except PermissionError:
                if attempt == 4:
                    break
                time.sleep(0.5)

    new_req = _sha256_if_exists(req_file)
    if old_req != new_req:
        for marker in (target_root / ".venv" / ".requirements.synced", target_root / ".requirements.synced"):
            if marker.is_file():
                try:
                    marker.unlink()
                except OSError:
                    pass

    try:
        _relaunch(target_root)
    except Exception:
        pass
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _spawn_helper_process(helper_path: Path, job_path: Path) -> None:
    creationflags = (_CREATE_NO_WINDOW | _DETACHED_PROCESS) if sys.platform == "win32" else 0
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = creationflags
    else:
        popen_kwargs["start_new_session"] = True
    subprocess.Popen([sys.executable, str(helper_path), str(job_path)], **popen_kwargs)


def prepare_and_apply_update(
    base_dir: Path,
    *,
    current_version: str | None = None,
    release_meta: dict[str, Any] | None = None,
    fetch_fn: Callable[[str, dict[str, str], float], dict[str, Any]] | None = None,
    download_file_fn: Callable[[str, Path, dict[str, str], float], None] | None = None,
    download_text_fn: Callable[[str, dict[str, str], float], str] | None = None,
    spawn_helper: bool = True,
) -> dict[str, Any]:
    """Скачивает обновление, проверяет SHA-256 и ZIP, создаёт бэкап и запускает helper-скрипт."""
    root = Path(base_dir).resolve()
    if is_git_checkout(root):
        raise GitCheckoutBlockedError()

    cur_ver = _normalize_version_str(current_version or __version__)
    headers = {
        "User-Agent": f"Otklik-Updater/{cur_ver}",
        "Accept": "application/vnd.github+json",
    }

    if release_meta is None:
        status = check_for_updates(root, force=True, current_version=cur_ver, fetch_fn=fetch_fn)
        if not status.get("ok"):
            raise UpdaterError(
                status.get("error") or "Не удалось получить сведения о последнем релизе",
                reason="fetch_failed",
            )
        state = _read_state(root)
        asset_url = str(state.get("asset_url") or "")
        sha256sums_url = str(state.get("sha256sums_url") or "")
        asset_name = str(status.get("asset_name") or state.get("asset_name") or "")
        latest_version = str(status.get("latest_version") or "")
    else:
        meta = _extract_release_meta(release_meta)
        asset_url = meta["asset_url"]
        sha256sums_url = meta["sha256sums_url"]
        asset_name = meta["asset_name"]
        latest_version = meta["latest_version"]

    if not asset_url or not asset_name:
        raise UpdaterError(_NO_ASSET_MSG, reason="no_asset")
    if not is_allowed_download_url(asset_url):
        raise UpdaterError(_HOST_BLOCK_MSG, reason="blocked_host")

    temp_root = Path(tempfile.mkdtemp(prefix="otklik_update_"))
    keep_temp = False
    try:
        zip_path = temp_root / asset_name
        dl_file = download_file_fn or _default_download_to_file
        try:
            dl_file(asset_url, zip_path, headers, 60.0)
        except (requests.RequestException, urllib.error.URLError, TimeoutError, OSError) as exc:
            logger.warning("Ошибка загрузки архива обновления %s: %s", asset_url, exc)
            raise UpdaterError(SSL_OR_NETWORK_ERROR_MSG, reason="network_error") from exc

        if sha256sums_url:
            if not is_allowed_download_url(sha256sums_url):
                raise UpdaterError(_HOST_BLOCK_MSG, reason="blocked_host")
            dl_text = download_text_fn or _default_download_text
            try:
                sums_text = dl_text(sha256sums_url, headers, REQUEST_TIMEOUT_SEC)
            except (requests.RequestException, urllib.error.URLError, TimeoutError, OSError) as exc:
                logger.warning("Ошибка загрузки SHA256SUMS.txt %s: %s", sha256sums_url, exc)
                raise UpdaterError(SSL_OR_NETWORK_ERROR_MSG, reason="network_error") from exc
            expected_sha = parse_sha256sums(sums_text, asset_name)
            if not expected_sha:
                raise UpdaterError(
                    f"В файле SHA256SUMS.txt не найдена контрольная сумма для {asset_name}",
                    reason="checksum_missing",
                )
            if not verify_file_sha256(zip_path, expected_sha):
                raise UpdaterError(
                    "Контрольная сумма SHA-256 архива обновления не совпала. Установка прервана.",
                    reason="checksum_mismatch",
                )

        extract_dir = temp_root / "extracted"
        content_root = validate_and_extract_zip(zip_path, extract_dir)
        backup_dir = create_pre_update_backup(root, cur_ver)

        helper_path = temp_root / "_apply_otklik_update.py"
        job_path = temp_root / "job.json"
        helper_path.write_text(_render_helper_script(), encoding="utf-8")
        job_payload = {
            "extracted_root": str(content_root),
            "target_root": str(root),
            "temp_root": str(temp_root),
            "parent_pid": os.getpid(),
            "preserved_root_entries": sorted(PRESERVED_ROOT_ENTRIES),
            "preserved_globs": list(PRESERVED_GLOBS),
        }
        job_path.write_text(json.dumps(job_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        if spawn_helper:
            _spawn_helper_process(helper_path, job_path)
        keep_temp = True

        return {
            "ok": True,
            "status": "applying",
            "version": latest_version,
            "backup_dir": str(backup_dir),
            "helper_path": str(helper_path),
            "job_path": str(job_path),
        }
    finally:
        if not keep_temp:
            shutil.rmtree(temp_root, ignore_errors=True)
