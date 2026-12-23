"""Защита от дублирующего запуска (Windows Named Mutex + runtime JSON)."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import socket
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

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


def _post_json_no_proxy(url: str, payload: dict[str, Any], timeout: float = 2.5) -> bool:
    """Отправляет POST JSON напрямую на localhost в обход системных прокси."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.status) == 200
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


def _normalize_ping_url(url_or_port: str | int) -> str:
    """Строит URL эндпоинта ``/api/v4/clipper/ping`` из порта или базового URL."""
    if isinstance(url_or_port, int) and not isinstance(url_or_port, bool):
        if not _is_valid_port(url_or_port):
            return ""
        return f"http://127.0.0.1:{int(url_or_port)}/api/v4/clipper/ping"

    raw = str(url_or_port or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    if parsed.path and parsed.path not in ("/", ""):
        return raw
    return f"{raw.rstrip('/')}/api/v4/clipper/ping"


def probe_clipper_ping(
    url_or_port: str | int,
    *,
    timeout: float = 1.5,
) -> tuple[bool, dict[str, Any]]:
    """Проверяет ``GET /api/v4/clipper/ping == 200`` в обход системного прокси."""
    ping_url = _normalize_ping_url(url_or_port)
    if not ping_url:
        return False, {}
    try:
        status, body = _open_no_proxy(ping_url, timeout=timeout)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False, {}

    if status != 200:
        return False, {}

    try:
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return False, {}

    if not isinstance(payload, dict):
        return False, {}
    if payload.get("ok") is True or payload.get("app") == "Otklik":
        return True, payload
    return False, {}


def wait_for_server_ready(
    url: str,
    *,
    timeout: float = 12.0,
    poll_interval: float = 0.15,
    probe_timeout: float = 2.5,
) -> bool:
    """Ожидает реального ``HTTP 200`` от ``/api/v4/clipper/ping`` до открытия окна."""
    ping_url = _normalize_ping_url(url)
    if not ping_url:
        return False
    deadline = time.monotonic() + max(0.2, float(timeout))
    step = max(0.05, float(poll_interval))
    while True:
        remaining = deadline - time.monotonic()
        per_try = min(max(0.2, float(probe_timeout)), max(0.2, remaining))
        ok, _ = probe_clipper_ping(ping_url, timeout=per_try)
        if ok:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(step, max(0.01, deadline - time.monotonic())))


def is_port_listening(port: int, *, timeout: float = 0.2) -> bool:
    """Проверяет, принимает ли TCP-подключения порт на ``127.0.0.1``."""
    if not _is_valid_port(port):
        return False
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=max(0.05, float(timeout))):
            return True
    except OSError:
        return False


def wait_for_port_closed(
    port: int,
    *,
    timeout: float = 8.0,
    poll_interval: float = 0.2,
) -> bool:
    """Ожидает, пока старый порт реально перестанет отвечать."""
    if not _is_valid_port(port):
        return True
    deadline = time.monotonic() + max(0.2, float(timeout))
    step = max(0.05, float(poll_interval))
    while True:
        ping_ok, _ = probe_clipper_ping(int(port), timeout=0.35)
        if not ping_ok and not is_port_listening(int(port), timeout=0.2):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(step, max(0.01, deadline - time.monotonic())))


def compute_web_dist_index_hash(base_dir: Path | None = None) -> str:
    """Вычисляет актуальный с диска SHA-256[:16] файла job_radar/web_dist/index.html."""
    candidates: list[Path] = []
    if base_dir is not None:
        candidates.append(Path(base_dir).resolve() / "job_radar" / "web_dist" / "index.html")
    candidates.append(Path(__file__).resolve().parent.parent / "job_radar" / "web_dist" / "index.html")
    for path in candidates:
        try:
            if path.is_file():
                return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        except OSError:
            continue
    return ""


def fetch_running_instance_fingerprint(url: str, *, timeout: float = 1.5) -> dict[str, str]:
    """Считывает версию и хеш web_dist запущенного экземпляра через локальный API."""
    clean_url = str(url or "").rstrip("/")
    version = ""
    web_hash = ""
    if not clean_url:
        return {"version": "", "web_dist_hash": ""}

    for endpoint, ver_key in (
        ("/api/v4/clipper/ping", "version"),
        ("/api/state", "app_version"),
    ):
        try:
            status, body = _open_no_proxy(f"{clean_url}{endpoint}", timeout=timeout)
            if status != 200:
                continue
            payload = json.loads(body.decode("utf-8", errors="replace"))
            if not isinstance(payload, dict):
                continue
            cand_ver = str(payload.get(ver_key) or "").strip()
            cand_hash = str(payload.get("web_dist_hash") or "").strip()
            if cand_ver and not version:
                version = cand_ver
            if cand_hash and not web_hash:
                web_hash = cand_hash
            if version and web_hash:
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            continue

    return {"version": version, "web_dist_hash": web_hash}


def is_running_instance_outdated(
    info: RuntimeInfo,
    base_dir: Path,
    *,
    expected_version: str | None = None,
    expected_web_hash: str | None = None,
    fingerprint_fn: Callable[[str], dict[str, str]] | None = None,
) -> bool:
    """Возвращает True, если запущенный в памяти сервер устарел относительно файлов на диске."""
    if expected_version is not None:
        disk_version = str(expected_version).strip()
    else:
        try:
            from job_radar import __version__

            disk_version = str(__version__).strip()
        except Exception:
            disk_version = ""

    disk_hash = (
        str(expected_web_hash).strip()
        if expected_web_hash is not None
        else compute_web_dist_index_hash(base_dir)
    )
    reader = fingerprint_fn if fingerprint_fn is not None else fetch_running_instance_fingerprint
    try:
        fp = reader(info.url)
    except Exception:
        return True

    run_ver = str((fp or {}).get("version") or "").strip()
    run_hash = str((fp or {}).get("web_dist_hash") or "").strip()
    if not run_ver:
        return True
    if disk_version and run_ver != disk_version:
        return True
    if disk_hash and run_hash != disk_hash:
        return True
    return False


def _terminate_pid(pid: int) -> bool:
    """Аккуратно принудительно завершает зависший процесс по PID."""
    if not _is_valid_pid(pid) or int(pid) == os.getpid():
        return False
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
            kernel32.TerminateProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            handle = kernel32.OpenProcess(0x0001, False, int(pid))
            if not handle:
                return False
            try:
                return bool(kernel32.TerminateProcess(handle, 0))
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False

    try:
        os.kill(int(pid), signal.SIGTERM)
        return True
    except OSError:
        return False


def stop_existing_instance(
    info: RuntimeInfo,
    base_dir: Path,
    *,
    soft_timeout: float = 2.0,
    wait_timeout: float = 8.0,
    poll_interval: float = 0.2,
) -> bool:
    """Корректно завершает старый процесс трея через /api/shutdown и ждет освобождения порта."""
    total_wait = max(1.0, float(wait_timeout))
    soft_wait = min(max(0.5, float(soft_timeout)), total_wait * 0.7)
    step = max(0.05, float(poll_interval))
    soft_deadline = time.monotonic() + soft_wait
    hard_deadline = time.monotonic() + total_wait

    _post_json_no_proxy(f"{info.url.rstrip('/')}/api/shutdown", {}, timeout=2.0)
    while time.monotonic() < soft_deadline:
        if not is_pid_alive(info.pid):
            break
        time.sleep(step)

    if is_pid_alive(info.pid) and int(info.pid) != os.getpid():
        _terminate_pid(info.pid)
        while time.monotonic() < hard_deadline:
            if not is_pid_alive(info.pid):
                break
            time.sleep(step)

    # Ждем реального закрытия старого порта до истечения hard_deadline
    remaining = max(0.2, hard_deadline - time.monotonic())
    port_closed = wait_for_port_closed(info.port, timeout=remaining, poll_interval=step)

    remove_runtime_info(base_dir, expected_pid=info.pid)
    return (not is_pid_alive(info.pid)) and port_closed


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

    def wait_and_acquire(
        self,
        *,
        timeout: float = 8.0,
        poll_interval: float = 0.2,
        old_port: int | None = None,
    ) -> bool:
        """Ждет освобождения старого порта и Win32 Mutex в цикле и захватывает мьютекс."""
        deadline = time.monotonic() + max(0.2, float(timeout))
        step = max(0.05, float(poll_interval))
        while True:
            port_busy = False
            if old_port is not None and _is_valid_port(old_port):
                ping_ok, _ = probe_clipper_ping(int(old_port), timeout=0.3)
                port_busy = ping_ok or is_port_listening(int(old_port), timeout=0.15)
            if not port_busy and self.acquire():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(min(step, max(0.01, deadline - time.monotonic())))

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
