"""Настольный слой Отклик v4.0 (100% Python stdlib + ctypes Win32 API)."""

from __future__ import annotations

from desktop.autostart import (
    build_autostart_command,
    is_autostart_enabled,
    set_autostart_enabled,
)
from desktop.browser_window import open_app_window
from desktop.icon_gen import DEFAULT_ICON_SIZES, generate_otklik_icon
from desktop.single_instance import (
    RuntimeInfo,
    SingleInstanceGuard,
    cleanup_stale_runtime,
    probe_server_alive,
    read_runtime_info,
    remove_runtime_info,
    write_runtime_info,
)
from desktop.tray_app import (
    MENU_AUTOSTART,
    MENU_EXIT,
    MENU_OPEN,
    MENU_OPEN_DATA,
    MENU_RUN_NOW,
    MENU_STATUS,
    DesktopTrayApp,
    build_tray_menu_items,
    run_desktop_app,
)

__all__ = [
    "DEFAULT_ICON_SIZES",
    "MENU_AUTOSTART",
    "MENU_EXIT",
    "MENU_OPEN",
    "MENU_OPEN_DATA",
    "MENU_RUN_NOW",
    "MENU_STATUS",
    "DesktopTrayApp",
    "RuntimeInfo",
    "SingleInstanceGuard",
    "build_autostart_command",
    "build_tray_menu_items",
    "cleanup_stale_runtime",
    "generate_otklik_icon",
    "is_autostart_enabled",
    "open_app_window",
    "probe_server_alive",
    "read_runtime_info",
    "remove_runtime_info",
    "run_desktop_app",
    "set_autostart_enabled",
    "write_runtime_info",
]
