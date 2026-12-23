"""Чистые HTTP-обработчики автообновления Отклик v4.3.0 (строго Python stdlib)."""

from __future__ import annotations

import ipaddress
import logging
import re
from collections.abc import Callable, Mapping
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from job_radar.updater import (
    GitCheckoutBlockedError,
    UpdaterError,
    check_for_updates,
    dismiss_update_version,
    prepare_and_apply_update,
)

logger = logging.getLogger(__name__)

UPDATES_ROUTES: tuple[str, ...] = (
    "/api/v4/updates/status",
    "/api/v4/updates/dismiss",
    "/api/v4/updates/apply",
)

__all__ = [
    "UPDATES_ROUTES",
    "handle_updates_status",
    "handle_updates_dismiss",
    "handle_updates_apply",
    "handle_v43_updates_get",
    "handle_v43_updates_post",
]

_DASH_RE = re.compile(r"[\u2012\u2013\u2014\u2015\u2212]")
_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")
_TRUTHY_FLAGS: frozenset[str] = frozenset({"1", "true", "yes", "on"})


def _default_base_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def _clean_text(value: Any) -> str:
    txt = str(value or "")
    if not txt:
        return ""
    txt = _EMOJI_RE.sub("", txt)
    txt = _DASH_RE.sub("-", txt)
    return re.sub(r"[ \t]{2,}", " ", txt).strip()


def _clean_deep(obj: Any) -> Any:
    if isinstance(obj, str):
        return _clean_text(obj)
    if isinstance(obj, list):
        return [_clean_deep(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _clean_deep(v) for k, v in obj.items()}
    return obj


def _is_loopback_ip(client_ip: str | None) -> bool:
    if client_ip is None:
        return True
    raw = str(client_ip).strip()
    if not raw:
        return True
    low = raw.lower()
    if low in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"):
        return True
    try:
        addr = ipaddress.ip_address(raw)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            return addr.ipv4_mapped.is_loopback
        return addr.is_loopback
    except ValueError:
        return False


def _parse_force_flag(query_params: Any) -> bool:
    if query_params is None:
        return False
    if isinstance(query_params, str):
        parsed = parse_qs(query_params.lstrip("?"))
        raw_vals = parsed.get("force")
        if not raw_vals:
            return False
        return str(raw_vals[0]).strip().lower() in _TRUTHY_FLAGS
    if isinstance(query_params, Mapping):
        raw = query_params.get("force")
        if raw is None:
            return False
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            return bool(raw)
        if isinstance(raw, (list, tuple)):
            if not raw:
                return False
            val = raw[0]
            if isinstance(val, bool):
                return val
            return str(val).strip().lower() in _TRUTHY_FLAGS
        return str(raw).strip().lower() in _TRUTHY_FLAGS
    return False


def handle_updates_status(
    query_params: Any = None,
    *,
    base_dir: Path | None = None,
    client_ip: str | None = None,
    current_version: str | None = None,
    fetch_fn: Any = None,
    now_fn: Any = None,
) -> tuple[dict[str, Any], HTTPStatus]:
    """Обработчик GET /api/v4/updates/status?force=0|1."""
    if not _is_loopback_ip(client_ip):
        return (
            {"ok": False, "error": "Проверка обновлений доступна только локально (127.0.0.1)."},
            HTTPStatus.FORBIDDEN,
        )
    root = Path(base_dir).resolve() if base_dir is not None else _default_base_dir()
    force = _parse_force_flag(query_params)
    status_payload = check_for_updates(
        root,
        force=force,
        current_version=current_version,
        fetch_fn=fetch_fn,
        now_fn=now_fn,
    )
    response: dict[str, Any] = {
        "ok": bool(status_payload.get("ok", False)),
        "current_version": str(status_payload.get("current_version") or ""),
        "latest_version": str(status_payload.get("latest_version") or ""),
        "update_available": bool(status_payload.get("update_available", False)),
        "dismissed": bool(status_payload.get("dismissed", False)),
        "release_url": str(status_payload.get("release_url") or ""),
        "release_notes": str(status_payload.get("release_notes") or ""),
        "asset_name": str(status_payload.get("asset_name") or ""),
        "asset_size": int(status_payload.get("asset_size") or 0),
        "can_auto_apply": bool(status_payload.get("can_auto_apply", False)),
        "reason": str(status_payload.get("reason") or ""),
        "block_reason": str(status_payload.get("block_reason") or ""),
        "checked_at": str(status_payload.get("checked_at") or ""),
    }
    if status_payload.get("error"):
        response["error"] = str(status_payload["error"])
    return (_clean_deep(response), HTTPStatus.OK)


def handle_updates_dismiss(
    body: Any = None,
    *,
    base_dir: Path | None = None,
    client_ip: str | None = None,
) -> tuple[dict[str, Any], HTTPStatus]:
    """Обработчик POST /api/v4/updates/dismiss ({ version })."""
    if not _is_loopback_ip(client_ip):
        return (
            {"ok": False, "error": "Управление обновлениями доступно только локально (127.0.0.1)."},
            HTTPStatus.FORBIDDEN,
        )
    root = Path(base_dir).resolve() if base_dir is not None else _default_base_dir()
    safe_body = body if isinstance(body, Mapping) else {}
    version = str(safe_body.get("version") or "").strip()
    try:
        norm_ver = dismiss_update_version(root, version)
        return ({"ok": True, "dismissed_version": norm_ver}, HTTPStatus.OK)
    except UpdaterError as exc:
        return ({"ok": False, "error": _clean_text(exc)}, HTTPStatus.BAD_REQUEST)


def handle_updates_apply(
    body: Any = None,
    shutdown_cb: Callable[[], None] | None = None,
    *,
    base_dir: Path | None = None,
    client_ip: str | None = None,
    append_log: Callable[[str], None] | None = None,
    current_version: str | None = None,
    release_meta: dict[str, Any] | None = None,
    fetch_fn: Any = None,
    download_file_fn: Any = None,
    download_text_fn: Any = None,
    spawn_helper: bool = True,
) -> tuple[dict[str, Any], HTTPStatus]:
    """Обработчик POST /api/v4/updates/apply."""
    _ = body
    if not _is_loopback_ip(client_ip):
        return (
            {"ok": False, "error": "Управление обновлениями доступно только локально (127.0.0.1)."},
            HTTPStatus.FORBIDDEN,
        )
    root = Path(base_dir).resolve() if base_dir is not None else _default_base_dir()
    try:
        result = prepare_and_apply_update(
            root,
            current_version=current_version,
            release_meta=release_meta,
            fetch_fn=fetch_fn,
            download_file_fn=download_file_fn,
            download_text_fn=download_text_fn,
            spawn_helper=spawn_helper,
        )
        version_str = str(result.get("version") or "")
        backup_dir = str(result.get("backup_dir") or "")
        if append_log is not None:
            append_log(
                f"[UPDATE] Подготовлено обновление до v{version_str}, "
                "создана резервная копия данных. Выполняем перезапуск..."
            )
        if shutdown_cb is not None:
            shutdown_cb()
        return (
            {
                "ok": True,
                "status": "applying",
                "version": version_str,
                "backup_dir": backup_dir,
            },
            HTTPStatus.OK,
        )
    except GitCheckoutBlockedError as exc:
        return (
            {
                "ok": False,
                "reason": "git_repo",
                "block_reason": "git_repo",
                "error": _clean_text(exc),
            },
            HTTPStatus.BAD_REQUEST,
        )
    except UpdaterError as exc:
        return (
            {"ok": False, "reason": exc.reason, "error": _clean_text(exc)},
            HTTPStatus.BAD_REQUEST,
        )
    except Exception as exc:
        logger.exception("Непредвиденная ошибка POST /api/v4/updates/apply")
        return (
            {"ok": False, "error": _clean_text(exc) or "Не удалось применить обновление"},
            HTTPStatus.BAD_REQUEST,
        )


def handle_v43_updates_get(
    raw_path: str,
    *,
    base_dir: Path | None = None,
    client_ip: str | None = None,
) -> tuple[dict[str, Any], HTTPStatus] | None:
    """Универсальный GET-диспетчер маршрутов /api/v4/updates/* (для интеграции в v4_api)."""
    parsed = urlparse(raw_path or "")
    if parsed.path != "/api/v4/updates/status":
        return None
    qs = parse_qs(parsed.query)
    return handle_updates_status(qs, base_dir=base_dir, client_ip=client_ip)


def handle_v43_updates_post(
    raw_path: str,
    body: dict[str, Any] | None = None,
    *,
    base_dir: Path | None = None,
    client_ip: str | None = None,
    append_log: Callable[[str], None] | None = None,
    shutdown_cb: Callable[[], None] | None = None,
) -> tuple[dict[str, Any], HTTPStatus] | None:
    """Универсальный POST-диспетчер маршрутов /api/v4/updates/* (для интеграции в v4_api)."""
    parsed = urlparse(raw_path or "")
    if parsed.path == "/api/v4/updates/dismiss":
        return handle_updates_dismiss(body, base_dir=base_dir, client_ip=client_ip)
    if parsed.path == "/api/v4/updates/apply":
        return handle_updates_apply(
            body,
            shutdown_cb=shutdown_cb,
            base_dir=base_dir,
            client_ip=client_ip,
            append_log=append_log,
        )
    return None
