"""Открытие локального интерфейса Отклика в отдельном окне браузера (--app=)."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import webbrowser
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_CREATE_NO_WINDOW = 0x08000000
_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost"})


def validate_app_url(url: str) -> str:
    """Разрешает только безопасные локальные HTTP/HTTPS URL."""
    cleaned = str(url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Недопустимая схема URL: {parsed.scheme!r}")
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_HOSTS:
        raise ValueError(f"Разрешены только локальные адреса, получено: {host!r}")
    if parsed.port is not None and not (1 <= parsed.port <= 65535):
        raise ValueError(f"Недопустимый порт в URL: {parsed.port!r}")
    return cleaned


def find_chromium_app_browser(
    *,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    exists_fn: Callable[[Path], bool] | None = None,
) -> Path | None:
    """Ищет Microsoft Edge или Google Chrome для запуска в режиме ``--app=``."""
    cur_env = env if env is not None else os.environ
    check_exists = exists_fn if exists_fn is not None else Path.exists
    lookup = which_fn if which_fn is not None else shutil.which

    roots: list[Path] = []
    for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        val = str(cur_env.get(key) or "").strip()
        if val:
            roots.append(Path(val))

    rel_paths = (
        Path("Microsoft") / "Edge" / "Application" / "msedge.exe",
        Path("Google") / "Chrome" / "Application" / "chrome.exe",
    )
    for rel in rel_paths:
        for root in roots:
            candidate = root / rel
            try:
                if check_exists(candidate):
                    return candidate
            except OSError:
                continue

    for binary in ("msedge", "chrome", "microsoft-edge", "google-chrome"):
        found = lookup(binary)
        if found:
            return Path(found)
    return None


def open_app_window(
    url: str,
    *,
    prefer_tab: bool = False,
    browser_exe: Path | None = None,
    popen_fn: Callable[..., Any] | None = None,
    webbrowser_open_fn: Callable[..., bool] | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    exists_fn: Callable[[Path], bool] | None = None,
    platform_name: str | None = None,
) -> str:
    """Открывает ``url`` в окне приложения (Edge/Chrome) либо во вкладке браузера.

    Возвращает способ запуска: ``"app_window"`` или ``"browser_tab"``.
    """
    safe_url = validate_app_url(url)
    wb_open = webbrowser_open_fn if webbrowser_open_fn is not None else webbrowser.open
    eff_platform = platform_name if platform_name is not None else sys.platform

    if prefer_tab:
        wb_open(safe_url, new=2)
        return "browser_tab"

    if eff_platform == "win32" or browser_exe is not None:
        exe = (
            Path(browser_exe)
            if browser_exe is not None
            else find_chromium_app_browser(env=env, which_fn=which_fn, exists_fn=exists_fn)
        )
        if exe is not None:
            runner = popen_fn if popen_fn is not None else subprocess.Popen
            kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "close_fds": True,
            }
            if eff_platform == "win32":
                kwargs["creationflags"] = _CREATE_NO_WINDOW
            try:
                runner([str(exe), f"--app={safe_url}"], **kwargs)
                return "app_window"
            except OSError as exc:
                logger.warning("Не удалось открыть %s в режиме --app: %s", exe, exc)

    wb_open(safe_url)
    return "browser_tab"
