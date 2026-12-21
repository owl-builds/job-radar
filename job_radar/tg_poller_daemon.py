"""Лёгкий фоновый воркер обработки Inline-кнопок Telegram (безопасен под pythonw.exe)."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from job_radar.db import VacancyDB
from job_radar.exporters.telegram_notifier import TelegramNotifier
from job_radar.tg_poller_lock import (
    MUTEX_NAME,
    SingleInstanceLock,
    poller_log_path,
    poller_stop_path,
)

_LOG_MAX_BYTES = 1_000_000
_LOG_BACKUP_COUNT = 1


def _configure_daemon_logger(base_dir: Path) -> logging.Logger:
    """Настраивает ротируемый файловый лог без StreamHandler (безопасно при stdout=None под pythonw.exe)."""
    log_path = poller_log_path(base_dir)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("job_radar.tg_poller_daemon")
    log.setLevel(logging.INFO)
    log.propagate = False
    for h in list(log.handlers):
        log.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    handler = RotatingFileHandler(
        log_path,
        maxBytes=_LOG_MAX_BYTES,
        backupCount=_LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(handler)
    return log


def _load_env_and_db_path(base_dir: Path) -> tuple[str, str, Path, int]:
    """Читает TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID и путь к vacancies.db без тяжёлых зависимостей."""
    env_path = base_dir / ".env"
    env_vals: dict[str, Any] = dotenv_values(env_path) if env_path.exists() else {}
    token = str(env_vals.get("TELEGRAM_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = str(env_vals.get("TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or "").strip()

    db_path = base_dir / "vacancies.db"
    tz_offset = 3
    cfg_path = base_dir / "config.yaml"
    if cfg_path.exists():
        try:
            import yaml

            raw_cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
            if isinstance(raw_cfg, dict):
                if raw_cfg.get("tz_offset_hours") is not None:
                    tz_offset = int(raw_cfg["tz_offset_hours"])
                custom_db = str(raw_cfg.get("db_path") or "").strip()
                if custom_db:
                    cand = Path(custom_db)
                    db_path = cand if cand.is_absolute() else (base_dir / cand)
        except Exception:
            pass

    return token, chat_id, db_path, tz_offset


def run_poller_daemon(
    base_dir: Path,
    *,
    poll_timeout: int = 25,
    mutex_name: str = MUTEX_NAME,
    stop_event: threading.Event | None = None,
    max_iterations: int | None = None,
) -> int:
    """Основной цикл фонового Telegram-поллера с защитой от дублей, сна ПК и обрывов сети."""
    root = Path(base_dir).resolve()
    log = _configure_daemon_logger(root)

    lock = SingleInstanceLock(root, mutex_name=mutex_name)
    if not lock.acquire():
        log.info("Второй экземпляр поллера не запущен: блокировка уже занята (%s).", mutex_name)
        return 0

    stop_flag = poller_stop_path(root)
    try:
        if stop_flag.exists():
            stop_flag.unlink(missing_ok=True)
    except Exception:
        pass

    stopper = stop_event if stop_event is not None else threading.Event()

    def _on_signal(_signum: int, _frame: Any) -> None:
        stopper.set()

    if threading.current_thread() is threading.main_thread():
        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    signal.signal(sig, _on_signal)
                except Exception:
                    pass

    try:
        token, chat_id, db_path, tz_offset = _load_env_and_db_path(root)
        if not token or not chat_id:
            log.info("TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID не заданы — завершение демона.")
            return 0

        db = VacancyDB(db_path, tz_offset)
        notifier = TelegramNotifier(token, chat_id)
        log.info(
            "Telegram-демон запущен (pid=%d, db=%s, timeout=%ds).",
            os.getpid(),
            db_path.name,
            poll_timeout,
        )

        conflict_logged = False
        net_backoff = 5.0
        conflict_backoff = 15.0
        iterations = 0

        while not stopper.is_set():
            if stop_flag.exists():
                log.info("Обнаружен флаг остановки — корректное завершение.")
                break

            if max_iterations is not None and iterations >= max_iterations:
                break
            iterations += 1

            try:
                last_id = db.get_tg_last_update_id()
                offset = last_id + 1 if last_id > 0 else None
                updates, err = notifier.get_updates(offset=offset, timeout=poll_timeout)
            except Exception as exc:
                log.warning("Ошибка цикла опроса Telegram (%s) — пауза %.0fс.", type(exc).__name__, net_backoff)
                stopper.wait(net_backoff)
                net_backoff = min(net_backoff * 1.5, 30.0)
                continue

            if stopper.is_set() or stop_flag.exists():
                break

            if err == 409:
                if not conflict_logged:
                    log.warning("409 Conflict (обнаружен другой поллер) — мягкий бэкофф.")
                    conflict_logged = True
                stopper.wait(conflict_backoff)
                conflict_backoff = min(conflict_backoff * 1.5, 60.0)
                continue

            if err is not None:
                stopper.wait(net_backoff)
                net_backoff = min(net_backoff * 1.5, 30.0)
                continue

            # Соединение живо — сбрасываем бэкоффы
            net_backoff = 5.0
            if conflict_logged:
                log.info("Конфликт 409 устранён — работа поллера восстановлена.")
                conflict_logged = False
                conflict_backoff = 15.0

            if not updates:
                continue

            max_update_id = last_id
            for upd in updates:
                try:
                    uid = int(upd.get("update_id") or 0)
                except (TypeError, ValueError):
                    uid = 0
                if uid > max_update_id:
                    max_update_id = uid
                cb = upd.get("callback_query")
                if isinstance(cb, dict):
                    try:
                        notifier.process_callback_query(cb, db)
                    except Exception as exc:
                        log.warning("Ошибка обработки callback_query: %s", exc)

            if max_update_id > last_id:
                try:
                    db.set_tg_last_update_id(max_update_id)
                except Exception as exc:
                    log.warning("Не удалось обновить tg_last_update_id: %s", exc)

        log.info("Telegram-демон остановлен (pid=%d).", os.getpid())
        return 0
    finally:
        try:
            if stop_flag.exists():
                stop_flag.unlink(missing_ok=True)
        except Exception:
            pass
        lock.release()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Фоновый демон Inline-кнопок Telegram (pythonw.exe)")
    parser.add_argument("--base-dir", default="", help="Корневая папка проекта (по умолчанию корень репозитория)")
    parser.add_argument("--timeout", type=int, default=25, help="Long-polling timeout в секундах")
    args = parser.parse_args(argv)

    base = Path(args.base_dir).resolve() if args.base_dir else Path(__file__).resolve().parent.parent
    return run_poller_daemon(base, poll_timeout=max(1, int(args.timeout)))


if __name__ == "__main__":
    sys.exit(main())
