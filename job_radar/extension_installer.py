"""Умный установщик браузерного расширения «Отклик Клиппер» для Windows (только stdlib)."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    import winreg
except ImportError:  # pragma: no cover - не Windows
    winreg = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_CREATE_NO_WINDOW = 0x08000000
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002

_EXTENSION_NAMES_LOWER: frozenset[str] = frozenset(
    {
        "отклик клиппер",
        "otklik clipper",
    }
)

_BROWSER_SPECS: tuple[dict[str, Any], ...] = (
    {
        "id": "chrome",
        "name": "Google Chrome",
        "exe_names": ("chrome.exe",),
        "extensions_url": "chrome://extensions/",
        "prog_id_markers": ("chromehtml",),
        "candidate_paths": (
            ("PROGRAMFILES", r"Google\Chrome\Application\chrome.exe"),
            ("PROGRAMFILES(X86)", r"Google\Chrome\Application\chrome.exe"),
            ("LOCALAPPDATA", r"Google\Chrome\Application\chrome.exe"),
        ),
        "user_data_dirs": (
            ("LOCALAPPDATA", r"Google\Chrome\User Data"),
        ),
    },
    {
        "id": "edge",
        "name": "Microsoft Edge",
        "extensions_url": "edge://extensions/",
        "exe_names": ("msedge.exe",),
        "prog_id_markers": ("msedgehtm",),
        "candidate_paths": (
            ("PROGRAMFILES(X86)", r"Microsoft\Edge\Application\msedge.exe"),
            ("PROGRAMFILES", r"Microsoft\Edge\Application\msedge.exe"),
            ("LOCALAPPDATA", r"Microsoft\Edge\Application\msedge.exe"),
        ),
        "user_data_dirs": (
            ("LOCALAPPDATA", r"Microsoft\Edge\User Data"),
        ),
    },
    {
        "id": "yandex",
        "name": "Яндекс.Браузер",
        "extensions_url": "browser://extensions/",
        "exe_names": ("browser.exe",),
        "prog_id_markers": ("yandexhtml", "yandexbrowser", "yabrowser"),
        "candidate_paths": (
            ("LOCALAPPDATA", r"Yandex\YandexBrowser\Application\browser.exe"),
            ("PROGRAMFILES", r"Yandex\YandexBrowser\Application\browser.exe"),
            ("PROGRAMFILES(X86)", r"Yandex\YandexBrowser\Application\browser.exe"),
        ),
        "user_data_dirs": (
            ("LOCALAPPDATA", r"Yandex\YandexBrowser\User Data"),
        ),
    },
    {
        "id": "brave",
        "name": "Brave",
        "extensions_url": "brave://extensions/",
        "exe_names": ("brave.exe",),
        "prog_id_markers": ("bravehtml",),
        "candidate_paths": (
            ("PROGRAMFILES", r"BraveSoftware\Brave-Browser\Application\brave.exe"),
            ("PROGRAMFILES(X86)", r"BraveSoftware\Brave-Browser\Application\brave.exe"),
            ("LOCALAPPDATA", r"BraveSoftware\Brave-Browser\Application\brave.exe"),
        ),
        "user_data_dirs": (
            ("LOCALAPPDATA", r"BraveSoftware\Brave-Browser\User Data"),
        ),
    },
    {
        "id": "opera",
        "name": "Opera",
        "extensions_url": "opera://extensions/",
        "exe_names": ("opera.exe", "launcher.exe"),
        "prog_id_markers": ("operastable", "operagxstable", "operahtml"),
        "candidate_paths": (
            ("LOCALAPPDATA", r"Programs\Opera\opera.exe"),
            ("LOCALAPPDATA", r"Programs\Opera\launcher.exe"),
            ("LOCALAPPDATA", r"Programs\Opera GX\opera.exe"),
            ("LOCALAPPDATA", r"Programs\Opera GX\launcher.exe"),
            ("PROGRAMFILES", r"Opera\opera.exe"),
            ("PROGRAMFILES", r"Opera\launcher.exe"),
            ("PROGRAMFILES(X86)", r"Opera\opera.exe"),
            ("PROGRAMFILES(X86)", r"Opera\launcher.exe"),
        ),
        "user_data_dirs": (
            ("APPDATA", r"Opera Software\Opera Stable"),
            ("APPDATA", r"Opera Software\Opera GX Stable"),
        ),
    },
    {
        "id": "vivaldi",
        "name": "Vivaldi",
        "extensions_url": "vivaldi://extensions/",
        "exe_names": ("vivaldi.exe",),
        "prog_id_markers": ("vivaldihtm", "vivaldi"),
        "candidate_paths": (
            ("LOCALAPPDATA", r"Vivaldi\Application\vivaldi.exe"),
            ("PROGRAMFILES", r"Vivaldi\Application\vivaldi.exe"),
            ("PROGRAMFILES(X86)", r"Vivaldi\Application\vivaldi.exe"),
        ),
        "user_data_dirs": (
            ("LOCALAPPDATA", r"Vivaldi\User Data"),
        ),
    },
)

__all__ = [
    "copy_text_to_clipboard",
    "detect_chromium_browsers",
    "launch_browser_extension_install",
    "open_extension_folder",
    "resolve_extension_dir",
]


def _normalize_fs_path(raw: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(raw).strip().strip('"')))


def _expand_env_path(env_key: str, rel_subpath: str) -> Path | None:
    base_val = os.environ.get(env_key, "").strip()
    if not base_val:
        return None
    return Path(base_val) / rel_subpath


def _clean_registry_exe_path(raw: str) -> Path | None:
    txt = str(raw or "").strip()
    if not txt:
        return None
    if txt.startswith('"'):
        m = re.match(r'^"([^"]+)"', txt)
        txt = m.group(1) if m else txt.strip('"')
    else:
        txt = txt.split(" -", 1)[0].strip()
    if not txt:
        return None
    try:
        cand = Path(txt)
        if cand.is_file():
            return cand
    except OSError:
        return None
    return None


def _query_app_path(exe_name: str) -> Path | None:
    """Только чтение HKCU/HKLM App Paths для поиска установленного браузера."""
    if winreg is None:
        return None
    subkey = rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
                val, _ = winreg.QueryValueEx(key, "")
                found = _clean_registry_exe_path(str(val or ""))
                if found is not None:
                    return found
        except OSError:
            continue
    return None


def _detect_default_browser_id() -> str | None:
    """Определяет браузер по умолчанию в Windows через HKCU http UserChoice ProgId."""
    if winreg is None:
        return None
    subkey = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ) as key:
            prog_id_raw, _ = winreg.QueryValueEx(key, "ProgId")
    except OSError:
        return None

    prog_id = str(prog_id_raw or "").strip().lower()
    if not prog_id:
        return None

    for spec in _BROWSER_SPECS:
        for marker in spec["prog_id_markers"]:
            if marker in prog_id:
                return str(spec["id"])
    return None


def _resolve_browser_exe(spec: dict[str, Any]) -> Path | None:
    for env_key, rel_path in spec["candidate_paths"]:
        cand = _expand_env_path(env_key, rel_path)
        if cand is not None:
            try:
                if cand.is_file():
                    return cand
            except OSError:
                continue

    for exe_name in spec["exe_names"]:
        found = _query_app_path(exe_name)
        if found is not None:
            return found
    return None


def _iter_preference_files(user_data_dirs: list[Path]) -> list[Path]:
    prefs_files: list[Path] = []
    seen: set[str] = set()
    for base in user_data_dirs:
        try:
            if not base.is_dir():
                continue
        except OSError:
            continue

        candidates: list[Path] = [base / "Default" / "Preferences", base / "Preferences"]
        try:
            for child in sorted(base.glob("Profile *")):
                if child.is_dir():
                    candidates.append(child / "Preferences")
        except OSError:
            pass

        for cand in candidates:
            try:
                if not cand.is_file():
                    continue
                norm = _normalize_fs_path(cand)
                if norm not in seen:
                    seen.add(norm)
                    prefs_files.append(cand)
            except OSError:
                continue
    return prefs_files


def _entry_matches_clipper(meta: dict[str, Any], norm_ext_dir: str) -> bool:
    # Отключённые или удалённые записи пропускаем
    if meta.get("state") == 0:
        return False

    manifest = meta.get("manifest")
    if isinstance(manifest, dict):
        m_name = str(manifest.get("name") or "").strip().lower()
        if m_name in _EXTENSION_NAMES_LOWER:
            return True

    raw_path = str(meta.get("path") or "").strip()
    if raw_path:
        norm_path = _normalize_fs_path(raw_path)
        if norm_ext_dir and norm_path == norm_ext_dir:
            return True
        # Для распакованного расширения в папке с именем extension сверяем родителя
        if norm_ext_dir and norm_path.endswith(f"{os.sep}extension"):
            if norm_ext_dir == norm_path:
                return True
    return False


def _check_extension_installed_in_dirs(user_data_dirs: list[Path], extension_dir: Path | None) -> bool:
    """Только чтение Preferences (никогда не записывает и не изменяет файлы браузера)."""
    norm_ext_dir = _normalize_fs_path(extension_dir) if extension_dir is not None else ""
    for prefs_path in _iter_preference_files(user_data_dirs):
        try:
            with prefs_path.open("r", encoding="utf-8", errors="ignore") as fh:
                data = json.load(fh)
        except Exception:
            continue

        if not isinstance(data, dict):
            continue
        extensions_node = data.get("extensions")
        if not isinstance(extensions_node, dict):
            continue
        settings_node = extensions_node.get("settings")
        if not isinstance(settings_node, dict):
            continue

        for meta in settings_node.values():
            if not isinstance(meta, dict):
                continue
            if _entry_matches_clipper(meta, norm_ext_dir):
                return True
    return False


def resolve_extension_dir(base_dir: Path | str | None = None) -> Path:
    """Надёжно находит папку extension/ с manifest.json рядом с корнем Отклика."""
    candidates: list[Path] = []
    if base_dir is not None:
        base_path = Path(base_dir)
        candidates.append(base_path / "extension")
    pkg_root = Path(__file__).resolve().parent.parent
    candidates.append(pkg_root / "extension")
    candidates.append(Path(sys.executable).resolve().parent / "extension")
    candidates.append(Path.cwd() / "extension")

    seen: set[str] = set()
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        norm = _normalize_fs_path(resolved)
        if norm in seen:
            continue
        seen.add(norm)
        try:
            if (resolved / "manifest.json").is_file():
                return resolved
        except OSError:
            continue

    fallback_root = Path(base_dir) if base_dir is not None else pkg_root
    return (fallback_root / "extension").resolve()


def copy_text_to_clipboard(text: str) -> bool:
    """Копирует строку в буфер обмена Windows без мигающих окон консоли."""
    payload = str(text or "")
    if sys.platform == "win32":
        if _copy_clipboard_win32(payload):
            return True
    return _copy_clipboard_clip_exe(payload)


def _copy_clipboard_win32(text: str) -> bool:
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL

        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.restype = wintypes.HGLOBAL

        encoded = (text + "\0").encode("utf-16-le")
        size = len(encoded)
        if not user32.OpenClipboard(None):
            return False
        h_mem = None
        try:
            if not user32.EmptyClipboard():
                return False
            h_mem = kernel32.GlobalAlloc(_GMEM_MOVEABLE, size)
            if not h_mem:
                return False
            ptr = kernel32.GlobalLock(h_mem)
            if not ptr:
                kernel32.GlobalFree(h_mem)
                return False
            try:
                ctypes.memmove(ptr, encoded, size)
            finally:
                kernel32.GlobalUnlock(h_mem)
            if not user32.SetClipboardData(_CF_UNICODETEXT, h_mem):
                kernel32.GlobalFree(h_mem)
                return False
            # После успешного SetClipboardData памятью владеет система
            h_mem = None
            return True
        finally:
            if h_mem:
                kernel32.GlobalFree(h_mem)
            user32.CloseClipboard()
    except Exception as exc:
        logger.debug("Не удалось скопировать путь через Win32 clipboard: %s", exc)
        return False


def _copy_clipboard_clip_exe(text: str) -> bool:
    try:
        subprocess.run(
            ["clip.exe"],
            input=text.encode("utf-16-le"),
            creationflags=_CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            timeout=3,
            check=True,
        )
        return True
    except Exception as exc:
        logger.debug("Не удалось скопировать путь через clip.exe: %s", exc)
        return False


def detect_chromium_browsers(base_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """Возвращает список реально установленных Chromium-браузеров Windows (дефолтный первым)."""
    ext_dir = resolve_extension_dir(base_dir)
    default_id = _detect_default_browser_id()
    found: list[dict[str, Any]] = []

    for spec in _BROWSER_SPECS:
        exe_path = _resolve_browser_exe(spec)
        if exe_path is None:
            continue

        user_data_dirs: list[Path] = []
        for env_key, rel_dir in spec["user_data_dirs"]:
            ud = _expand_env_path(env_key, rel_dir)
            if ud is not None:
                user_data_dirs.append(ud)

        is_installed = _check_extension_installed_in_dirs(user_data_dirs, ext_dir)
        browser_id = str(spec["id"])
        found.append(
            {
                "id": browser_id,
                "name": str(spec["name"]),
                "exe_path": str(exe_path),
                "extensions_url": str(spec["extensions_url"]),
                "is_default": bool(default_id and browser_id == default_id),
                "is_installed": is_installed,
            }
        )

    found.sort(key=lambda item: 0 if item["is_default"] else 1)
    return found


def open_extension_folder(base_dir: Path | str | None = None) -> dict[str, Any]:
    """Открывает папку extension в Проводнике Windows с выделенным каталогом."""
    ext_dir = resolve_extension_dir(base_dir)
    if not (ext_dir / "manifest.json").is_file():
        return {
            "ok": False,
            "error": "Не найдена папка расширения (отсутствует extension/manifest.json).",
        }
    try:
        subprocess.Popen(["explorer.exe", f"/select,{ext_dir}"], close_fds=True)
    except Exception as exc:
        logger.warning("Не удалось открыть папку расширения %s: %s", ext_dir, exc)
        return {
            "ok": False,
            "error": f"Не удалось открыть Проводник Windows: {exc}",
        }
    return {
        "ok": True,
        "extension_path": str(ext_dir),
        "folder_opened": True,
    }


def launch_browser_extension_install(
    browser_id: str,
    base_dir: Path | str | None = None,
    open_folder: bool = True,
) -> dict[str, Any]:
    """Копирует путь к extension/, открывает страницу расширений браузера и (опционально) Проводник."""
    ext_dir = resolve_extension_dir(base_dir)
    if not (ext_dir / "manifest.json").is_file():
        return {
            "ok": False,
            "error": "Не найдена папка расширения (отсутствует extension/manifest.json).",
        }

    clean_id = str(browser_id or "").strip().lower()
    if not clean_id:
        return {
            "ok": False,
            "error": "Не указан браузер для установки.",
        }

    browsers = detect_chromium_browsers(base_dir)
    target = next((b for b in browsers if b["id"] == clean_id), None)
    if target is None:
        return {
            "ok": False,
            "error": f"Браузер '{clean_id}' не найден на этом компьютере.",
        }

    ext_path_str = str(ext_dir)
    clipboard_copied = copy_text_to_clipboard(ext_path_str)

    try:
        subprocess.Popen([target["exe_path"], target["extensions_url"]], close_fds=True)
    except Exception as exc:
        logger.warning("Не удалось запустить %s: %s", target["name"], exc)
        return {
            "ok": False,
            "error": f"Не удалось запустить {target['name']}: {exc}",
        }

    folder_opened = False
    if open_folder:
        try:
            subprocess.Popen(["explorer.exe", f"/select,{ext_dir}"], close_fds=True)
            folder_opened = True
        except Exception as exc:
            logger.warning("Не удалось открыть папку расширения %s: %s", ext_dir, exc)

    return {
        "ok": True,
        "browser_id": target["id"],
        "browser_name": target["name"],
        "extensions_url": target["extensions_url"],
        "extension_path": ext_path_str,
        "clipboard_copied": clipboard_copied,
        "folder_opened": folder_opened,
    }
