"""Защита от дублирующего запуска (Windows Named Mutex + runtime JSON)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RUNTIME_FILE_REL = Path(".state") / "otklik_runtime.json"
LOCK_FILE_REL = Path(".state") / "otklik.lock"

_ERROR_ACCESS_DENIED = 5
_ERROR_ALREADY_EXISTS = 183
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_SMTO_ABORTIFHUNG = 0x0002
IPC_SHOW_WINDOW_MSG = 0x8002


@dataclass(frozen=True)
class RuntimeInfo:
    """Метаданные активного локального сервера Отклика."""

    pid: int
    port: int
    url: str
    started_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def get_runtime_file(base_dir: Path) -> Path:
    return Path(base_dir).resolve() / RUNTIME_FILE_REL


def get_mutex_name(base_dir: Path) -> str:
    """Строит стабильное имя именованного мьютекса для конкретной копии папки."""
    norm = os.path.normcase(str(Path(base_dir).resolve()))
    digest = hashlib.sha256(norm.encode("utf-8", errors="ignore")).hexdigest()[:12]
    return f"Local\\OtklikApp_{digest}"


def get_ipc_window_name(base_dir: Path) -> str:
    """Строит стабильное имя скрытого Win32-окна для пробуждения уже запущенного экземпляра."""
    norm = os.path.normcase(str(Path(base_dir).resolve()))
    digest = hashlib.sha256(norm.encode("utf-8", errors="ignore")).hexdigest()[:12]
    return f"OtklikIPC_{digest}"


def notify_existing_instance_show(
    base_dir: Path,
    *,
    message_id: int = IPC_SHOW_WINDOW_MSG,
    timeout_ms: int = 1500,
    platform_name: str | None = None,
) -> bool:
    """Отправляет Win32-сигнал уже работающему экземпляру, чтобы мгновенно поднять его окно."""
    eff_platform = platform_name if platform_name is not None else sys.platform
    if eff_platform != "win32":
        return False

    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND

        dword_ptr_t = ctypes.c_size_t
        user32.SendMessageTimeoutW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(dword_ptr_t),
        ]
        user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

        hwnd = user32.FindWindowW(None, get_ipc_window_name(base_dir))
        if not hwnd:
            return False

        result = dword_ptr_t(0)
        ok = user32.SendMessageTimeoutW(
            hwnd,
            int(message_id),
            0,
            0,
            _SMTO_ABORTIFHUNG,
            max(100, int(timeout_ms)),
            ctypes.byref(result),
        )
        return bool(ok and result.value == 1)
    except Exception:
        return False


def _open_no_proxy(url: str, timeout: float) -> tuple[int, bytes]:
    """Выполняет GET-запрос напрямую на localhost в обход системных прокси."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, method="GET")
    with opener.open(req, timeout=timeout) as resp:
        return int(resp.status), resp.read()


def _is_valid_port(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return 1 <= value <= 65535


def _is_valid_pid(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return value > 0


def read_runtime_info(base_dir: Path) -> RuntimeInfo | None:
    """Читает и валидирует `.state/otklik_runtime.json`, возвращая None при любой ошибке."""
    path = get_runtime_file(base_dir)
    if not path.exists():
        return None
    try:
        raw = path.read_text(encoding="utf-8-sig")
        if not raw.strip():
            return None
        data = json.loads(raw)
    except (OSError, ValueError):
        return None

    if not isinstance(data, dict):
        return None

    pid = data.get("pid")
    port = data.get("port")
    url = data.get("url")
    started_at = data.get("started_at")
    if not _is_valid_pid(pid) or not _is_valid_port(port):
        return None
    if not isinstance(url, str) or not url.startswith("http://127.0.0.1:"):
        return None
    if not isinstance(started_at, str):
        started_at = ""

    return RuntimeInfo(pid=int(pid), port=int(port), url=url.rstrip("/"), started_at=started_at)


def write_runtime_info(base_dir: Path, port: int, *, pid: int | None = None) -> RuntimeInfo:
    """Атомарно записывает `.state/otklik_runtime.json`."""
    if not _is_valid_port(port):
        raise ValueError(f"Некорректный порт: {port}")
    eff_pid = int(pid if pid is not None else os.getpid())
    if not _is_valid_pid(eff_pid):
        raise ValueError(f"Некорректный PID: {eff_pid}")

    info = RuntimeInfo(
        pid=eff_pid,
        port=int(port),
        url=f"http://127.0.0.1:{int(port)}",
        started_at=datetime.now(timezone.utc).isoformat(),
    )
    path = get_runtime_file(base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    payload = json.dumps(info.to_dict(), ensure_ascii=False, indent=2)
    try:
        tmp_path.write_text(payload, encoding="utf-8")
        last_err: OSError | None = None
        for attempt in range(4):
            try:
                os.replace(tmp_path, path)
                last_err = None
                break
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.05 * (attempt + 1))
        if last_err is not None:
            raise last_err
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return info


def remove_runtime_info(base_dir: Path, *, expected_pid: int | None = None) -> bool:
    """Удаляет runtime JSON. При ``expected_pid`` не трогает файл чужого процесса."""
    path = get_runtime_file(base_dir)
    if not path.exists():
        return False
    if expected_pid is not None:
        current = read_runtime_info(base_dir)
        if current is not None and current.pid != expected_pid:
            return False
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def _setup_kernel32() -> Any:
    """Инициализирует WinDLL kernel32 с 64-битными сигнатурами."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE

    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    return kernel32


def is_pid_alive(pid: int) -> bool:
    """Проверяет, существует ли живой процесс с указанным PID."""
    if not _is_valid_pid(pid):
        return False

    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = _setup_kernel32()
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            err = ctypes.get_last_error()
            # Процесс существует, но прав недостаточно
            return err == _ERROR_ACCESS_DENIED
        try:
            exit_code = wintypes.DWORD(0)
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            return bool(ok and exit_code.value == _STILL_ACTIVE)
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _paths_match(expected_base_dir: Path, reported_root: str) -> bool:
    """Сверяет каталог проекта, чтобы отличить наш сервер от чужого клона."""
    try:
        exp = os.path.normcase(str(expected_base_dir.resolve()))
        rep = os.path.normcase(str(Path(reported_root).resolve()))
        return exp == rep
    except (OSError, ValueError):
        return False


def probe_server_alive(
    port: int,
    *,
    expected_base_dir: Path | None = None,
    timeout: float = 1.5,
) -> bool:
    """Проверяет, что локальный сервер Отклика отвечает HTTP 200 на ``/api/state``."""
    if not _is_valid_port(port):
        return False

    url = f"http://127.0.0.1:{int(port)}/api/state"
    try:
        status, body = _open_no_proxy(url, timeout=timeout)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False

    if status != 200:
        return False

    try:
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return False

    if not isinstance(payload, dict):
        return False

    # Обязательная сигнатура ответа Отклика (/api/state)
    if not isinstance(payload.get("state"), dict) or not isinstance(payload.get("profiles"), list):
        return False

    if expected_base_dir is not None:
        reported_base_dir = payload.get("base_dir")
        if isinstance(reported_base_dir, str) and reported_base_dir.strip():
            if not _paths_match(expected_base_dir, reported_base_dir):
                return False

        reported_root = payload.get("project_root")
        if isinstance(reported_root, str) and reported_root.strip():
            repo_root = Path(__file__).resolve().parent.parent
            if not (
                _paths_match(expected_base_dir, reported_root)
                or _paths_match(repo_root, reported_root)
            ):
                return False

    return True


def cleanup_stale_runtime(
    base_dir: Path,
    *,
    pid_alive_fn: Any = None,
    probe_fn: Any = None,
    probe_timeout: float = 1.5,
) -> RuntimeInfo | None:
    """Возвращает живой RuntimeInfo или удаляет устаревший/битый файл."""
    path = get_runtime_file(base_dir)
    if not path.exists():
        return None

    info = read_runtime_info(base_dir)
    if info is None:
        remove_runtime_info(base_dir)
        return None

    check_pid = pid_alive_fn if pid_alive_fn is not None else is_pid_alive
    if not check_pid(info.pid):
        remove_runtime_info(base_dir)
        return None

    if probe_fn is not None:
        alive = bool(probe_fn(info.port))
    else:
        alive = probe_server_alive(
            info.port,
            expected_base_dir=Path(base_dir),
            timeout=probe_timeout,
        )

    if not alive:
        remove_runtime_info(base_dir)
        return None

    return info


class SingleInstanceGuard:
    """Менеджер единственного экземпляра приложения для конкретной ``base_dir``."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir).resolve()
        self.mutex_name = get_mutex_name(self.base_dir)
        self._mutex_handle: int | None = None
        self._lock_fd: int | None = None
        self._acquired = False
        self._kernel32: Any = None

    @property
    def acquired(self) -> bool:
        return self._acquired

    def acquire(self) -> bool:
        """Пытается захватить блокировку единственного экземпляра."""
        if self._acquired:
            return True

        if sys.platform == "win32":
            import ctypes

            kernel32 = _setup_kernel32()
            ctypes.set_last_error(0)
            handle = kernel32.CreateMutexW(None, False, self.mutex_name)
            err = ctypes.get_last_error()
            if not handle:
                return False
            if err in (_ERROR_ALREADY_EXISTS, _ERROR_ACCESS_DENIED):
                kernel32.CloseHandle(handle)
                return False
            self._kernel32 = kernel32
            self._mutex_handle = int(handle)
            self._acquired = True
            return True

        import fcntl

        lock_path = self.base_dir / LOCK_FILE_REL
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._lock_fd = fd
        self._acquired = True
        return True

    def find_existing_instance(
        self,
        *,
        retries: int = 5,
        retry_delay: float = 0.2,
        pid_alive_fn: Any = None,
        probe_fn: Any = None,
        probe_timeout: float = 1.5,
    ) -> RuntimeInfo | None:
        """Ищет живой экземпляр с повторами на случай гонки одновременного старта."""
        check_pid = pid_alive_fn if pid_alive_fn is not None else is_pid_alive
        attempts = max(1, int(retries))
        for idx in range(attempts):
            info = read_runtime_info(self.base_dir)
            if info is not None and check_pid(info.pid):
                if probe_fn is not None:
                    alive = bool(probe_fn(info.port))
                else:
                    alive = probe_server_alive(
                        info.port,
                        expected_base_dir=self.base_dir,
                        timeout=probe_timeout,
                    )
                if alive:
                    return info
            if idx + 1 < attempts:
                time.sleep(max(0.0, float(retry_delay)))
        return None

    def release(self) -> None:
        """Освобождает системную блокировку (идемпотентно)."""
        if self._mutex_handle is not None:
            handle = self._mutex_handle
            self._mutex_handle = None
            try:
                if self._kernel32 is not None:
                    self._kernel32.CloseHandle(handle)
            except OSError:
                pass
        if self._lock_fd is not None:
            fd = self._lock_fd
            self._lock_fd = None
            try:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
        self._acquired = False

    def __enter__(self) -> SingleInstanceGuard:
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()
