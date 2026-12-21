"""Кросс-процессная блокировка (Single-Instance Lock) и проверка PID для фонового Telegram-поллера."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

MUTEX_NAME = r"Local\UniversalJobRadarTgPoller"
_ERROR_ALREADY_EXISTS = 183
_SYNCHRONIZE = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def poller_pid_path(base_dir: Path) -> Path:
    return Path(base_dir) / "logs" / "tg_poller.pid"


def poller_stop_path(base_dir: Path) -> Path:
    return Path(base_dir) / "logs" / "tg_poller.stop"


def poller_log_path(base_dir: Path) -> Path:
    return Path(base_dir) / "logs" / "tg_poller.log"


def read_pid_file(base_dir: Path) -> int | None:
    p = poller_pid_path(base_dir)
    if not p.exists():
        return None
    try:
        raw = p.read_text(encoding="utf-8").strip()
        pid = int(raw)
        return pid if pid > 0 else None
    except Exception:
        return None


def write_pid_file(base_dir: Path, pid: int | None = None) -> Path:
    p = poller_pid_path(base_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(str(os.getpid() if pid is None else int(pid)), encoding="utf-8")
    return p


def remove_pid_file(base_dir: Path, *, expected_pid: int | None = None) -> None:
    p = poller_pid_path(base_dir)
    if not p.exists():
        return
    try:
        if expected_pid is not None:
            cur = read_pid_file(base_dir)
            if cur is not None and cur != expected_pid:
                return
        p.unlink(missing_ok=True)
    except Exception:
        pass


def is_pid_alive(pid: int | None) -> bool:
    """Надёжно проверяет, жив ли процесс по PID (Windows OpenProcess / POSIX kill 0)."""
    if not pid or int(pid) <= 0:
        return False
    target = int(pid)

    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, target)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            if not ok:
                return False
            return int(exit_code.value) == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(target, 0)
        return True
    except OSError:
        return False


def _windows_mutex_exists(mutex_name: str) -> bool:
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenMutexW(_SYNCHRONIZE, False, mutex_name)
    if handle:
        kernel32.CloseHandle(handle)
        return True
    return False


def is_poller_lock_held(
    base_dir: Path,
    *,
    mutex_name: str = MUTEX_NAME,
    ignore_current_pid: bool = False,
) -> tuple[bool, int | None]:
    """Проверяет, удерживает ли внешний процесс блокировку Telegram-поллера.

    Возвращает (is_held, pid_or_none).
    """
    pid = read_pid_file(base_dir)
    pid_is_self = pid is not None and pid == os.getpid()

    if pid is not None:
        if pid_is_self and ignore_current_pid:
            return False, None
        if is_pid_alive(pid):
            return True, pid
        # Протухший PID-файл от аварийно завершённого процесса
        if sys.platform != "win32" or not _windows_mutex_exists(mutex_name):
            remove_pid_file(base_dir, expected_pid=pid)
            return False, None

    if sys.platform == "win32" and _windows_mutex_exists(mutex_name):
        return True, pid

    return False, None


class SingleInstanceLock:
    """Кросс-процессная блокировка на именованном Windows mutex + PID-файле (с POSIX-фолбэком)."""

    def __init__(
        self,
        base_dir: Path,
        *,
        mutex_name: str = MUTEX_NAME,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.mutex_name = mutex_name
        self._win_handle: Any = None
        self._posix_fd: Any = None
        self.acquired: bool = False

    def acquire(self) -> bool:
        if self.acquired:
            return True

        if sys.platform == "win32":
            import ctypes

            kernel32 = ctypes.windll.kernel32
            kernel32.SetLastError(0)
            handle = kernel32.CreateMutexW(None, False, self.mutex_name)
            last_err = int(kernel32.GetLastError())
            if not handle:
                return False
            if last_err == _ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                return False
            self._win_handle = handle
            write_pid_file(self.base_dir, os.getpid())
            self.acquired = True
            return True

        # Non-Windows / тестовый POSIX-фолбэк через fcntl.flock
        try:
            import fcntl

            pid_path = poller_pid_path(self.base_dir)
            pid_path.parent.mkdir(parents=True, exist_ok=True)
            fd = pid_path.open("a+", encoding="utf-8")
            try:
                fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                fd.close()
                return False
            fd.seek(0)
            fd.truncate()
            fd.write(str(os.getpid()))
            fd.flush()
            self._posix_fd = fd
            self.acquired = True
            return True
        except Exception:
            # Резервный вариант только через PID-файл
            pid = read_pid_file(self.base_dir)
            if pid and is_pid_alive(pid):
                return False
            write_pid_file(self.base_dir, os.getpid())
            self.acquired = True
            return True

    def release(self) -> None:
        if not self.acquired:
            return
        self.acquired = False
        remove_pid_file(self.base_dir, expected_pid=os.getpid())

        if self._win_handle is not None:
            try:
                import ctypes

                ctypes.windll.kernel32.CloseHandle(self._win_handle)
            except Exception:
                pass
            self._win_handle = None

        if self._posix_fd is not None:
            try:
                self._posix_fd.close()
            except Exception:
                pass
            self._posix_fd = None

    def __enter__(self) -> SingleInstanceLock:
        self.acquire()
        return self

    def __exit__(self, *_args: Any) -> None:
        self.release()
