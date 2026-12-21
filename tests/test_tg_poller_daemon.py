"""Тесты Single-Instance Lock, фонового Telegram-демона (pythonw.exe) и API управления из GUI."""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from job_radar.db import VacancyDB
from job_radar.exporters.telegram_notifier import (
    TelegramCallbackPoller,
    TelegramNotifier,
    drain_telegram_callbacks,
)
from job_radar.gui_setup import build_html_page, create_setup_server
from job_radar.tg_poller_daemon import run_poller_daemon
from job_radar.tg_poller_lock import (
    SingleInstanceLock,
    is_poller_lock_held,
    poller_log_path,
    poller_pid_path,
    poller_stop_path,
)
from job_radar.tg_poller_manager import find_pythonw_executable


def _test_mutex_name(tag: str) -> str:
    return f"Local\\UniversalJobRadarTgPoller_test_{os.getpid()}_{tag}"


def test_single_instance_lock_prevents_second_instance_and_skips_drain(
    tmp_path: Path, monkeypatch: Any
) -> None:
    mutex = _test_mutex_name("lock")
    lock1 = SingleInstanceLock(tmp_path, mutex_name=mutex)
    lock2 = SingleInstanceLock(tmp_path, mutex_name=mutex)

    assert lock1.acquire() is True
    assert poller_pid_path(tmp_path).exists()
    held, pid = is_poller_lock_held(tmp_path, mutex_name=mutex)
    assert held is True
    assert pid == os.getpid()

    # Второй экземпляр не может захватить блокировку
    assert lock2.acquire() is False

    # drain_telegram_callbacks обязан пропустить опрос, чтобы не ловить 409 Conflict
    get_called = {"n": 0}
    db = VacancyDB(tmp_path / "vacancies.db")
    notifier = TelegramNotifier("tok", "12345", retry_sleep_scale=0.0)
    monkeypatch.setattr(
        notifier,
        "get_updates",
        lambda **_kw: (get_called.__setitem__("n", get_called["n"] + 1) or [], None),
    )
    assert (
        drain_telegram_callbacks(
            "tok",
            "12345",
            db,
            notifier=notifier,
            base_dir=tmp_path,
            mutex_name=mutex,
        )
        == 0
    )
    assert get_called["n"] == 0

    # Встроенный поллер GUI также не стартует при активном внешнем демоне
    gui_poller = TelegramCallbackPoller(
        "tok",
        "12345",
        db,
        base_dir=tmp_path,
        mutex_name=mutex,
    )
    assert gui_poller.start() is False

    # После освобождения блокировки PID-файл удалён и lock2 успешно захватывает
    lock1.release()
    assert not poller_pid_path(tmp_path).exists()
    held_after, _ = is_poller_lock_held(tmp_path, mutex_name=mutex)
    assert held_after is False
    assert lock2.acquire() is True
    lock2.release()


def test_daemon_safe_with_none_stdout_stderr_and_recovers_from_errors(
    tmp_path: Path, monkeypatch: Any
) -> None:
    (tmp_path / ".env").write_text(
        "TELEGRAM_BOT_TOKEN=fake_tok\nTELEGRAM_CHAT_ID=12345\n",
        encoding="utf-8",
    )
    mutex = _test_mutex_name("headless")
    calls = {"n": 0}

    def _fake_get_updates(self: Any, *, offset: int | None = None, timeout: int = 0) -> tuple[list[dict[str, Any]], int | None]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("network drop after sleep")
        # Ставим флаг остановки на второй итерации
        poller_stop_path(tmp_path).write_text("stop", encoding="utf-8")
        return [], None

    monkeypatch.setattr("job_radar.tg_poller_daemon.TelegramNotifier.get_updates", _fake_get_updates)
    monkeypatch.setattr("sys.stdout", None)
    monkeypatch.setattr("sys.stderr", None)

    stop_ev = threading.Event()
    # Намеренно не делаем sleep 5s при исключении — заменяем wait на мгновенный
    monkeypatch.setattr(stop_ev, "wait", lambda _timeout=None: False)

    rc = run_poller_daemon(
        tmp_path,
        poll_timeout=1,
        mutex_name=mutex,
        stop_event=stop_ev,
        max_iterations=5,
    )
    assert rc == 0
    assert calls["n"] == 2
    assert not poller_pid_path(tmp_path).exists()
    assert not poller_stop_path(tmp_path).exists()
    log_txt = poller_log_path(tmp_path).read_text(encoding="utf-8")
    assert "Telegram-демон запущен" in log_txt
    assert "Ошибка цикла опроса Telegram" in log_txt
    assert "Telegram-демон остановлен" in log_txt


def test_daemon_exits_cleanly_when_lock_held(tmp_path: Path) -> None:
    mutex = _test_mutex_name("dup")
    with SingleInstanceLock(tmp_path, mutex_name=mutex) as primary_lock:
        assert primary_lock.acquired is True
        rc = run_poller_daemon(tmp_path, poll_timeout=1, mutex_name=mutex, max_iterations=1)
        assert rc == 0
        log_txt = poller_log_path(tmp_path).read_text(encoding="utf-8")
        assert "Второй экземпляр поллера не запущен" in log_txt


def test_find_pythonw_prefers_venv(tmp_path: Path) -> None:
    fake_pyw = tmp_path / ".venv" / "Scripts" / "pythonw.exe"
    fake_pyw.parent.mkdir(parents=True, exist_ok=True)
    fake_pyw.write_bytes(b"")
    assert find_pythonw_executable(tmp_path) == fake_pyw.resolve()


def test_gui_tg_poller_api_endpoints_and_html(tmp_path: Path, monkeypatch: Any) -> None:
    state = {"running": False, "autostart": False, "pid": None, "configured": True}

    monkeypatch.setattr(
        "job_radar.tg_poller_manager.get_poller_status",
        lambda _base: dict(state),
    )

    def _fake_start(_base: Path) -> tuple[bool, str, dict[str, Any]]:
        state["running"] = True
        state["pid"] = 4242
        return True, "Фон Telegram-кнопок запущен (PID 4242).", dict(state)

    def _fake_stop(_base: Path) -> tuple[bool, str, dict[str, Any]]:
        state["running"] = False
        state["pid"] = None
        return True, "Фон Telegram-кнопок остановлен.", dict(state)

    def _fake_autostart(enabled: bool, _base: Path) -> tuple[bool, str]:
        state["autostart"] = bool(enabled)
        return True, "ok"

    monkeypatch.setattr("job_radar.tg_poller_manager.start_poller_daemon", _fake_start)
    monkeypatch.setattr("job_radar.tg_poller_manager.stop_poller_daemon", _fake_stop)
    monkeypatch.setattr("job_radar.tg_poller_manager.set_autostart_enabled", _fake_autostart)

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base_url = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base_url}/api/tg-poller/status", timeout=5) as r:
            d0 = json.loads(r.read().decode("utf-8"))
        assert d0["ok"] is True and d0["running"] is False and d0["autostart"] is False

        req_start = urllib.request.Request(
            f"{base_url}/api/tg-poller/toggle",
            data=json.dumps({"action": "start"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_start, timeout=5) as r:
            d1 = json.loads(r.read().decode("utf-8"))
        assert d1["ok"] is True and d1["running"] is True and d1["pid"] == 4242

        req_auto = urllib.request.Request(
            f"{base_url}/api/tg-poller/autostart",
            data=json.dumps({"enabled": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_auto, timeout=5) as r:
            d2 = json.loads(r.read().decode("utf-8"))
        assert d2["ok"] is True and d2["autostart"] is True

        req_stop = urllib.request.Request(
            f"{base_url}/api/tg-poller/toggle",
            data=json.dumps({"action": "stop"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_stop, timeout=5) as r:
            d3 = json.loads(r.read().decode("utf-8"))
        assert d3["ok"] is True and d3["running"] is False

        req_bad = urllib.request.Request(
            f"{base_url}/api/tg-poller/toggle",
            data=json.dumps({"action": "boom"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(req_bad, timeout=5)
            raise AssertionError("Ожидался HTTP 400")
        except urllib.error.HTTPError as err:
            assert err.code == 400
    finally:
        srv.shutdown()
        srv.server_close()

    html = build_html_page()
    assert "<title>Отклик</title>" in html
    web_dist = Path(__file__).resolve().parent.parent / "job_radar" / "web_dist"
    bundle_js = "\n".join(p.read_text(encoding="utf-8") for p in (web_dist / "assets").glob("*.js"))
    for marker in (
        "Быстрые кнопки в Telegram",
        "Запускать автоматически вместе с Windows",
        "/api/tg-poller/status",
        "/api/tg-poller/toggle",
        "/api/tg-poller/autostart",
    ):
        assert marker in bundle_js
