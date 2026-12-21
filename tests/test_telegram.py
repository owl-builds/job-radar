"""Тесты Telegram-уведомлений: HTML-безопасность карточек, тихие часы и retry при HTTP 429."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from job_radar.db import VacancyDB
from job_radar.exporters.telegram_notifier import (
    TELEGRAM_MAX_LEN,
    TelegramNotifier,
    build_notification_keyboard,
    build_source_alert_html,
    build_unified_report_chunks,
    drain_telegram_callbacks,
    format_vacancy_card,
    is_quiet_hour,
)


def test_format_vacancy_card_never_breaks_html_tags_on_huge_input() -> None:
    huge_vac: dict[str, Any] = {
        "title": "Python <Senior> & AI Lead " + ("X" * 300),
        "company": "ООО <Тест> & Ко " + ("Y" * 200),
        "source": "hh",
        "salary": "от 200 000 ₽",
        "location": "Удалённо",
        "score": 92,
        "summary": "Очень длинная выжимка <tag> & " + ("А" * 1500),
        "pros": "Плюсы " + ("Б" * 800),
        "cons": "Минусы " + ("В" * 800),
        "red_flags": "Красный флаг " + ("Г" * 600),
        "ats_gaps": "ATS " + ("Д" * 600),
        "cover_letter": "Сопроводительное письмо <script> " + ("Е" * 3500),
        "contacts": "@hr_anna jobs@test.io",
        "url": "https://hh.ru/vacancy/12345",
    }

    card = format_vacancy_card(1, huge_vac, profile_name="Python Track")
    assert len(card) <= TELEGRAM_MAX_LEN
    # Все открытые HTML-теги закрыты корректно
    assert card.count("<b>") == card.count("</b>")
    assert card.count("<code>") == card.count("</code>")
    assert card.count("<a ") == card.count("</a>")
    assert "<script>" not in card
    assert "&lt;script&gt;" in card or "<code>" not in card


def test_is_quiet_hour_handles_overnight_and_daytime_ranges() -> None:
    assert is_quiet_hour(23, [23, 7])
    assert is_quiet_hour(3, [23, 7])
    assert not is_quiet_hour(7, [23, 7])
    assert not is_quiet_hour(15, [23, 7])

    assert is_quiet_hour(10, [9, 12])
    assert not is_quiet_hour(13, [9, 12])
    assert not is_quiet_hour(10, [])


def test_telegram_retries_on_429(monkeypatch: Any) -> None:
    calls = {"n": 0}

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
            self.status_code = status_code
            self._payload = payload
            self.ok = 200 <= status_code < 300
            self.text = str(payload)

        def json(self) -> dict[str, Any]:
            return self._payload

    def _fake_post(url: str, json: dict[str, Any], timeout: int) -> _FakeResp:
        calls["n"] += 1
        if calls["n"] == 1:
            return _FakeResp(429, {"ok": False, "parameters": {"retry_after": 1}})
        return _FakeResp(200, {"ok": True})

    monkeypatch.setattr("job_radar.exporters.telegram_notifier.requests.post", _fake_post)
    notifier = TelegramNotifier("token", "12345", retry_sleep_scale=0.0)
    assert notifier._send_message("<b>Test</b>") is True
    assert calls["n"] == 2


def test_compact_report_formatting_declensions_currencies_and_collapsed() -> None:
    # 1 вакансия -> "1 новая", без пустой ЗП, без обычной удалёнки, @channel для TG
    one_vac = [
        {
            "title": "Python-разработчик для автоматизации внутренних процессов компании с очень длинным названием",
            "company": "Telegram @python_jobs_ru",
            "source": "telegram:python_jobs_ru",
            "salary": "См. пост",
            "location": "Удалённо / см. пост",
            "score": 88,
            "has_apply_checklist": True,
            "url": "https://t.me/python_jobs_ru/42",
        }
    ]
    chunks_1 = build_unified_report_chunks(
        vacancies=one_vac,
        profile_names=["Python / AI"],
        total_collected=15,
        total_scored=6,
        total_matched=1,
        run_mode="manual",
        run_time_str="21:05",
    )
    assert len(chunks_1) == 1
    msg1 = chunks_1[0]["html"]
    assert "<b>Отклик · новые вакансии (1)</b>  <i>(21:05 · вручную)</i>" in msg1
    assert '🟢 <b>88</b> · <a href="https://t.me/python_jobs_ru/42">' in msg1
    assert "…</a>" in msg1
    assert "@python_jobs_ru" in msg1
    assert "Telegram @python_jobs_ru" not in msg1
    assert "См. пост" not in msg1
    assert "Удалённо" not in msg1
    assert "Открыть ↗" not in msg1
    assert "💰" not in msg1 and "📍" not in msg1
    assert "📋 чек-лист" in msg1
    assert "<i>Собрано 15 → оценено 6 · Python / AI</i>" in msg1
    assert chunks_1[0]["collapsed_html"] == "☑️ <b>Просмотрено</b> · 21:05 · 1 вак. <i>(@python_jobs_ru)</i>"

    # Несколько вакансий -> валюты ₽/€/$ /₸, гибрид/офис, пропуск "Не указана", 3+ компаний с "…"
    multi_vacs = [
        {
            "title": "AI Engineer",
            "company": "Alpha",
            "salary": "150 000–210 000 RUB на руки",
            "location": "Гибрид, Москва",
            "score": 84,
            "url": "https://hh.ru/1",
        },
        {
            "title": "Bot Dev",
            "company": "Beta",
            "salary": "2 500 USD",
            "location": "Удалённо",
            "score": 72,
            "url": "https://hh.ru/2",
        },
        {
            "title": "Automation QA",
            "company": "Gamma",
            "salary": "1 200 EUR",
            "location": "Офис",
            "score": 66,
            "url": "https://hh.ru/3",
        },
        {
            "title": "Script Helper",
            "company": "Delta",
            "salary": "800 000 KZT",
            "location": "Не указан",
            "score": 60,
            "url": "https://hh.ru/4",
        },
        {
            "title": "No Salary Role",
            "company": "Epsilon",
            "salary": "Не указана",
            "location": "Remote",
            "score": 65,
            "url": "https://hh.ru/5",
        },
    ]
    chunks_5 = build_unified_report_chunks(
        vacancies=multi_vacs,
        profile_names=["Python"],
        total_collected=90,
        total_scored=30,
        total_matched=5,
        run_mode="scheduled",
        run_time_str="09:00",
    )
    msg5 = chunks_5[0]["html"]
    assert "Отклик · новые вакансии (5)" in msg5
    assert "09:00 · авто" in msg5
    assert "150–210к ₽" in msg5
    assert "2 500 $" in msg5
    assert "1 200 €" in msg5
    assert "800к ₸" in msg5
    assert "гибрид" in msg5
    assert "офис" in msg5
    assert "Не указана" not in msg5
    assert "⚪ <b>60</b>" in msg5
    assert "🟡 <b>72</b>" in msg5
    assert "<i>(Alpha, Beta, Gamma…)</i>" in chunks_5[0]["collapsed_html"]

    # Компактный alert источников
    alert_full, alert_col = build_source_alert_html(
        [{"source": "rabota", "last_error": "HTTP 403 captcha"}, {"source": "geekjob", "zero_streak": 3}],
        run_time_str="10:15",
    )
    assert "⚠️ <b>Отклик · проблемы источников</b> <i>(10:15)</i>" in alert_full
    assert "<b>rabota</b> — HTTP 403 captcha" in alert_full
    assert "0 вак. подряд (3)" in alert_full
    assert alert_col == "☑️ <b>Алерт просмотрен</b> · 10:15"


def test_tg_notifications_sqlite_and_hide_show_del_callbacks(tmp_path: Path, monkeypatch: Any) -> None:
    db = VacancyDB(tmp_path / "tg.db")
    calls: list[tuple[str, dict[str, Any]]] = []

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
            self.status_code = status_code
            self._payload = payload
            self.ok = 200 <= status_code < 300
            self.text = str(payload)

        def json(self) -> dict[str, Any]:
            return self._payload

    sent_counter = {"mid": 500}

    def _fake_post(url: str, json: dict[str, Any], timeout: int = 15) -> _FakeResp:
        method = url.rsplit("/", 1)[-1]
        calls.append((method, json))
        if method == "sendMessage":
            sent_counter["mid"] += 1
            return _FakeResp(200, {"ok": True, "result": {"message_id": sent_counter["mid"]}})
        if method == "editMessageText":
            return _FakeResp(200, {"ok": True})
        if method == "deleteMessage":
            return _FakeResp(200, {"ok": True})
        if method == "answerCallbackQuery":
            return _FakeResp(200, {"ok": True})
        return _FakeResp(404, {"ok": False})

    monkeypatch.setattr("job_radar.exporters.telegram_notifier.requests.post", _fake_post)

    notifier = TelegramNotifier("bot_tok", "999111", retry_sleep_scale=0.0)
    vacs = [
        {
            "source": "hh",
            "external_id": "v1",
            "title": "Python Dev",
            "company": "Acme",
            "salary": "180 000 RUB",
            "location": "Удалённо",
            "score": 85,
            "audit_verdict": "clean",
            "url": "https://hh.ru/vacancy/v1",
        }
    ]
    delivered = notifier.send_unified_report(
        profile_names=["Python"],
        total_collected=10,
        total_scored=5,
        total_matched=1,
        cards_to_send=vacs,
        run_mode="manual",
        run_time_str="12:30",
        db=db,
    )
    assert len(delivered) == 1
    assert calls[0][0] == "sendMessage"
    send_payload = calls[0][1]
    assert send_payload["disable_web_page_preview"] is True
    kb_rows = send_payload["reply_markup"]["inline_keyboard"]
    cb_hide = kb_rows[0][0]["callback_data"]
    assert cb_hide.startswith("tgn:hide:")
    assert len(cb_hide.encode("utf-8")) <= 64
    assert "127.0.0.1" not in str(send_payload["reply_markup"])
    assert "localhost" not in str(send_payload["reply_markup"])

    notif_id = int(cb_hide.split(":")[-1])
    row = db.get_tg_notification(notif_id)
    assert row is not None and row["message_id"] == 501 and row["is_collapsed"] == 0

    # Проверка drain_telegram_callbacks: hide -> show -> del
    fake_updates_queue = [
        {
            "update_id": 10,
            "callback_query": {
                "id": "cb_1",
                "data": f"tgn:hide:{notif_id}",
                "message": {"chat": {"id": 999111}, "message_id": 501},
            },
        },
        {
            "update_id": 11,
            "callback_query": {
                "id": "cb_2",
                "data": f"tgn:show:{notif_id}",
                "message": {"chat": {"id": 999111}, "message_id": 501},
            },
        },
    ]

    def _fake_get(url: str, params: dict[str, Any], timeout: int = 15) -> _FakeResp:
        return _FakeResp(200, {"ok": True, "result": list(fake_updates_queue)})

    monkeypatch.setattr("job_radar.exporters.telegram_notifier.requests.get", _fake_get)
    isolated_mutex = f"Local\\TestDrain_{tmp_path.name}"
    processed = drain_telegram_callbacks(
        "bot_tok", "999111", db, notifier=notifier, mutex_name=isolated_mutex
    )
    assert processed == 2
    assert db.get_tg_last_update_id() == 11
    methods = [m for m, _ in calls]
    assert methods.count("editMessageText") == 2
    assert methods.count("answerCallbackQuery") == 2
    row_after_show = db.get_tg_notification(notif_id)
    assert row_after_show is not None and row_after_show["is_collapsed"] == 0

    # Отдельное нажатие hide проверяет состояние is_collapsed=1
    assert notifier.process_callback_query(
        {
            "id": "cb_3",
            "data": f"tgn:hide:{notif_id}",
            "message": {"chat": {"id": 999111}, "message_id": 501},
        },
        db,
    )
    row_hidden = db.get_tg_notification(notif_id)
    assert row_hidden is not None and row_hidden["is_collapsed"] == 1

    # Нажатие del удаляет сообщение и запись из БД
    assert notifier.process_callback_query(
        {
            "id": "cb_4",
            "data": f"tgn:del:{notif_id}",
            "message": {"chat": {"id": 999111}, "message_id": 501},
        },
        db,
    )
    assert db.get_tg_notification(notif_id) is None
    assert any(m == "deleteMessage" for m, _ in calls)

    # Клавиатура алерта и 409 Conflict обрабатываются без исключений
    alert_kb = build_notification_keyboard(42, kind="alert", is_collapsed=False)
    assert len(alert_kb["inline_keyboard"][0]) == 2
    assert notifier.send_source_alert([{"source": "hh", "last_error": "timeout"}], run_time_str="12:35", db=db) is True

    monkeypatch.setattr(
        "job_radar.exporters.telegram_notifier.requests.get",
        lambda url, params, timeout=15: _FakeResp(409, {"ok": False, "description": "Conflict"}),
    )
    assert drain_telegram_callbacks("bot_tok", "999111", db, notifier=notifier) == 0
