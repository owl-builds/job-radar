"""Нативные системные уведомления Windows для настольного приложения Отклик v4.2.

Основной канал: существующая иконка системного трея (Shell_NotifyIconW NIF_INFO),
что даёт мгновенный нативный toast в Action Center Windows 10/11 без консолей и
внешних зависимостей. Если трей не запущен в текущем процессе, используется
безопасный fallback на тихий PowerShell Toast с CREATE_NO_WINDOW.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from typing import Any

logger = logging.getLogger(__name__)

_CREATE_NO_WINDOW = 0x08000000
_POWERSHELL_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"

DEFAULT_APP_TITLE = "Отклик"
COLLECTION_FINISHED_TITLE = "Отклик - новая подборка"

# Текст передаётся строго через переменные окружения с XML-экранированием,
# без строковой интерполяции в код PowerShell.
_POWERSHELL_TOAST_SCRIPT = (
    "$ErrorActionPreference = 'Stop'; "
    "$t = [System.Security.SecurityElement]::Escape($env:OTKLIK_TOAST_TITLE); "
    "$m = [System.Security.SecurityElement]::Escape($env:OTKLIK_TOAST_MESSAGE); "
    "[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]; "
    "[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]; "
    "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
    "$xml.LoadXml(\"<toast><visual><binding template='ToastText02'>"
    "<text id='1'>$t</text><text id='2'>$m</text>"
    "</binding></visual><audio silent='true'/></toast>\"); "
    "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml); "
    f"$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{_POWERSHELL_APP_ID}'); "
    "$notifier.Show($toast)"
)

_tray_lock = threading.Lock()
_tray_notifier: Callable[[str, str], bool] | None = None


def register_tray_notifier(callback: Callable[[str, str], bool] | None) -> None:
    """Регистрирует обработчик уведомлений активной иконки трея."""
    global _tray_notifier
    with _tray_lock:
        _tray_notifier = callback


def unregister_tray_notifier(callback: Callable[[str, str], bool] | None = None) -> None:
    """Снимает регистрацию обработчика трея (идемпотентно)."""
    global _tray_notifier
    with _tray_lock:
        if callback is None or _tray_notifier is callback or _tray_notifier == callback:
            _tray_notifier = None


def get_registered_tray_notifier() -> Callable[[str, str], bool] | None:
    """Возвращает текущий зарегистрированный обработчик трея или None."""
    with _tray_lock:
        return _tray_notifier


def is_test_environment(env: Mapping[str, str] | None = None) -> bool:
    """Определяет, выполняется ли код в тестовой или CI-среде."""
    cur_env = env if env is not None else os.environ
    return bool(
        cur_env.get("PYTEST_CURRENT_TEST")
        or str(cur_env.get("OTKLIK_DISABLE_NOTIFICATIONS") or "").strip() == "1"
        or cur_env.get("CI")
    )


def format_new_matches_message(new_matches_count: int) -> str:
    """Формирует грамотный русский текст о количестве новых вакансий."""
    count = int(new_matches_count)
    mod100 = abs(count) % 100
    mod10 = abs(count) % 10
    if 11 <= mod100 <= 14:
        return f"Найдено {count} новых вакансий"
    if mod10 == 1:
        return f"Найдена {count} новая вакансия"
    if 2 <= mod10 <= 4:
        return f"Найдено {count} новые вакансии"
    return f"Найдено {count} новых вакансий"


def _play_windows_beep() -> None:
    import winsound

    winsound.MessageBeep(winsound.MB_OK)


def play_notification_sound(
    *,
    platform_name: str | None = None,
    sound_fn: Callable[[], Any] | None = None,
    non_blocking: bool = True,
) -> bool:
    """Воспроизводит мягкий стандартный звук Windows без блокировки вызывающего потока."""
    eff_platform = platform_name if platform_name is not None else sys.platform
    if eff_platform != "win32" and sound_fn is None:
        return False

    target = sound_fn if sound_fn is not None else _play_windows_beep

    def _safe_play() -> bool:
        try:
            target()
            return True
        except Exception as exc:
            logger.debug("Не удалось воспроизвести системный звук уведомления: %s", exc)
            return False

    if non_blocking:
        thread = threading.Thread(target=_safe_play, name="otklik-notify-sound", daemon=True)
        thread.start()
        return True

    return _safe_play()


def _send_powershell_toast(
    title: str,
    message: str,
    *,
    run_fn: Callable[..., Any] | None = None,
    timeout: float = 5.0,
) -> bool:
    """Отправляет тихий Windows Toast через PowerShell без окна консоли."""
    runner = run_fn if run_fn is not None else subprocess.run
    proc_env = dict(os.environ)
    proc_env["OTKLIK_TOAST_TITLE"] = title
    proc_env["OTKLIK_TOAST_MESSAGE"] = message

    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-Command",
        _POWERSHELL_TOAST_SCRIPT,
    ]
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": proc_env,
        "timeout": max(1.0, float(timeout)),
        "check": False,
        "creationflags": _CREATE_NO_WINDOW,
    }
    try:
        completed = runner(cmd, **kwargs)
        return int(getattr(completed, "returncode", 1)) == 0
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logger.debug("Fallback PowerShell Toast завершился ошибкой: %s", exc)
        return False


def send_desktop_notification(
    title: str,
    message: str,
    play_sound: bool = False,
    *,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    tray_notify_fn: Callable[[str, str], bool] | None = None,
    powershell_notify_fn: Callable[[str, str], bool] | None = None,
    sound_fn: Callable[[], Any] | None = None,
    allow_in_tests: bool = False,
) -> bool:
    """Отправляет системное уведомление Windows (трей -> PowerShell Toast).

    На не-Windows платформах и в тестовой среде без явных обработчиков безопасно
    выполняет no-op и возвращает ``False`` без исключений.
    """
    eff_platform = platform_name if platform_name is not None else sys.platform
    if eff_platform != "win32":
        return False

    clean_title = str(title or "").strip() or DEFAULT_APP_TITLE
    clean_message = str(message or "").strip()
    if not clean_message:
        return False

    has_injected_backend = tray_notify_fn is not None or powershell_notify_fn is not None
    if not allow_in_tests and not has_injected_backend and is_test_environment(env):
        return False

    delivered = False
    tray_cb = tray_notify_fn if tray_notify_fn is not None else get_registered_tray_notifier()
    if tray_cb is not None:
        try:
            delivered = bool(tray_cb(clean_title, clean_message))
        except Exception as exc:
            logger.debug("Уведомление через иконку трея не удалось: %s", exc)
            delivered = False

    if not delivered:
        ps_cb = powershell_notify_fn if powershell_notify_fn is not None else _send_powershell_toast
        try:
            delivered = bool(ps_cb(clean_title, clean_message))
        except Exception as exc:
            logger.debug("Уведомление через PowerShell Toast не удалось: %s", exc)
            delivered = False

    if delivered and play_sound:
        # При переданном sound_fn (тесты) выполняем синхронно, в проде - в фоновом потоке
        play_notification_sound(
            platform_name=eff_platform,
            sound_fn=sound_fn,
            non_blocking=(sound_fn is None),
        )

    return delivered


def notify_collection_finished(
    new_matches_count: int,
    notify_desktop: bool = True,
    play_sound: bool = False,
    *,
    notify_fn: Callable[[str, str, bool], bool] | None = None,
) -> bool:
    """Уведомляет пользователя о завершении сбора, если нашлись новые вакансии.

    При ``notify_desktop=False`` или ``new_matches_count <= 0`` уведомление не отправляется.
    """
    if not notify_desktop:
        return False

    if isinstance(new_matches_count, bool):
        return False
    try:
        count = int(new_matches_count)
    except (TypeError, ValueError):
        return False

    if count <= 0:
        return False

    message = format_new_matches_message(count)
    sender = notify_fn if notify_fn is not None else send_desktop_notification
    try:
        return bool(sender(COLLECTION_FINISHED_TITLE, message, bool(play_sound)))
    except Exception as exc:
        logger.debug("Не удалось отправить уведомление о завершении сбора: %s", exc)
        return False
