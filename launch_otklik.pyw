"""Бесконсольный лаунчер настольного приложения Отклик v4.3."""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

_CREATE_NO_WINDOW = 0x08000000
_LOG_MAX_BYTES = 1024 * 1024
_DELEGATED_ENV = "OTKLIK_DELEGATED"

BASE_DIR = Path(__file__).resolve().parent
LOG_PATH = BASE_DIR / "logs" / "desktop.log"


def _rotate_log_if_needed(log_path: Path, max_bytes: int = _LOG_MAX_BYTES) -> None:
    try:
        if log_path.exists() and log_path.stat().st_size > max_bytes:
            backup = log_path.with_suffix(log_path.suffix + ".1")
            if backup.exists():
                backup.unlink()
            os.replace(log_path, backup)
    except OSError:
        pass


def configure_windowless_streams(log_path: Path = LOG_PATH, *, rotate: bool = True) -> Any | None:
    """Перенаправляет None-потоки pythonw.exe в UTF-8 лог-файл."""
    log_fh = None
    needs_redirect = sys.stdout is None or sys.stderr is None
    if needs_redirect:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if rotate:
            _rotate_log_if_needed(log_path)
        log_fh = log_path.open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_fh
        if sys.stderr is None:
            sys.stderr = log_fh
    if sys.stdin is None:
        sys.stdin = io.StringIO("")
    return log_fh


def _write_fatal_traceback(log_path: Path, header: str, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
    """Гарантированно записывает полный traceback необработанного исключения в лог-файл."""
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        tb_text = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"{ts} [CRITICAL] launch_otklik: {header}\n{tb_text}\n")
            fh.flush()
    except Exception:
        pass


def _configure_logging(log_path: Path = LOG_PATH, *, stream_fh: Any | None = None) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if stream_fh is None:
        _rotate_log_if_needed(log_path)
    root = logging.getLogger()
    target_norm = os.path.normcase(str(log_path.resolve()))
    already_attached = False
    for existing in list(root.handlers):
        existing_stream = getattr(existing, "stream", None)
        existing_base = getattr(existing, "baseFilename", None)
        existing_tag = getattr(existing, "_otklik_log_path", None)
        if existing_tag == target_norm:
            already_attached = True
            break
        if stream_fh is not None and existing_stream is stream_fh:
            already_attached = True
            break
        if existing_base and os.path.normcase(str(Path(existing_base).resolve())) == target_norm:
            already_attached = True
            break

    if not already_attached:
        handler: logging.Handler
        if stream_fh is not None:
            handler = logging.StreamHandler(stream_fh)
        else:
            handler = logging.FileHandler(log_path, encoding="utf-8")
        handler._otklik_log_path = target_norm  # type: ignore[attr-defined]
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)

    def _excepthook(exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        try:
            logging.getLogger("launch_otklik").critical(
                "Необработанное исключение",
                exc_info=(exc_type, exc_val, exc_tb),
            )
            for h in logging.getLogger().handlers:
                try:
                    h.flush()
                except Exception:
                    pass
        except Exception:
            _write_fatal_traceback(log_path, "Необработанное исключение", exc_type, exc_val, exc_tb)

    def _thread_excepthook(args: Any) -> None:
        tname = getattr(args.thread, "name", "?")
        try:
            logging.getLogger("launch_otklik").critical(
                "Необработанное исключение в потоке %s",
                tname,
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )
            for h in logging.getLogger().handlers:
                try:
                    h.flush()
                except Exception:
                    pass
        except Exception:
            _write_fatal_traceback(
                log_path,
                f"Необработанное исключение в потоке {tname}",
                args.exc_type,
                args.exc_value,
                args.exc_traceback,
            )

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook


def should_delegate_to_venv(
    base_dir: Path,
    argv: list[str],
    *,
    current_executable: str | None = None,
    env: dict[str, str] | None = None,
    platform_name: str | None = None,
) -> Path | None:
    """Возвращает путь к .venv\\Scripts\\pythonw.exe, если нужно делегировать запуск."""
    eff_platform = platform_name if platform_name is not None else sys.platform
    if eff_platform != "win32":
        return None
    eff_env = env if env is not None else os.environ
    if eff_env.get(_DELEGATED_ENV) == "1" or "--no-reexec" in argv:
        return None

    venv_pythonw = Path(base_dir).resolve() / ".venv" / "Scripts" / "pythonw.exe"
    if not venv_pythonw.exists():
        return None

    cur_exe = Path(current_executable if current_executable is not None else sys.executable).resolve()
    venv_dir = os.path.normcase(str((Path(base_dir).resolve() / ".venv").resolve()))
    cur_exe_norm = os.path.normcase(str(cur_exe))
    if cur_exe_norm == os.path.normcase(str(venv_pythonw.resolve())):
        return None
    if cur_exe_norm.startswith(venv_dir + os.sep):
        return None
    return venv_pythonw


def _delegate_to_venv(target_exe: Path, base_dir: Path, argv: list[str]) -> int:
    env = dict(os.environ)
    env[_DELEGATED_ENV] = "1"
    cmd = [str(target_exe), str(Path(__file__).resolve()), *argv, "--no-reexec"]
    try:
        subprocess.Popen(
            cmd,
            cwd=str(base_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=_CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        return 0
    except OSError as exc:
        logging.getLogger("launch_otklik").error("Не удалось делегировать запуск в %s: %s", target_exe, exc)
        return 1


def _safe_print_json(payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False)
    stream = sys.stdout
    if stream is None:
        logging.getLogger("launch_otklik").info("%s", text)
        return
    try:
        stream.write(text + "\n")
        stream.flush()
    except (OSError, UnicodeEncodeError, AttributeError):
        try:
            stream.write(json.dumps(payload, ensure_ascii=True) + "\n")
            stream.flush()
        except Exception:
            logging.getLogger("launch_otklik").info("%s", text)


def _post_shutdown(url: str, timeout: float = 3.0) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        f"{url.rstrip('/')}/api/shutdown",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.status) == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def cmd_status(base_dir: Path) -> int:
    """Печатает JSON-статус запущенного экземпляра Отклика."""
    from desktop.single_instance import cleanup_stale_runtime

    info = cleanup_stale_runtime(base_dir, probe_timeout=1.5)
    if info is None:
        _safe_print_json({"running": False, "pid": None, "port": None, "url": None})
        return 1
    _safe_print_json({"running": True, **info.to_dict()})
    return 0


def cmd_stop(base_dir: Path, *, wait_timeout: float = 5.0) -> int:
    """Мягко останавливает запущенный экземпляр через POST /api/shutdown."""
    from desktop.single_instance import (
        cleanup_stale_runtime,
        is_pid_alive,
        read_runtime_info,
        remove_runtime_info,
    )

    info = cleanup_stale_runtime(base_dir, probe_timeout=1.5)
    if info is None:
        _safe_print_json({"ok": False, "stopped": False, "reason": "not_running"})
        return 1

    ok = _post_shutdown(info.url, timeout=3.0)
    deadline = time.monotonic() + max(0.5, float(wait_timeout))
    while time.monotonic() < deadline:
        cur = read_runtime_info(base_dir)
        if not is_pid_alive(info.pid) or cur is None or cur.port != info.port:
            remove_runtime_info(base_dir, expected_pid=info.pid)
            _safe_print_json({"ok": True, "stopped": True, "pid": info.pid, "port": info.port})
            return 0
        time.sleep(0.1)

    _safe_print_json({"ok": ok, "stopped": False, "pid": info.pid, "port": info.port})
    return 0 if ok else 1


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Отклик v4.3 Desktop Launcher")
    parser.add_argument("--minimized", action="store_true", help="Запустить тихо только в трее")
    parser.add_argument("--background", action="store_true", help="Синоним --minimized")
    parser.add_argument("--browser", action="store_true", help="Открыть в обычной вкладке браузера")
    parser.add_argument(
        "--no-native",
        action="store_true",
        help="Отключить нативное окно pywebview и использовать очищенный Edge/браузер",
    )
    parser.add_argument("--status", action="store_true", help="Показать JSON-статус процесса")
    parser.add_argument("--stop", action="store_true", help="Остановить запущенный экземпляр")
    parser.add_argument("--headless", action="store_true", help="Режим без системного трея")
    parser.add_argument("--no-reexec", action="store_true", help="Запретить повторное делегирование в .venv")
    return parser


def main(argv: list[str] | None = None, *, base_dir: Path | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    eff_base = Path(base_dir).resolve() if base_dir is not None else BASE_DIR
    base_str = str(eff_base)
    if base_str not in sys.path:
        sys.path.insert(0, base_str)

    log_path = eff_base / "logs" / "desktop.log"
    # Перенаправляем None-потоки pythonw.exe и вешаем excepthook ДО parse_args и любых импортов
    log_fh = configure_windowless_streams(log_path)
    _configure_logging(log_path, stream_fh=log_fh)

    try:
        parser = build_arg_parser()
        args = parser.parse_args(raw_argv)

        # Для --status и --stop не перенаправляем живой CLI stdout в файл и не делегируем в pythonw
        if not args.status and not args.stop:
            delegate_exe = should_delegate_to_venv(eff_base, raw_argv)
            if delegate_exe is not None:
                return _delegate_to_venv(delegate_exe, eff_base, raw_argv)

        try:
            os.chdir(eff_base)
        except OSError:
            pass

        if args.status:
            return cmd_status(eff_base)
        if args.stop:
            return cmd_stop(eff_base)

        from desktop.icon_gen import APP_USER_MODEL_ID, set_windows_app_user_model_id
        from desktop.tray_app import run_desktop_app

        set_windows_app_user_model_id(APP_USER_MODEL_ID)

        return run_desktop_app(
            eff_base,
            minimized=bool(args.minimized or args.background),
            prefer_tab=bool(args.browser),
            headless_no_tray=bool(args.headless),
            use_native_window=not bool(args.no_native),
        )
    except BaseException:
        if not isinstance(sys.exc_info()[1], SystemExit):
            logging.getLogger("launch_otklik").exception("Критическая ошибка в launch_otklik.main")
        raise
    finally:
        for h in list(logging.getLogger().handlers):
            try:
                h.flush()
            except Exception:
                pass
        if log_fh is not None:
            for h in list(logging.getLogger().handlers):
                if getattr(h, "stream", None) is log_fh:
                    logging.getLogger().removeHandler(h)
            try:
                log_fh.flush()
                if sys.stdout is log_fh:
                    sys.stdout = None
                if sys.stderr is log_fh:
                    sys.stderr = None
                log_fh.close()
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
