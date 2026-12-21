"""Менеджер фонового Telegram-демона (pythonw.exe) и автозапуска Windows (HKCU\\...\\Run)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from job_radar.tg_poller_lock import (
    MUTEX_NAME,
    is_pid_alive,
    is_poller_lock_held,
    poller_log_path,
    poller_stop_path,
    read_pid_file,
    remove_pid_file,
)

logger = logging.getLogger(__name__)

AUTOSTART_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "UniversalJobRadarTgPoller"

_CREATE_NO_WINDOW = 0x08000000
_DETACHED_PROCESS = 0x00000008
_PROCESS_TERMINATE = 0x0001


def find_pythonw_executable(base_dir: Path) -> Path:
    """Находит pythonw.exe (приоритет: активное .venv проекта -> рядом с sys.executable -> sys.executable)."""
    root = Path(base_dir).resolve()
    candidates = [
        root / ".venv" / "Scripts" / "pythonw.exe",
        Path(sys.executable).resolve().parent / "pythonw.exe",
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return Path(sys.executable).resolve()


def _ensure_venv_pth(base_dir: Path) -> None:
    """Гарантирует доступность пакета job_radar при запуске pythonw -m из любой рабочей папки (HKCU Run)."""
    root = Path(base_dir).resolve()
    site_pkgs = root / ".venv" / "Lib" / "site-packages"
    if site_pkgs.is_dir():
        pth_file = site_pkgs / "otklik_root.pth"
        try:
            target = str(root)
            if not pth_file.exists() or pth_file.read_text(encoding="utf-8").strip() != target:
                pth_file.write_text(f"{target}\n", encoding="utf-8")
        except Exception:
            pass


def _is_telegram_configured(base_dir: Path) -> bool:
    env_path = Path(base_dir) / ".env"
    if not env_path.exists():
        return False
    try:
        vals = dotenv_values(env_path)
        token = str(vals.get("TELEGRAM_BOT_TOKEN") or "").strip()
        chat_id = str(vals.get("TELEGRAM_CHAT_ID") or "").strip()
        return bool(token and chat_id)
    except Exception:
        return False


def build_autostart_command(base_dir: Path) -> str:
    """Формирует команду автозапуска через pythonw.exe -m job_radar.tg_poller_daemon."""
    root = Path(base_dir).resolve()
    _ensure_venv_pth(root)
    pythonw = find_pythonw_executable(root)
    return f'"{pythonw}" -m job_radar.tg_poller_daemon --base-dir "{root}"'


def is_autostart_enabled(value_name: str = AUTOSTART_VALUE_NAME) -> bool:
    """Проверяет наличие записи автозапуска в HKCU\\...\\Run (без прав администратора)."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, value_name)
            return bool(str(val or "").strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart_enabled(
    enabled: bool,
    base_dir: Path,
    *,
    value_name: str = AUTOSTART_VALUE_NAME,
) -> tuple[bool, str]:
    """Включает или выключает автозапуск Telegram-демона при входе в Windows."""
    if sys.platform != "win32":
        return False, "Автозапуск поддерживается только в Windows."
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                _ensure_venv_pth(base_dir)
                cmd = build_autostart_command(base_dir)
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, cmd)
                return True, "Автозапуск при старте Windows включён."
            try:
                winreg.DeleteValue(key, value_name)
            except FileNotFoundError:
                pass
            return True, "Автозапуск при старте Windows выключен."
    except Exception as exc:
        return False, f"Не удалось изменить автозапуск: {exc}"


def _terminate_pid(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(_PROCESS_TERMINATE, False, int(pid))
        if not handle:
            return False
        try:
            return bool(kernel32.TerminateProcess(handle, 0))
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 15)
        return True
    except OSError:
        return False


def get_poller_status(
    base_dir: Path,
    *,
    mutex_name: str = MUTEX_NAME,
) -> dict[str, Any]:
    """Возвращает текущее состояние фонового Telegram-демона и автозапуска."""
    root = Path(base_dir).resolve()
    running, pid = is_poller_lock_held(root, mutex_name=mutex_name)
    return {
        "running": bool(running),
        "pid": pid,
        "autostart": is_autostart_enabled(),
        "configured": _is_telegram_configured(root),
        "pythonw_path": str(find_pythonw_executable(root)),
        "log_path": str(poller_log_path(root)),
    }


def start_poller_daemon(
    base_dir: Path,
    *,
    mutex_name: str = MUTEX_NAME,
    wait_sec: float = 1.8,
) -> tuple[bool, str, dict[str, Any]]:
    """Запускает тихий фоновый процесс pythonw.exe без консольного окна."""
    root = Path(base_dir).resolve()
    if not _is_telegram_configured(root):
        return (
            False,
            "Сначала укажи и сохрани TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID во вкладке «1. Ключи».",
            get_poller_status(root, mutex_name=mutex_name),
        )

    running, pid = is_poller_lock_held(root, mutex_name=mutex_name)
    if running:
        return (
            True,
            f"Фоновый обработчик кнопок уже запущен (PID {pid or '—'}).",
            get_poller_status(root, mutex_name=mutex_name),
        )

    stop_flag = poller_stop_path(root)
    try:
        if stop_flag.exists():
            stop_flag.unlink(missing_ok=True)
    except Exception:
        pass

    _ensure_venv_pth(root)
    pythonw = find_pythonw_executable(root)
    cmd = [str(pythonw), "-m", "job_radar.tg_poller_daemon", "--base-dir", str(root)]
    kwargs: dict[str, Any] = {
        "cwd": str(root),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = _CREATE_NO_WINDOW | _DETACHED_PROCESS
    else:
        kwargs["start_new_session"] = True

    try:
        subprocess.Popen(cmd, **kwargs)
    except Exception as exc:
        return (
            False,
            f"Не удалось запустить фоновый процесс: {exc}",
            get_poller_status(root, mutex_name=mutex_name),
        )

    deadline = time.monotonic() + max(0.2, wait_sec)
    while time.monotonic() < deadline:
        ok, new_pid = is_poller_lock_held(root, mutex_name=mutex_name)
        if ok:
            return (
                True,
                f"Фон Telegram-кнопок запущен (PID {new_pid or '—'}).",
                get_poller_status(root, mutex_name=mutex_name),
            )
        time.sleep(0.1)

    status = get_poller_status(root, mutex_name=mutex_name)
    if status["running"]:
        return True, "Фон Telegram-кнопок запущен.", status
    return False, "Процесс не подтвердил запуск — проверь logs/tg_poller.log.", status


def stop_poller_daemon(
    base_dir: Path,
    *,
    mutex_name: str = MUTEX_NAME,
    wait_sec: float = 3.0,
) -> tuple[bool, str, dict[str, Any]]:
    """Останавливает фоновый Telegram-демон мягко через флаг, при зависании — по PID."""
    root = Path(base_dir).resolve()
    running, pid = is_poller_lock_held(root, mutex_name=mutex_name)
    if not running:
        remove_pid_file(root)
        return True, "Фон Telegram-кнопок уже остановлен.", get_poller_status(root, mutex_name=mutex_name)

    stop_flag = poller_stop_path(root)
    try:
        stop_flag.parent.mkdir(parents=True, exist_ok=True)
        stop_flag.write_text("stop", encoding="utf-8")
    except Exception:
        pass

    deadline = time.monotonic() + max(0.3, wait_sec)
    while time.monotonic() < deadline:
        still_running, _ = is_poller_lock_held(root, mutex_name=mutex_name)
        if not still_running:
            try:
                stop_flag.unlink(missing_ok=True)
            except Exception:
                pass
            return True, "Фон Telegram-кнопок остановлен.", get_poller_status(root, mutex_name=mutex_name)
        time.sleep(0.15)

    # Жёсткий фолбэк по PID (на случай, если процесс завис в длинном getUpdates timeout=25)
    target_pid = pid or read_pid_file(root)
    if target_pid and is_pid_alive(target_pid):
        _terminate_pid(target_pid)
        for _ in range(15):
            if not is_pid_alive(target_pid):
                break
            time.sleep(0.1)

    remove_pid_file(root)
    try:
        stop_flag.unlink(missing_ok=True)
    except Exception:
        pass
    status = get_poller_status(root, mutex_name=mutex_name)
    if not status["running"]:
        return True, "Фон Telegram-кнопок остановлен.", status
    return False, "Не удалось остановить фоновый процесс Telegram.", status
