"""Тесты Telegram-уведомлений: HTML-безопасность карточек, тихие часы и retry при HTTP 429."""

from __future__ import annotations

from typing import Any

from job_radar.exporters.telegram_notifier import (
    TELEGRAM_MAX_LEN,
    TelegramNotifier,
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
