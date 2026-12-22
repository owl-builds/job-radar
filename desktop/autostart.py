"""Опциональная регистрация автозапуска Отклика в реестре текущего пользователя (HKCU)."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "Otklik"
_FORBIDDEN_CMD_CHARS = ('"', "\r", "\n", "\x00")


def _validate_path_text(value: str, label: str) -> str:
    if any(ch in value for ch in _FORBIDDEN_CMD_CHARS):
        raise ValueError(f"Недопустимый символ в пути ({label})")
    return value


def find_pythonw_executable(base_dir: Path) -> Path:
    """Находит предпочтительный интерпретатор без консоли для автозапуска."""
    resolved = Path(base_dir).resolve()
    candidates = (
        resolved / ".venv" / "Scripts" / "pythonw.exe",
        Path(sys.executable).resolve().parent / "pythonw.exe",
        resolved / ".venv" / "Scripts" / "python.exe",
    )
    for cand in candidates:
        if cand.exists():
            return cand
    return Path(sys.executable).resolve()


def build_autostart_command(
    base_dir: Path,
    *,
    pythonw_path: Path | None = None,
) -> str:
    """Формирует командную строку автозапуска для HKCU Run."""
    resolved = Path(base_dir).resolve()
    launcher = resolved / "launch_otklik.pyw"
    exe = Path(pythonw_path).resolve() if pythonw_path is not None else find_pythonw_executable(resolved)
    exe_str = _validate_path_text(str(exe), "pythonw_path")
    launcher_str = _validate_path_text(str(launcher), "launch_otklik.pyw")
    return f'"{exe_str}" "{launcher_str}" --minimized'


def _resolve_winreg(winreg_mod: Any | None) -> Any | None:
    if winreg_mod is not None:
        return winreg_mod
    if sys.platform != "win32":
        return None
    try:
        import winreg

        return winreg
    except ImportError:
        return None


def is_autostart_enabled(
    base_dir: Path,
    *,
    winreg_mod: Any | None = None,
    key_path: str = RUN_KEY_PATH,
    value_name: str = RUN_VALUE_NAME,
) -> bool:
    """Проверяет, включён ли автозапуск для указанной ``base_dir``."""
    reg = _resolve_winreg(winreg_mod)
    if reg is None:
        return False

    launcher = os.path.normcase(str((Path(base_dir).resolve() / "launch_otklik.pyw").resolve()))
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, key_path, 0, reg.KEY_READ) as key:
            raw_val, _ = reg.QueryValueEx(key, value_name)
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.debug("Не удалось прочитать ключ автозапуска: %s", exc)
        return False

    if not isinstance(raw_val, str) or not raw_val.strip():
        return False
    return launcher in os.path.normcase(raw_val)


def set_autostart_enabled(
    base_dir: Path,
    enabled: bool,
    *,
    winreg_mod: Any | None = None,
    pythonw_path: Path | None = None,
    key_path: str = RUN_KEY_PATH,
    value_name: str = RUN_VALUE_NAME,
) -> bool:
    """Включает или отключает автозапуск Отклика в HKCU без прав администратора."""
    reg = _resolve_winreg(winreg_mod)
    if reg is None:
        return False

    if enabled:
        try:
            command = build_autostart_command(base_dir, pythonw_path=pythonw_path)
        except ValueError as exc:
            logger.warning("Отклонён небезопасный путь для автозапуска: %s", exc)
            return False
        try:
            with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, key_path, 0, reg.KEY_SET_VALUE) as key:
                reg.SetValueEx(key, value_name, 0, reg.REG_SZ, command)
            return True
        except OSError as exc:
            logger.warning("Не удалось записать ключ автозапуска: %s", exc)
            return False

    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, key_path, 0, reg.KEY_SET_VALUE) as key:
            try:
                reg.DeleteValue(key, value_name)
            except FileNotFoundError:
                pass
        return True
    except FileNotFoundError:
        return True
    except OSError as exc:
        logger.warning("Не удалось удалить ключ автозапуска: %s", exc)
        return False
