"""Нативная иконка в системном трее Windows (ctypes Win32 API, 0 внешних зависимостей)."""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from desktop.autostart import is_autostart_enabled, set_autostart_enabled
from desktop.browser_window import (
    NativeWebViewController,
    focus_native_window_by_title,
    open_app_window,
    open_desktop_window,
    select_window_backend,
)
from desktop.icon_gen import (
    ensure_app_ico_file,
    generate_otklik_icon,
    set_windows_app_user_model_id,
)
from desktop.notifications import register_tray_notifier, unregister_tray_notifier
from desktop.single_instance import (
    IPC_SHOW_WINDOW_MSG,
    RuntimeInfo,
    SingleInstanceGuard,
    cleanup_stale_runtime,
    get_ipc_window_name,
    is_pid_alive,
    is_running_instance_outdated,
    notify_existing_instance_show,
    probe_clipper_ping,
    read_runtime_info,
    remove_runtime_info,
    stop_existing_instance,
    wait_for_server_ready,
    write_runtime_info,
)

logger = logging.getLogger(__name__)

# Идентификаторы пунктов контекстного меню
MENU_OPEN = 1001
MENU_RUN_NOW = 1002
MENU_STATUS = 1003
MENU_OPEN_DATA = 1004
MENU_AUTOSTART = 1005
MENU_EXIT = 1006

# Win32-константы
_WS_POPUP = 0x80000000
_WS_EX_TOOLWINDOW = 0x00000080

_WM_NULL = 0x0000
_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_WM_QUERYENDSESSION = 0x0011
_WM_ENDSESSION = 0x0016
_WM_CONTEXTMENU = 0x007B
_WM_LBUTTONUP = 0x0202
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONUP = 0x0205
_WM_APP = 0x8000
_WM_APP_SHUTDOWN = _WM_APP + 1
_WM_APP_SHOW_WINDOW = IPC_SHOW_WINDOW_MSG
_WM_APP_TRAY = _WM_APP + 10

_NIM_ADD = 0x00000000
_NIM_MODIFY = 0x00000001
_NIM_DELETE = 0x00000002

_NIF_MESSAGE = 0x00000001
_NIF_ICON = 0x00000002
_NIF_TIP = 0x00000004
_NIF_INFO = 0x00000010
_NIIF_INFO = 0x00000001
_NIIF_NOSOUND = 0x00000010

_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x0010
_IDI_APPLICATION = 32512
_SM_CXSMICON = 49
_SM_CYSMICON = 50

_MF_STRING = 0x0000
_MF_CHECKED = 0x0008
_MF_SEPARATOR = 0x0800
_TPM_BOTTOMALIGN = 0x0020
_TPM_RIGHTBUTTON = 0x0002
_TPM_NONOTIFY = 0x0080
_TPM_RETURNCMD = 0x0100

_MSGFLT_ALLOW = 1
_TRAY_ICON_UID = 1
_MAX_TIP_UTF16_UNITS = 127
_MAX_INFO_TITLE_UNITS = 63
_MAX_INFO_TEXT_UNITS = 255


@dataclass(frozen=True)
class TrayMenuItem:
    """Описание одного пункта контекстного меню трея."""

    item_id: int
    label: str
    is_default: bool = False
    is_checked: bool = False
    separator_before: bool = False


def build_tray_menu_items(*, autostart_enabled: bool = False) -> list[TrayMenuItem]:
    """Формирует канонический список из 6 пунктов контекстного меню Отклика."""
    return [
        TrayMenuItem(item_id=MENU_OPEN, label="Открыть Отклик", is_default=True),
        TrayMenuItem(item_id=MENU_RUN_NOW, label="Запустить поиск сейчас"),
        TrayMenuItem(item_id=MENU_STATUS, label="Статус автопилота"),
        TrayMenuItem(item_id=MENU_OPEN_DATA, label="Открыть папку данных"),
        TrayMenuItem(
            item_id=MENU_AUTOSTART,
            label="Автозапуск с Windows",
            is_checked=bool(autostart_enabled),
            separator_before=True,
        ),
        TrayMenuItem(item_id=MENU_EXIT, label="Выход", separator_before=True),
    ]


def truncate_utf16(text: str, max_units: int = _MAX_TIP_UTF16_UNITS) -> str:
    """Усекает строку по целым символам так, чтобы UTF-16 не превышал ``max_units``."""
    if max_units <= 0:
        return ""
    total = 0
    out: list[str] = []
    for ch in str(text or ""):
        units = 2 if ord(ch) > 0xFFFF else 1
        if total + units > max_units:
            break
        out.append(ch)
        total += units
    return "".join(out)


def _http_json_no_proxy(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 3.0,
) -> tuple[int, dict[str, Any]]:
    """Отправляет HTTP-запрос на локальный сервер в обход системного прокси."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    headers: dict[str, str] = {}
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read()
        status = int(resp.status)
    parsed = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
    return status, parsed if isinstance(parsed, dict) else {}


def _open_data_folder(base_dir: Path) -> bool:
    """Открывает папку данных проекта в проводнике ОС."""
    target = str(Path(base_dir).resolve())
    try:
        if sys.platform == "win32" and hasattr(os, "startfile"):
            os.startfile(target)  # type: ignore[attr-defined]
            return True
        if sys.platform == "darwin":
            import subprocess

            subprocess.Popen(["open", target], close_fds=True)
            return True
        import subprocess

        subprocess.Popen(["xdg-open", target], close_fds=True)
        return True
    except OSError as exc:
        logger.warning("Не удалось открыть папку данных %s: %s", target, exc)
        return False


def _start_telegram_poller(base_dir: Path) -> Any | None:
    """Запускает фоновый TelegramCallbackPoller, если в .env заданы токен и chat_id."""
    try:
        env_path = base_dir / ".env"
        env_vals = dotenv_values(env_path) if env_path.exists() else {}
        tg_token = str(env_vals.get("TELEGRAM_BOT_TOKEN") or "").strip()
        tg_chat_id = str(env_vals.get("TELEGRAM_CHAT_ID") or "").strip()
        if not (tg_token and tg_chat_id):
            return None

        from job_radar.exporters.telegram_notifier import TelegramCallbackPoller
        from job_radar.gui_setup import _resolve_db_and_output

        db_poll, _ = _resolve_db_and_output(base_dir)
        poller = TelegramCallbackPoller(
            tg_token,
            tg_chat_id,
            db_poll,
            poll_timeout=25,
            base_dir=base_dir,
        )
        poller.start()
        return poller
    except Exception as exc:
        logger.warning("Не удалось запустить фоновый поллер Telegram: %s", exc)
        return None


def _build_win32_bindings() -> dict[str, Any]:
    """Создаёт Win32-структуры и функции ctypes с точными 64-битными сигнатурами."""
    import ctypes
    from ctypes import wintypes

    wparam_t = ctypes.c_size_t
    lparam_t = ctypes.c_ssize_t
    lresult_t = ctypes.c_ssize_t
    uint_ptr_t = ctypes.c_size_t
    wndproc_t = ctypes.WINFUNCTYPE(lresult_t, wintypes.HWND, wintypes.UINT, wparam_t, lparam_t)

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hWnd", wintypes.HWND),
            ("message", wintypes.UINT),
            ("wParam", wparam_t),
            ("lParam", lparam_t),
            ("time", wintypes.DWORD),
            ("pt", POINT),
        ]

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", wndproc_t),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class _TimeoutVersion(ctypes.Union):
        _fields_ = [("uTimeout", wintypes.UINT), ("uVersion", wintypes.UINT)]

    class NOTIFYICONDATAW(ctypes.Structure):
        _anonymous_ = ("_timeout_version",)
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("_timeout_version", _TimeoutVersion),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", GUID),
            ("hBalloonIcon", wintypes.HICON),
        ]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM

    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND

    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wparam_t, lparam_t]
    user32.DefWindowProcW.restype = lresult_t

    user32.GetMessageW.argtypes = [
        ctypes.POINTER(MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.GetMessageW.restype = ctypes.c_int

    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL

    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.restype = lresult_t

    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wparam_t, lparam_t]
    user32.PostMessageW.restype = wintypes.BOOL

    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None

    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT

    if hasattr(user32, "ChangeWindowMessageFilterEx"):
        user32.ChangeWindowMessageFilterEx.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.DWORD,
            wintypes.LPVOID,
        ]
        user32.ChangeWindowMessageFilterEx.restype = wintypes.BOOL

    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE

    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.LoadIconW.restype = wintypes.HICON

    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL

    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int

    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU

    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, uint_ptr_t, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL

    user32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
    user32.SetMenuDefaultItem.restype = wintypes.BOOL

    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL

    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL

    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.LPVOID,
    ]
    user32.TrackPopupMenu.restype = ctypes.c_int

    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    return {
        "ctypes": ctypes,
        "wintypes": wintypes,
        "WNDPROC": wndproc_t,
        "POINT": POINT,
        "MSG": MSG,
        "WNDCLASSEXW": WNDCLASSEXW,
        "NOTIFYICONDATAW": NOTIFYICONDATAW,
        "user32": user32,
        "shell32": shell32,
        "kernel32": kernel32,
    }


class DesktopTrayApp:
    """Управляет HTTP-сервером, поллером Telegram и нативной иконкой в трее Windows."""

    def __init__(
        self,
        base_dir: Path,
        *,
        server: Any,
        url: str,
        icon_path: Path | None = None,
        poller: Any | None = None,
        guard: SingleInstanceGuard | None = None,
        minimized: bool = False,
        prefer_tab: bool = False,
        headless_no_tray: bool = False,
        use_native_window: bool = True,
        open_window_fn: Callable[..., Any] | None = None,
        open_folder_fn: Callable[[Path], bool] | None = None,
        http_json_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
        is_autostart_fn: Callable[[Path], bool] | None = None,
        set_autostart_fn: Callable[[Path, bool], bool] | None = None,
    ) -> None:
        self.base_dir = Path(base_dir).resolve()
        self.server = server
        self.url = str(url).rstrip("/")
        self.port = int(server.server_address[1])
        self.icon_path = Path(icon_path) if icon_path is not None else None
        self.poller = poller
        self.guard = guard
        self.minimized = bool(minimized)
        self.prefer_tab = bool(prefer_tab)
        self.headless_no_tray = bool(headless_no_tray)
        self.use_native_window = bool(use_native_window)

        self._custom_open_window_fn = open_window_fn
        self._open_window_fn = open_window_fn if open_window_fn is not None else open_app_window
        self._open_folder_fn = open_folder_fn if open_folder_fn is not None else _open_data_folder
        self._http_json_fn = http_json_fn if http_json_fn is not None else _http_json_no_proxy
        self._is_autostart_fn = is_autostart_fn if is_autostart_fn is not None else is_autostart_enabled
        self._set_autostart_fn = set_autostart_fn if set_autostart_fn is not None else set_autostart_enabled

        self.shutdown_event = threading.Event()
        self._state_lock = threading.Lock()
        self._cleanup_lock = threading.Lock()
        self._cleaned = False
        self._run_action_busy = False
        self._hwnd: int | None = None
        self._hicon: Any = None
        self._hinstance: Any = None
        self._wndproc: Any = None
        self._win32: dict[str, Any] | None = None
        self._class_name = f"OtklikTrayWindow_{os.getpid()}_{id(self)}"
        self._ipc_window_name = get_ipc_window_name(self.base_dir)
        self._wm_taskbar_created = 0
        self._icon_added = False
        self._server_thread: threading.Thread | None = None
        self._tray_thread: threading.Thread | None = None
        self._tray_thread_id: int | None = None
        self._native_controller: NativeWebViewController | None = None
        self._last_tray_click_ts: float = 0.0
        self._tooltip = truncate_utf16("Отклик - локальный помощник по вакансиям")

    def open_or_focus_window(self) -> Any:
        """Поднимает существующее нативное окно или открывает fallback-окно при живом сервере."""
        if self.shutdown_event.is_set():
            return None
        with self._state_lock:
            native = self._native_controller
        if native is not None and native.is_alive:
            if native.show_and_focus():
                return "pywebview"
        if self._custom_open_window_fn is not None:
            return self._custom_open_window_fn(self.url, prefer_tab=self.prefer_tab)
        if not wait_for_server_ready(self.url, timeout=3.0, poll_interval=0.15):
            logger.warning("Отказ открытия окна: локальный сервер %s не отвечает HTTP 200", self.url)
            return None
        return open_app_window(self.url, prefer_tab=self.prefer_tab, clean_flags=True)

    def request_shutdown(self, reason: str = "requested") -> None:
        """Идемпотентно инициирует остановку приложения из любого потока."""
        if not self.shutdown_event.is_set():
            logger.info("Запрошено завершение работы: %s", reason)
            self.shutdown_event.set()
        with self._state_lock:
            hwnd = self._hwnd
            win32 = self._win32
            native = self._native_controller
        if native is not None:
            try:
                native.request_close()
            except Exception:
                pass
        if hwnd and win32 is not None:
            try:
                win32["user32"].PostMessageW(hwnd, _WM_APP_SHUTDOWN, 0, 0)
            except Exception:
                pass

    def _dispatch_async(self, name: str, fn: Callable[[], None]) -> threading.Thread:
        """Запускает действие меню в фоновом потоке, не блокируя WndProc."""

        def _runner() -> None:
            try:
                fn()
            except Exception as exc:
                logger.warning("Ошибка действия трея %s: %s", name, exc)

        thread = threading.Thread(target=_runner, name=f"tray-{name}", daemon=True)
        thread.start()
        return thread

    def handle_menu_command(self, cmd_id: int) -> threading.Thread | None:
        """Обрабатывает выбор пункта меню трея без блокировки оконного потока."""
        if cmd_id == MENU_OPEN:
            return self._dispatch_async("open", self.open_or_focus_window)

        if cmd_id == MENU_RUN_NOW:
            with self._state_lock:
                if self._run_action_busy:
                    self._show_balloon("Отклик", "Запуск уже отправляется.")
                    return None
                self._run_action_busy = True

            def _trigger_run() -> None:
                try:
                    status, body = self._http_json_fn(
                        f"{self.url}/api/run",
                        method="POST",
                        payload={"dry_run": False, "run_all_active": True},
                        timeout=5.0,
                    )
                    msg = str(body.get("message") or ("Поиск запущен." if status == 200 else f"HTTP {status}"))
                    self._show_balloon("Отклик", msg)
                except Exception as exc:
                    self._show_balloon("Отклик", f"Не удалось запустить поиск: {exc}")
                finally:
                    with self._state_lock:
                        self._run_action_busy = False

            return self._dispatch_async("run-now", _trigger_run)

        if cmd_id == MENU_STATUS:
            return self._dispatch_async("status", self._show_autopilot_status)

        if cmd_id == MENU_OPEN_DATA:
            return self._dispatch_async("open-data", lambda: self._open_folder_fn(self.base_dir))

        if cmd_id == MENU_AUTOSTART:

            def _toggle_autostart() -> None:
                current = bool(self._is_autostart_fn(self.base_dir))
                target = not current
                ok = bool(self._set_autostart_fn(self.base_dir, target))
                if ok:
                    text = "Автозапуск с Windows включён." if target else "Автозапуск с Windows отключён."
                else:
                    text = "Не удалось изменить параметр автозапуска."
                self._show_balloon("Отклик", text)

            return self._dispatch_async("autostart", _toggle_autostart)

        if cmd_id == MENU_EXIT:
            self.request_shutdown("menu_exit")
            return None

        return None

    def _show_autopilot_status(self) -> None:
        """Запрашивает живой статус сервера/планировщика и выводит в трее."""
        parts: list[str] = ["Сервер работает"]
        try:
            _, logs_data = self._http_json_fn(f"{self.url}/api/logs", method="GET", timeout=2.0)
            if logs_data.get("running"):
                parts.append("идёт поиск вакансий")
            else:
                parts.append("ожидание")
        except Exception:
            parts.append("статус запуска недоступен")

        try:
            _, sched = self._http_json_fn(f"{self.url}/api/scheduler/status", method="GET", timeout=3.0)
            if sched.get("configured"):
                nxt = str(sched.get("next_run") or "").strip()
                parts.append(f"расписание: {nxt}" if nxt else "расписание активно")
            else:
                parts.append("расписание выключено")
        except Exception:
            pass

        self._show_balloon("Статус автопилота", "; ".join(parts))

    def _make_nid(
        self,
        *,
        flags: int,
        info_title: str = "",
        info_text: str = "",
        silent: bool = True,
    ) -> Any:
        win32 = self._win32
        assert win32 is not None
        ctypes = win32["ctypes"]
        nid = win32["NOTIFYICONDATAW"]()
        nid.cbSize = ctypes.sizeof(win32["NOTIFYICONDATAW"])
        nid.hWnd = self._hwnd
        nid.uID = _TRAY_ICON_UID
        nid.uFlags = flags
        nid.uCallbackMessage = _WM_APP_TRAY
        nid.hIcon = self._hicon
        nid.szTip = truncate_utf16(self._tooltip, _MAX_TIP_UTF16_UNITS)
        if info_title or info_text:
            nid.szInfoTitle = truncate_utf16(info_title, _MAX_INFO_TITLE_UNITS)
            nid.szInfo = truncate_utf16(info_text, _MAX_INFO_TEXT_UNITS)
            nid.dwInfoFlags = _NIIF_INFO | (_NIIF_NOSOUND if silent else 0)
        return nid

    def show_notification(self, title: str, text: str, *, silent: bool = True) -> bool:
        """Показывает нативное уведомление Windows через активную иконку трея."""
        logger.info("%s: %s", title, text)
        with self._state_lock:
            win32 = self._win32
            hwnd = self._hwnd
            icon_added = self._icon_added
        if win32 is None or not hwnd or not icon_added:
            return False
        try:
            nid = self._make_nid(flags=_NIF_INFO, info_title=title, info_text=text, silent=silent)
            return bool(win32["shell32"].Shell_NotifyIconW(_NIM_MODIFY, win32["ctypes"].byref(nid)))
        except Exception:
            return False

    def _show_balloon(self, title: str, text: str) -> None:
        self.show_notification(title, text, silent=True)

    def _add_tray_icon(self, *, retries: int = 5, delay: float = 0.4) -> bool:
        win32 = self._win32
        if win32 is None or not self._hwnd:
            return False
        ctypes = win32["ctypes"]
        nid = self._make_nid(flags=_NIF_MESSAGE | _NIF_ICON | _NIF_TIP)
        for attempt in range(max(1, int(retries))):
            if win32["shell32"].Shell_NotifyIconW(_NIM_ADD, ctypes.byref(nid)):
                with self._state_lock:
                    self._icon_added = True
                register_tray_notifier(self.show_notification)
                return True
            if attempt + 1 < retries:
                time.sleep(delay)
        return False

    def _remove_tray_icon(self) -> None:
        unregister_tray_notifier(self.show_notification)
        with self._state_lock:
            win32 = self._win32
            hwnd = self._hwnd
            if not self._icon_added or win32 is None or not hwnd:
                return
            self._icon_added = False
        try:
            nid = win32["NOTIFYICONDATAW"]()
            nid.cbSize = win32["ctypes"].sizeof(win32["NOTIFYICONDATAW"])
            nid.hWnd = hwnd
            nid.uID = _TRAY_ICON_UID
            win32["shell32"].Shell_NotifyIconW(_NIM_DELETE, win32["ctypes"].byref(nid))
        except Exception:
            pass

    def _show_context_menu(self) -> None:
        win32 = self._win32
        if win32 is None or not self._hwnd:
            return
        user32 = win32["user32"]
        ctypes = win32["ctypes"]
        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            items = build_tray_menu_items(autostart_enabled=bool(self._is_autostart_fn(self.base_dir)))
            for item in items:
                if item.separator_before:
                    user32.AppendMenuW(hmenu, _MF_SEPARATOR, 0, None)
                flags = _MF_STRING
                if item.is_checked:
                    flags |= _MF_CHECKED
                user32.AppendMenuW(hmenu, flags, item.item_id, item.label)
                if item.is_default:
                    user32.SetMenuDefaultItem(hmenu, item.item_id, 0)

            pt = win32["POINT"]()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(self._hwnd)
            cmd = user32.TrackPopupMenu(
                hmenu,
                _TPM_RIGHTBUTTON | _TPM_RETURNCMD | _TPM_NONOTIFY | _TPM_BOTTOMALIGN,
                pt.x,
                pt.y,
                0,
                self._hwnd,
                None,
            )
            user32.PostMessageW(self._hwnd, _WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(hmenu)

        if cmd:
            self.handle_menu_command(int(cmd))

    def _load_tray_icon(self) -> Any:
        win32 = self._win32
        assert win32 is not None
        user32 = win32["user32"]
        ctypes = win32["ctypes"]
        if self.icon_path is not None and self.icon_path.exists():
            cx = max(16, int(user32.GetSystemMetrics(_SM_CXSMICON) or 16))
            cy = max(16, int(user32.GetSystemMetrics(_SM_CYSMICON) or 16))
            handle = user32.LoadImageW(None, str(self.icon_path), _IMAGE_ICON, cx, cy, _LR_LOADFROMFILE)
            if handle:
                return handle
        return user32.LoadIconW(None, ctypes.cast(ctypes.c_void_p(_IDI_APPLICATION), win32["wintypes"].LPCWSTR))

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        win32 = self._win32
        assert win32 is not None
        user32 = win32["user32"]
        try:
            if msg == _WM_APP_TRAY:
                event = int(lparam) & 0xFFFF
                if event in (_WM_LBUTTONUP, _WM_LBUTTONDBLCLK):
                    now = time.monotonic()
                    if now - self._last_tray_click_ts >= 0.35:
                        self._last_tray_click_ts = now
                        self.handle_menu_command(MENU_OPEN)
                    return 0
                if event in (_WM_RBUTTONUP, _WM_CONTEXTMENU):
                    self._show_context_menu()
                    return 0
                return 0

            if msg == _WM_APP_SHOW_WINDOW:
                self._dispatch_async("ipc-show", self.open_or_focus_window)
                return 1

            if self._wm_taskbar_created and msg == self._wm_taskbar_created:
                self._add_tray_icon(retries=3, delay=0.2)
                return 0

            if msg == _WM_QUERYENDSESSION:
                return 1

            if msg == _WM_ENDSESSION:
                if wparam:
                    self.request_shutdown("windows_endsession")
                    self._remove_tray_icon()
                    user32.DestroyWindow(hwnd)
                return 0

            if msg in (_WM_CLOSE, _WM_APP_SHUTDOWN):
                self.shutdown_event.set()
                self._remove_tray_icon()
                user32.DestroyWindow(hwnd)
                return 0

            if msg == _WM_DESTROY:
                with self._state_lock:
                    self._hwnd = None
                user32.PostQuitMessage(0)
                return 0
        except Exception as exc:
            logger.exception("Исключение в обработчике окна трея: %s", exc)
            return 0

        return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _release_win32_resources(self) -> None:
        win32 = self._win32
        if win32 is None:
            return
        user32 = win32.get("user32")
        if user32 is None:
            return
        with self._state_lock:
            hwnd = self._hwnd
            self._hwnd = None
            hicon = self._hicon
            self._hicon = None
            hinstance = self._hinstance
            self._hinstance = None
        if hwnd and threading.get_ident() == self._tray_thread_id:
            try:
                user32.DestroyWindow(hwnd)
            except Exception:
                pass
        if hicon:
            try:
                user32.DestroyIcon(hicon)
            except Exception:
                pass
        if hinstance:
            try:
                user32.UnregisterClassW(self._class_name, hinstance)
            except Exception:
                pass
        self._wndproc = None

    def _run_win32_loop(self, *, ready_event: threading.Event | None = None) -> bool:
        self._tray_thread_id = threading.get_ident()
        win32 = _build_win32_bindings()
        self._win32 = win32
        ctypes = win32["ctypes"]
        user32 = win32["user32"]
        kernel32 = win32["kernel32"]

        hinstance = kernel32.GetModuleHandleW(None)
        self._hinstance = hinstance
        self._hicon = self._load_tray_icon()
        # Храним ссылку на callback на экземпляре, чтобы GC не уничтожил thunk
        self._wndproc = win32["WNDPROC"](self._wnd_proc)

        wc = win32["WNDCLASSEXW"]()
        wc.cbSize = ctypes.sizeof(win32["WNDCLASSEXW"])
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinstance
        wc.hIcon = self._hicon
        wc.hIconSm = self._hicon
        wc.lpszClassName = self._class_name

        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            logger.warning("RegisterClassExW завершился с ошибкой: %s", ctypes.get_last_error())
            if ready_event is not None:
                ready_event.set()
            return False

        hwnd = user32.CreateWindowExW(
            _WS_EX_TOOLWINDOW,
            self._class_name,
            self._ipc_window_name,
            _WS_POPUP,
            0,
            0,
            0,
            0,
            None,
            None,
            hinstance,
            None,
        )
        if not hwnd:
            logger.warning("CreateWindowExW завершился с ошибкой: %s", ctypes.get_last_error())
            user32.UnregisterClassW(self._class_name, hinstance)
            if ready_event is not None:
                ready_event.set()
            return False

        with self._state_lock:
            self._hwnd = int(hwnd)
            already_stopping = self.shutdown_event.is_set()

        self._wm_taskbar_created = int(user32.RegisterWindowMessageW("TaskbarCreated") or 0)
        if hasattr(user32, "ChangeWindowMessageFilterEx"):
            if self._wm_taskbar_created:
                user32.ChangeWindowMessageFilterEx(hwnd, self._wm_taskbar_created, _MSGFLT_ALLOW, None)
            user32.ChangeWindowMessageFilterEx(hwnd, _WM_APP_SHOW_WINDOW, _MSGFLT_ALLOW, None)

        if not self._add_tray_icon(retries=5, delay=0.4):
            logger.warning("Не удалось добавить иконку в системный трей, переход в фоновое ожидание.")
            user32.DestroyWindow(hwnd)
            user32.UnregisterClassW(self._class_name, hinstance)
            with self._state_lock:
                self._hwnd = None
            if ready_event is not None:
                ready_event.set()
            return False

        if ready_event is not None:
            ready_event.set()

        if already_stopping:
            user32.PostMessageW(hwnd, _WM_APP_SHUTDOWN, 0, 0)

        msg = win32["MSG"]()
        try:
            while True:
                ret = int(user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._remove_tray_icon()
            self._release_win32_resources()

        return True

    def _run_headless_loop(self) -> None:
        prev_handlers: dict[int, Any] = {}
        is_main = threading.current_thread() is threading.main_thread()
        if is_main:
            for sig_name in ("SIGINT", "SIGTERM"):
                sig = getattr(signal, sig_name, None)
                if sig is None:
                    continue
                try:
                    prev_handlers[int(sig)] = signal.getsignal(sig)
                    signal.signal(sig, lambda _s, _f: self.request_shutdown("signal"))
                except (OSError, ValueError):
                    pass
        try:
            while not self.shutdown_event.is_set():
                self.shutdown_event.wait(timeout=0.25)
        finally:
            if is_main:
                for sig_num, prev in prev_handlers.items():
                    try:
                        signal.signal(sig_num, prev)
                    except (OSError, ValueError):
                        pass

    def _start_http_server(self) -> None:
        def _serve() -> None:
            try:
                self.server.serve_forever()
            except Exception as exc:
                logger.exception("Ошибка цикла HTTP-сервера: %s", exc)
            finally:
                # Реакция на POST /api/shutdown из веб-UI без правок gui_setup.py
                self.request_shutdown("server_stopped")

        self._server_thread = threading.Thread(target=_serve, name="otklik-http-server", daemon=True)
        self._server_thread.start()

    def cleanup(self) -> None:
        """Идемпотентно останавливает нативное окно, сервер, runtime JSON, иконку, поллер и мьютекс."""
        with self._cleanup_lock:
            if self._cleaned:
                return
            self._cleaned = True

        self.request_shutdown("cleanup")
        self._remove_tray_icon()

        # Сразу удаляем runtime JSON и закрываем HTTP-сервер, чтобы новый запуск не поймал умирающий порт
        remove_runtime_info(self.base_dir, expected_pid=os.getpid())

        if self._server_thread is not None:
            if self._server_thread.is_alive():
                try:
                    self.server.shutdown()
                except Exception:
                    pass
            self._server_thread.join(timeout=3.0)

        try:
            self.server.server_close()
        except Exception:
            pass

        if self._tray_thread is not None and self._tray_thread.is_alive():
            if threading.current_thread() is not self._tray_thread:
                self._tray_thread.join(timeout=3.0)

        if self.poller is not None:
            try:
                self.poller.stop(timeout=1.5)
            except Exception as exc:
                logger.debug("Ошибка остановки поллера Telegram: %s", exc)

        self._release_win32_resources()

        remove_runtime_info(self.base_dir, expected_pid=os.getpid())
        if self.guard is not None:
            self.guard.release()

    def _should_use_native_webview(self) -> bool:
        if not self.use_native_window or self.prefer_tab or self._custom_open_window_fn is not None:
            return False
        if self.headless_no_tray and self.minimized:
            return False
        if threading.current_thread() is not threading.main_thread():
            return False
        return select_window_backend(prefer_tab=False, prefer_native=True) == "pywebview"

    def _start_tray_background_thread(self) -> bool:
        """Запускает Win32-трей в отдельном потоке, когда главный поток занят pywebview."""
        if self.headless_no_tray or sys.platform != "win32":
            return False

        ready = threading.Event()
        holder = {"ok": False}

        def _tray_worker() -> None:
            holder["ok"] = self._run_win32_loop(ready_event=ready)

        thread = threading.Thread(target=_tray_worker, name="otklik-win32-tray", daemon=True)
        self._tray_thread = thread
        thread.start()
        ready.wait(timeout=3.0)
        with self._state_lock:
            return bool(self._icon_added or holder["ok"])

    def run(self, *, on_ready: Callable[[DesktopTrayApp, RuntimeInfo], None] | None = None) -> int:
        """Запускает HTTP-сервер, ждет HTTP 200, затем открывает нативное окно и цикл трея."""
        try:
            self._start_http_server()

            # Ни одно окно не открывается до реального HTTP 200 от /api/v4/clipper/ping
            ping_url = f"{self.url}/api/v4/clipper/ping"
            if not wait_for_server_ready(ping_url, timeout=12.0, poll_interval=0.15):
                logger.error("Локальный HTTP-сервер не ответил HTTP 200 на %s за 12с", ping_url)
                return 1

            info = write_runtime_info(self.base_dir, self.port, pid=os.getpid())
            logger.info("Локальный сервер Отклика готов на %s (PID %s)", self.url, info.pid)

            if on_ready is not None:
                on_ready(self, info)

            if self._should_use_native_webview():
                tray_active = self._start_tray_background_thread()
                controller = NativeWebViewController(
                    self.url,
                    minimize_to_tray=tray_active,
                    start_hidden=self.minimized,
                    storage_path=self.base_dir / ".state" / "webview2",
                    icon_path=self.icon_path,
                    on_window_closed=lambda: self.request_shutdown("window_closed"),
                )
                with self._state_lock:
                    self._native_controller = controller

                try:
                    controller.run()
                    self.request_shutdown("native_window_exited")
                    if self._tray_thread is not None and self._tray_thread.is_alive():
                        self._tray_thread.join(timeout=3.0)
                    return 0
                except Exception as exc:
                    logger.exception(
                        "Ошибка инициализации нативного окна WebView2 (%s), переход на fallback Edge/браузер",
                        exc,
                    )
                    with self._state_lock:
                        self._native_controller = None
                    if not self.minimized and not self.shutdown_event.is_set():
                        self._dispatch_async("fallback-open", self.open_or_focus_window)
                    if tray_active and self._tray_thread is not None:
                        while self._tray_thread.is_alive() and not self.shutdown_event.is_set():
                            self.shutdown_event.wait(timeout=0.25)
                        self._tray_thread.join(timeout=3.0)
                    elif not self.shutdown_event.is_set():
                        self._run_headless_loop()
                    return 0

            if not self.minimized:
                self._dispatch_async("initial-open", self.open_or_focus_window)

            if not self.headless_no_tray and sys.platform == "win32":
                tray_ok = self._run_win32_loop()
                if not tray_ok and not self.shutdown_event.is_set():
                    self._run_headless_loop()
            else:
                self._run_headless_loop()
        finally:
            self.cleanup()
        return 0


def _ensure_icon_path(resolved: Path) -> Path | None:
    try:
        return ensure_app_ico_file(resolved / ".state")
    except Exception as exc:
        logger.warning("Не удалось сгенерировать расширенную иконку приложения: %s", exc)
        try:
            return generate_otklik_icon(base_dir=resolved)
        except Exception as exc2:
            logger.warning("Не удалось сгенерировать иконку трея: %s", exc2)
            return None


def _try_notify_ipc_with_retries(resolved: Path, *, attempts: int = 3, delay: float = 0.15) -> bool:
    for idx in range(max(1, int(attempts))):
        if notify_existing_instance_show(resolved):
            return True
        if idx + 1 < attempts:
            time.sleep(delay)
    return False


def _replace_and_reacquire(
    guard: SingleInstanceGuard,
    resolved: Path,
    old_info: RuntimeInfo | None,
    *,
    reason: str,
) -> bool:
    """Останавливает старый/зомби экземпляр и ждет освобождения мьютекса и порта до 8с."""
    old_port: int | None = None
    if old_info is not None:
        old_port = old_info.port
        logger.info(
            "Останавливаю предыдущий экземпляр (%s) на %s (PID %s)...",
            reason,
            old_info.url,
            old_info.pid,
        )
        stop_existing_instance(old_info, resolved, soft_timeout=2.0, wait_timeout=8.0, poll_interval=0.2)
    else:
        logger.info("Ожидаю освобождения Win32 Mutex (%s)...", reason)

    reacquired = guard.wait_and_acquire(timeout=8.0, poll_interval=0.2, old_port=old_port)
    if not reacquired:
        logger.warning(
            "Не удалось захватить мьютекс за 8с после остановки экземпляра (%s) для %s",
            reason,
            resolved,
        )
    return reacquired


def _wake_running_instance(
    existing: RuntimeInfo,
    resolved: Path,
    *,
    minimized: bool,
    prefer_tab: bool,
    use_native_window: bool,
    open_window_fn: Callable[..., Any] | None,
) -> int:
    """Фокусирует существующее нативное окно актуального экземпляра без ложного Edge."""
    logger.info("Отклик уже запущен на %s (PID %s)", existing.url, existing.pid)
    if minimized:
        return 0
    if prefer_tab or open_window_fn is not None:
        open_fn = open_window_fn if open_window_fn is not None else open_app_window
        open_fn(existing.url, prefer_tab=prefer_tab)
        return 0
    if _try_notify_ipc_with_retries(resolved, attempts=3, delay=0.15):
        return 0
    if use_native_window and focus_native_window_by_title():
        return 0
    if use_native_window and select_window_backend(prefer_tab=False, prefer_native=True) == "pywebview":
        icon_path = _ensure_icon_path(resolved)
        open_desktop_window(
            existing.url,
            prefer_tab=False,
            prefer_native=True,
            minimize_to_tray=False,
            start_hidden=False,
            storage_path=resolved / ".state" / "webview2",
            icon_path=icon_path,
        )
        return 0
    open_app_window(existing.url, prefer_tab=False, clean_flags=True)
    return 0


def run_desktop_app(
    base_dir: Path,
    *,
    minimized: bool = False,
    prefer_tab: bool = False,
    headless_no_tray: bool = False,
    use_native_window: bool = True,
    enable_telegram_poller: bool = True,
    on_ready: Callable[[DesktopTrayApp, RuntimeInfo], None] | None = None,
    open_window_fn: Callable[..., Any] | None = None,
) -> int:
    """Точка входа настольного приложения Отклик v4.3."""
    set_windows_app_user_model_id()
    resolved = Path(base_dir).resolve()

    guard = SingleInstanceGuard(resolved)
    if not guard.acquire():
        existing = guard.find_existing_instance(retries=5, retry_delay=0.2)
        if existing is not None:
            ping_ok, _ = probe_clipper_ping(existing.url, timeout=1.5)
            if not ping_ok:
                # Зомби-процесс: порт мертв -> гасим, ждем мьютекс и поднимаем свежий сервер
                if not _replace_and_reacquire(guard, resolved, existing, reason="zombie_port_dead"):
                    return 1
            elif is_running_instance_outdated(existing, resolved):
                # Устаревшая версия / web_dist_hash -> гасим, ждем порт+мьютекс и стартуем свежий сервер
                if not _replace_and_reacquire(guard, resolved, existing, reason="outdated_version"):
                    return 1
            else:
                # Актуальный экземпляр жив (clipper/ping == 200) -> пробуждаем окно, не трогая сервер
                return _wake_running_instance(
                    existing,
                    resolved,
                    minimized=minimized,
                    prefer_tab=prefer_tab,
                    use_native_window=use_native_window,
                    open_window_fn=open_window_fn,
                )
        else:
            # Мьютекс занят, но сервер не отвечает (процесс завершается или завис как зомби)
            raw_info = read_runtime_info(resolved)
            zombie_info = raw_info if (raw_info is not None and is_pid_alive(raw_info.pid)) else None
            if not _replace_and_reacquire(
                guard,
                resolved,
                zombie_info,
                reason="exiting_or_zombie_mutex",
            ):
                # Последний шанс: возможно, параллельно запущенный экземпляр успел подняться
                late = guard.find_existing_instance(retries=2, retry_delay=0.2)
                if late is not None:
                    late_ok, _ = probe_clipper_ping(late.url, timeout=1.5)
                    if late_ok and not is_running_instance_outdated(late, resolved):
                        return _wake_running_instance(
                            late,
                            resolved,
                            minimized=minimized,
                            prefer_tab=prefer_tab,
                            use_native_window=use_native_window,
                            open_window_fn=open_window_fn,
                        )
                cleanup_stale_runtime(resolved)
                logger.warning("Не удалось захватить мьютекс единственного экземпляра для %s", resolved)
                return 1

    cleanup_stale_runtime(resolved)

    icon_path = _ensure_icon_path(resolved)

    from job_radar.gui_setup import create_setup_server_preferred_port

    try:
        srv = create_setup_server_preferred_port(resolved)
    except Exception:
        guard.release()
        raise

    port = int(srv.server_address[1])
    url = f"http://127.0.0.1:{port}"
    poller = _start_telegram_poller(resolved) if enable_telegram_poller else None

    app = DesktopTrayApp(
        resolved,
        server=srv,
        url=url,
        icon_path=icon_path,
        poller=poller,
        guard=guard,
        minimized=minimized,
        prefer_tab=prefer_tab,
        headless_no_tray=headless_no_tray,
        use_native_window=use_native_window,
        open_window_fn=open_window_fn,
    )

    return app.run(on_ready=on_ready)
