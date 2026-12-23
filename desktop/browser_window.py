"""Нативное окно приложения Отклик v4.2 (pywebview / WebView2) с автоматическим fallback.

Основной режим: чистое окно Windows через ``pywebview`` (``gui="edgechromium"``)
на встроенном Microsoft Edge WebView2 Runtime - без меню Edge, Copilot, расширений
и панели перевода. При отсутствии ``pywebview`` или WebView2 выполняется мягкий
откат на очищенный ``msedge.exe --app=...`` или системный браузер.
"""

from __future__ import annotations

import base64
import binascii
import importlib
import inspect
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import webbrowser
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from desktop.icon_gen import ensure_app_ico_file, set_windows_app_user_model_id

logger = logging.getLogger(__name__)

_CREATE_NO_WINDOW = 0x08000000
_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost"})

NATIVE_WINDOW_TITLE = "Отклик"
NATIVE_WINDOW_WIDTH = 1440
NATIVE_WINDOW_HEIGHT = 900
NATIVE_WINDOW_MIN_SIZE = (1100, 720)
NATIVE_WINDOW_GUI = "edgechromium"

CLEAN_EDGE_APP_FLAGS: tuple[str, ...] = (
    "--no-first-run",
    "--disable-extensions",
    "--disable-sync",
    "--disable-features=msEdgeSidebarV2,Translate",
)

_WEBVIEW2_CLIENT_GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
_INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_DATA_URI_PREFIX_RE = re.compile(r"^data:[^;]*;base64,", re.IGNORECASE)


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


def sanitize_download_filename(filename: str, *, default: str = "download.bin") -> str:
    """Очищает имя скачиваемого файла от путей и недопустимых символов Windows."""
    raw = str(filename or "").strip()
    # Берём только последний сегмент пути (защита от path traversal)
    base = raw.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = _INVALID_FILENAME_RE.sub("_", base).strip(" .")
    if not cleaned:
        return default
    if len(cleaned) > 180:
        stem, dot, ext = cleaned.rpartition(".")
        if dot and stem and len(ext) <= 20:
            cleaned = f"{stem[: 179 - len(ext)]}.{ext}"
        else:
            cleaned = cleaned[:180]
    return cleaned


def _unique_target_path(directory: Path, filename: str) -> Path:
    """Подбирает уникальное имя файла в каталоге, чтобы не перезаписать существующий."""
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    for idx in range(1, 1000):
        alt = directory / f"{stem} ({idx}){suffix}"
        if not alt.exists():
            return alt
    return directory / f"{stem}_{os.getpid()}{suffix}"


def _filter_supported_kwargs(func: Callable[..., Any], kwargs: dict[str, Any]) -> dict[str, Any]:
    """Оставляет только аргументы, поддерживаемые сигнатурой ``func``."""
    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError):
        return dict(kwargs)
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return dict(kwargs)
    return {k: v for k, v in kwargs.items() if k in sig.parameters}


def is_webview2_runtime_available(
    *,
    winreg_mod: Any | None = None,
    platform_name: str | None = None,
) -> bool:
    """Проверяет наличие установленного Microsoft Edge WebView2 Runtime в реестре Windows."""
    eff_platform = platform_name if platform_name is not None else sys.platform
    if eff_platform != "win32":
        return False

    reg = winreg_mod
    if reg is None:
        try:
            import winreg

            reg = winreg
        except ImportError:
            return False

    hklm = getattr(reg, "HKEY_LOCAL_MACHINE", None)
    hkcu = getattr(reg, "HKEY_CURRENT_USER", None)
    key_read = getattr(reg, "KEY_READ", 0x20019)

    candidates: list[tuple[Any, str]] = []
    if hklm is not None:
        candidates.append(
            (hklm, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{_WEBVIEW2_CLIENT_GUID}")
        )
        candidates.append(
            (hklm, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{_WEBVIEW2_CLIENT_GUID}")
        )
    if hkcu is not None:
        candidates.append(
            (hkcu, rf"Software\Microsoft\EdgeUpdate\Clients\{_WEBVIEW2_CLIENT_GUID}")
        )

    for root, subkey in candidates:
        try:
            with reg.OpenKey(root, subkey, 0, key_read) as key:
                version, _ = reg.QueryValueEx(key, "pv")
            ver_str = str(version or "").strip()
            if ver_str and ver_str != "0.0.0.0":
                return True
        except OSError:
            continue
    return False


def load_pywebview_module(*, import_fn: Callable[[str], Any] | None = None) -> Any | None:
    """Лениво импортирует ``webview`` (pywebview), возвращая None при отсутствии."""
    importer = import_fn if import_fn is not None else importlib.import_module
    try:
        mod = importer("webview")
    except (ImportError, OSError, RuntimeError) as exc:
        logger.debug("Модуль pywebview недоступен: %s", exc)
        return None
    if mod is None or not hasattr(mod, "create_window") or not hasattr(mod, "start"):
        return None
    return mod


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


def build_chromium_app_command(
    browser_exe: Path | str,
    url: str,
    *,
    clean_flags: bool = True,
) -> list[str]:
    """Формирует командную строку запуска Edge/Chrome в режиме ``--app=``."""
    safe_url = validate_app_url(url)
    cmd = [str(browser_exe), f"--app={safe_url}"]
    if clean_flags:
        cmd.extend(CLEAN_EDGE_APP_FLAGS)
    return cmd


def select_window_backend(
    *,
    prefer_tab: bool = False,
    prefer_native: bool = True,
    platform_name: str | None = None,
    webview_module: Any | None = None,
    import_fn: Callable[[str], Any] | None = None,
    webview2_available_fn: Callable[[], bool] | None = None,
    browser_exe: Path | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    exists_fn: Callable[[Path], bool] | None = None,
) -> str:
    """Определяет оптимальный бэкенд окна: ``pywebview``, ``app_window`` или ``browser_tab``."""
    if prefer_tab:
        return "browser_tab"

    eff_platform = platform_name if platform_name is not None else sys.platform
    if prefer_native and eff_platform == "win32":
        wv = webview_module if webview_module is not None else load_pywebview_module(import_fn=import_fn)
        if wv is not None:
            check_wv2 = (
                webview2_available_fn
                if webview2_available_fn is not None
                else lambda: is_webview2_runtime_available(platform_name=eff_platform)
            )
            try:
                if bool(check_wv2()):
                    return "pywebview"
            except Exception as exc:
                logger.debug("Ошибка проверки WebView2 Runtime: %s", exc)

    if eff_platform == "win32" or browser_exe is not None:
        exe = (
            Path(browser_exe)
            if browser_exe is not None
            else find_chromium_app_browser(env=env, which_fn=which_fn, exists_fn=exists_fn)
        )
        if exe is not None:
            return "app_window"

    return "browser_tab"


class OtklikJsApi:
    """JS-API bridge для нативного окна pywebview (``window.pywebview.api``)."""

    def __init__(self, *, downloads_dir: Path | None = None) -> None:
        self._window: Any = None
        self._webview_mod: Any = None
        self._downloads_dir = Path(downloads_dir) if downloads_dir is not None else None

    def _attach_window(self, window: Any, webview_mod: Any = None) -> None:
        self._window = window
        self._webview_mod = webview_mod

    def _resolve_downloads_dir(self) -> Path:
        target = self._downloads_dir if self._downloads_dir is not None else (Path.home() / "Downloads")
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _get_save_dialog_type(self) -> Any:
        wv = self._webview_mod
        if wv is not None:
            file_dialog_enum = getattr(wv, "FileDialog", None)
            if file_dialog_enum is not None and hasattr(file_dialog_enum, "SAVE"):
                return file_dialog_enum.SAVE
            if hasattr(wv, "SAVE_DIALOG"):
                return wv.SAVE_DIALOG
        return 20

    def save_file(self, filename: str, content_b64: str) -> dict[str, Any]:
        """Сохраняет переданный в base64 файл (например, .otklik-keys или .docx).

        При наличии активного окна открывает системный диалог сохранения Windows;
        если диалог недоступен, сохраняет файл в папку «Загрузки».
        """
        safe_name = sanitize_download_filename(filename)
        payload = str(content_b64 or "").strip()
        payload = _DATA_URI_PREFIX_RE.sub("", payload)
        try:
            raw_bytes = base64.b64decode(payload.encode("ascii"), validate=True)
        except (ValueError, binascii.Error, UnicodeEncodeError) as exc:
            return {
                "ok": False,
                "cancelled": False,
                "path": None,
                "error": f"Некорректные base64-данные: {exc}",
            }

        default_dir = self._resolve_downloads_dir()
        win = self._window
        if win is not None and hasattr(win, "create_file_dialog"):
            try:
                selected = win.create_file_dialog(
                    self._get_save_dialog_type(),
                    directory=str(default_dir),
                    save_filename=safe_name,
                )
                chosen: str | None = None
                if isinstance(selected, str):
                    chosen = selected.strip() or None
                elif isinstance(selected, (list, tuple)) and selected:
                    first = str(selected[0] or "").strip()
                    chosen = first or None

                if chosen is None:
                    return {"ok": False, "cancelled": True, "path": None}

                target = Path(chosen)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw_bytes)
                return {
                    "ok": True,
                    "cancelled": False,
                    "path": str(target),
                    "bytes": len(raw_bytes),
                }
            except Exception as exc:
                logger.warning("Диалог сохранения pywebview недоступен, сохраняю в Загрузки: %s", exc)

        try:
            target = _unique_target_path(default_dir, safe_name)
            target.write_bytes(raw_bytes)
            return {
                "ok": True,
                "cancelled": False,
                "path": str(target),
                "bytes": len(raw_bytes),
                "fallback": "downloads",
            }
        except OSError as exc:
            return {
                "ok": False,
                "cancelled": False,
                "path": None,
                "error": str(exc),
            }


_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x0010
_WM_SETICON = 0x0080
_ICON_SMALL = 0
_ICON_BIG = 1
_SM_CXICON = 11
_SM_CYICON = 12
_SM_CXSMICON = 49
_SM_CYSMICON = 50
_SW_RESTORE = 9


def focus_native_window_by_title(
    title: str = NATIVE_WINDOW_TITLE,
    *,
    platform_name: str | None = None,
) -> bool:
    """Находит существующее окно Windows по заголовку, разворачивает и выводит в фокус."""
    eff_platform = platform_name if platform_name is not None else sys.platform
    if eff_platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL

        hwnd = user32.FindWindowW(None, str(title or NATIVE_WINDOW_TITLE))
        if not hwnd:
            return False
        user32.ShowWindow(hwnd, _SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception as exc:
        logger.debug("Не удалось сфокусировать окно %r через Win32: %s", title, exc)
        return False


def _extract_window_hwnd(window: Any, title: str | None = None, *, user32: Any = None) -> int:
    """Извлекает HWND нативного окна из WinForms-объекта pywebview или через FindWindowW."""
    native = getattr(window, "native", None)
    if native is not None:
        raw_handle = getattr(native, "Handle", None)
        if raw_handle is not None:
            try:
                if hasattr(raw_handle, "ToInt64"):
                    hwnd_val = int(raw_handle.ToInt64())
                else:
                    hwnd_val = int(raw_handle)
                if hwnd_val:
                    return hwnd_val
            except (TypeError, ValueError, OSError):
                pass
        for attr in ("hwnd", "Handle"):
            cand = getattr(native, attr, None)
            if cand is not None:
                try:
                    hwnd_val = int(cand)
                    if hwnd_val:
                        return hwnd_val
                except (TypeError, ValueError):
                    continue

    direct_hwnd = getattr(window, "_hwnd", None)
    if direct_hwnd:
        try:
            hwnd_val = int(direct_hwnd)
            if hwnd_val:
                return hwnd_val
        except (TypeError, ValueError):
            pass

    if user32 is not None:
        lookup_title = str(title or getattr(window, "title", "") or NATIVE_WINDOW_TITLE)
        found = user32.FindWindowW(None, lookup_title)
        if found:
            return int(found)
    return 0


def apply_win32_window_icon(
    window: Any,
    ico_path: Path,
    *,
    title: str | None = None,
    platform_name: str | None = None,
) -> tuple[bool, list[int]]:
    """Принудительно выставляет иконку ICON_SMALL/ICON_BIG окну Windows через WM_SETICON."""
    eff_platform = platform_name if platform_name is not None else sys.platform
    if eff_platform != "win32":
        return False, []
    icon_file = Path(ico_path)
    if not icon_file.is_file():
        return False, []

    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.SendMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        hwnd = _extract_window_hwnd(window, title=title, user32=user32)
        if not hwnd:
            return False, []

        cx_sm = max(16, int(user32.GetSystemMetrics(_SM_CXSMICON) or 16))
        cy_sm = max(16, int(user32.GetSystemMetrics(_SM_CYSMICON) or 16))
        cx_big = max(32, int(user32.GetSystemMetrics(_SM_CXICON) or 32))
        cy_big = max(32, int(user32.GetSystemMetrics(_SM_CYICON) or 32))

        icon_str = str(icon_file.resolve())
        hicon_sm = user32.LoadImageW(None, icon_str, _IMAGE_ICON, cx_sm, cy_sm, _LR_LOADFROMFILE)
        hicon_big = user32.LoadImageW(None, icon_str, _IMAGE_ICON, cx_big, cy_big, _LR_LOADFROMFILE)

        handles: list[int] = []
        if hicon_sm:
            user32.SendMessageW(hwnd, _WM_SETICON, _ICON_SMALL, int(hicon_sm))
            handles.append(int(hicon_sm))
        if hicon_big:
            user32.SendMessageW(hwnd, _WM_SETICON, _ICON_BIG, int(hicon_big))
            handles.append(int(hicon_big))
        return bool(handles), handles
    except Exception as exc:
        logger.debug("Не удалось применить иконку окна через WM_SETICON: %s", exc)
        return False, []


def _destroy_win32_icons(handles: list[int]) -> None:
    """Освобождает хэндлы Win32-иконок при закрытии окна."""
    if not handles or sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        for handle in handles:
            if handle:
                try:
                    user32.DestroyIcon(handle)
                except Exception:
                    pass
    except Exception:
        pass


class NativeWebViewController:
    """Управляет жизненным циклом нативного окна Windows на базе pywebview / WebView2."""

    def __init__(
        self,
        url: str,
        *,
        title: str = NATIVE_WINDOW_TITLE,
        width: int = NATIVE_WINDOW_WIDTH,
        height: int = NATIVE_WINDOW_HEIGHT,
        min_size: tuple[int, int] = NATIVE_WINDOW_MIN_SIZE,
        gui: str = NATIVE_WINDOW_GUI,
        minimize_to_tray: bool = True,
        start_hidden: bool = False,
        storage_path: Path | None = None,
        downloads_dir: Path | None = None,
        icon_path: Path | None = None,
        webview_module: Any | None = None,
        import_fn: Callable[[str], Any] | None = None,
        on_window_closed: Callable[[], None] | None = None,
    ) -> None:
        self.url = validate_app_url(url)
        self.title = str(title or NATIVE_WINDOW_TITLE)
        self.width = int(width)
        self.height = int(height)
        self.min_size = (int(min_size[0]), int(min_size[1]))
        self.gui = str(gui or NATIVE_WINDOW_GUI)
        self.minimize_to_tray = bool(minimize_to_tray)
        self.start_hidden = bool(start_hidden)
        self.storage_path = Path(storage_path) if storage_path is not None else None
        self.icon_path = Path(icon_path) if icon_path is not None else None
        self._webview_module = webview_module
        self._import_fn = import_fn
        self._on_window_closed = on_window_closed

        self.js_api = OtklikJsApi(downloads_dir=downloads_dir)
        self._lock = threading.Lock()
        self._window: Any = None
        self._allow_close = False
        self._started = False
        self._running = False
        self._hidden = bool(start_hidden)
        self._hide_timer: threading.Timer | None = None
        self._window_hicons: list[int] = []
        self._icon_applied = False

    @property
    def started(self) -> bool:
        with self._lock:
            return self._started

    @property
    def is_alive(self) -> bool:
        with self._lock:
            return self._running and self._window is not None

    @property
    def is_hidden(self) -> bool:
        with self._lock:
            return self._hidden

    def _cancel_pending_hide(self) -> None:
        timer = self._hide_timer
        self._hide_timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def _safe_hide(self) -> None:
        with self._lock:
            self._hide_timer = None
            win = self._window
            if win is None or self._allow_close:
                return
            self._hidden = True
        try:
            win.hide()
        except Exception as exc:
            logger.debug("Не удалось скрыть окно pywebview: %s", exc)

    def handle_closing(self) -> bool:
        """Обработчик события ``closing``: сворачивает в трей вместо выхода."""
        with self._lock:
            should_hide = self.minimize_to_tray and not self._allow_close
            if should_hide:
                self._cancel_pending_hide()
                # Отложенный вызов hide() исключает реентерабельность внутри FormClosing WinForms
                timer = threading.Timer(0.01, self._safe_hide)
                timer.daemon = True
                self._hide_timer = timer
                timer.start()
                return False
        return True

    def _resolve_icon_path(self) -> Path | None:
        if self.icon_path is not None and self.icon_path.is_file():
            return self.icon_path
        if self._webview_module is None:
            try:
                target_dir = self.storage_path.parent if self.storage_path is not None else None
                ico = ensure_app_ico_file(target_dir)
                self.icon_path = ico
                return ico
            except Exception as exc:
                logger.debug("Не удалось подготовить иконку окна: %s", exc)
        return self.icon_path if (self.icon_path is not None and self.icon_path.is_file()) else None

    def _apply_window_icon(self) -> bool:
        with self._lock:
            if self._icon_applied:
                return True
            win = self._window
            ico = self.icon_path
        if win is None or ico is None or not ico.is_file():
            return False
        ok, handles = apply_win32_window_icon(win, ico, title=self.title)
        if ok:
            with self._lock:
                self._window_hicons.extend(handles)
                self._icon_applied = True
        return ok

    def show_and_focus(self) -> bool:
        """Мгновенно показывает окно из трея и выводит его на передний план."""
        with self._lock:
            self._cancel_pending_hide()
            win = self._window
            if win is None:
                return False
            self._hidden = False
            need_icon = not self._icon_applied

        try:
            if hasattr(win, "restore"):
                try:
                    win.restore()
                except Exception:
                    pass
            win.show()
            if need_icon:
                self._apply_window_icon()
            if hasattr(win, "on_top"):
                try:
                    win.on_top = True
                    win.on_top = False
                except Exception:
                    pass
            if sys.platform == "win32" and self._webview_module is None:
                focus_native_window_by_title(self.title)
            return True
        except Exception as exc:
            logger.warning("Не удалось показать нативное окно: %s", exc)
            return False

    def hide(self) -> bool:
        """Скрывает нативное окно в трей."""
        with self._lock:
            win = self._window
            if win is None:
                return False
            self._hidden = True
        try:
            win.hide()
            return True
        except Exception as exc:
            logger.debug("Не удалось скрыть нативное окно: %s", exc)
            return False

    def request_close(self) -> None:
        """Разрешает реальное закрытие окна и завершает цикл pywebview."""
        with self._lock:
            self._cancel_pending_hide()
            self._allow_close = True
            win = self._window
        if win is not None:
            try:
                win.destroy()
            except Exception as exc:
                logger.debug("Ошибка при закрытии нативного окна: %s", exc)

    def _configure_webview_settings(self, wv: Any) -> None:
        settings = getattr(wv, "settings", None)
        if isinstance(settings, dict):
            settings["ALLOW_DOWNLOADS"] = True
            settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

    def run(self, *, on_started: Callable[[], None] | None = None) -> bool:
        """Создаёт окно и запускает GUI-цикл pywebview (вызывать в главном потоке)."""
        wv = (
            self._webview_module
            if self._webview_module is not None
            else load_pywebview_module(import_fn=self._import_fn)
        )
        if wv is None:
            raise RuntimeError("Библиотека pywebview не установлена")

        self._configure_webview_settings(wv)
        set_windows_app_user_model_id()
        eff_icon_path = self._resolve_icon_path()

        create_kwargs = _filter_supported_kwargs(
            wv.create_window,
            {
                "width": self.width,
                "height": self.height,
                "min_size": self.min_size,
                "js_api": self.js_api,
                "hidden": self.start_hidden,
                "text_select": True,
                "confirm_close": False,
            },
        )
        window = wv.create_window(self.title, self.url, **create_kwargs)
        self.js_api._attach_window(window, wv)

        with self._lock:
            self._window = window
            self._running = True
            self._icon_applied = False

        events = getattr(window, "events", None)
        if events is not None and hasattr(events, "closing"):
            try:
                events.closing += self.handle_closing
            except Exception as exc:
                logger.debug("Не удалось подписаться на closing: %s", exc)
        if events is not None and hasattr(events, "shown"):
            try:
                events.shown += self._apply_window_icon
            except Exception as exc:
                logger.debug("Не удалось подписаться на shown: %s", exc)

        def _on_gui_ready() -> None:
            with self._lock:
                self._started = True
            self._apply_window_icon()
            if on_started is not None:
                try:
                    on_started()
                except Exception as exc:
                    logger.debug("Ошибка callback on_started: %s", exc)

        start_raw: dict[str, Any] = {
            "func": _on_gui_ready,
            "gui": self.gui,
            "debug": False,
        }
        if eff_icon_path is not None and eff_icon_path.is_file():
            start_raw["icon"] = str(eff_icon_path)
        if self.storage_path is not None:
            self.storage_path.mkdir(parents=True, exist_ok=True)
            start_raw["private_mode"] = False
            start_raw["storage_path"] = str(self.storage_path)

        start_kwargs = _filter_supported_kwargs(wv.start, start_raw)
        try:
            wv.start(**start_kwargs)
            with self._lock:
                self._started = True
            return True
        finally:
            with self._lock:
                self._running = False
                self._window = None
                closed_unexpectedly = not self._allow_close
                handles_to_free = list(self._window_hicons)
                self._window_hicons.clear()
                self._icon_applied = False
            _destroy_win32_icons(handles_to_free)
            self.js_api._attach_window(None, None)
            if closed_unexpectedly and self._on_window_closed is not None:
                try:
                    self._on_window_closed()
                except Exception:
                    pass


def open_app_window(
    url: str,
    *,
    prefer_tab: bool = False,
    clean_flags: bool = False,
    browser_exe: Path | None = None,
    popen_fn: Callable[..., Any] | None = None,
    webbrowser_open_fn: Callable[..., bool] | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    exists_fn: Callable[[Path], bool] | None = None,
    platform_name: str | None = None,
) -> str:
    """Открывает ``url`` в окне приложения (Edge/Chrome ``--app=``) либо во вкладке браузера.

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
            cmd = build_chromium_app_command(exe, safe_url, clean_flags=clean_flags)
            try:
                runner(cmd, **kwargs)
                return "app_window"
            except OSError as exc:
                logger.warning("Не удалось открыть %s в режиме --app: %s", exe, exc)

    wb_open(safe_url)
    return "browser_tab"


def open_desktop_window(
    url: str,
    *,
    prefer_tab: bool = False,
    prefer_native: bool = True,
    minimize_to_tray: bool = True,
    start_hidden: bool = False,
    storage_path: Path | None = None,
    downloads_dir: Path | None = None,
    icon_path: Path | None = None,
    webview_module: Any | None = None,
    import_fn: Callable[[str], Any] | None = None,
    webview2_available_fn: Callable[[], bool] | None = None,
    browser_exe: Path | None = None,
    popen_fn: Callable[..., Any] | None = None,
    webbrowser_open_fn: Callable[..., bool] | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    exists_fn: Callable[[Path], bool] | None = None,
    platform_name: str | None = None,
    on_controller_created: Callable[[NativeWebViewController], None] | None = None,
    on_started: Callable[[], None] | None = None,
    on_window_closed: Callable[[], None] | None = None,
) -> str:
    """Выбирает и запускает нативное окно pywebview или откатывается на очищенный Edge/браузер.

    Возвращает фактически использованный режим: ``"pywebview"``, ``"app_window"``,
    ``"browser_tab"`` или ``"minimized_fallback"``.
    """
    safe_url = validate_app_url(url)
    backend = select_window_backend(
        prefer_tab=prefer_tab,
        prefer_native=prefer_native,
        platform_name=platform_name,
        webview_module=webview_module,
        import_fn=import_fn,
        webview2_available_fn=webview2_available_fn,
        browser_exe=browser_exe,
        env=env,
        which_fn=which_fn,
        exists_fn=exists_fn,
    )

    if backend == "pywebview":
        controller = NativeWebViewController(
            safe_url,
            minimize_to_tray=minimize_to_tray,
            start_hidden=start_hidden,
            storage_path=storage_path,
            downloads_dir=downloads_dir,
            icon_path=icon_path,
            webview_module=webview_module,
            import_fn=import_fn,
            on_window_closed=on_window_closed,
        )
        if on_controller_created is not None:
            on_controller_created(controller)
        try:
            controller.run(on_started=on_started)
            return "pywebview"
        except Exception as exc:
            logger.exception(
                "Не удалось запустить нативное окно WebView2 (%s), переход на fallback Edge/браузер",
                exc,
            )
            if start_hidden:
                return "minimized_fallback"

    if start_hidden and not prefer_tab:
        return "minimized_fallback"

    return open_app_window(
        safe_url,
        prefer_tab=prefer_tab,
        clean_flags=True,
        browser_exe=browser_exe,
        popen_fn=popen_fn,
        webbrowser_open_fn=webbrowser_open_fn,
        env=env,
        which_fn=which_fn,
        exists_fn=exists_fn,
        platform_name=platform_name,
    )
