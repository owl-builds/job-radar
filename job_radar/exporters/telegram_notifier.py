"""Отказоустойчивая доставка карточек с inline-кнопками и health-алертов в Telegram."""

from __future__ import annotations

import html
import logging
import time
from typing import Any

import requests

from job_radar.normalization import extract_contacts

logger = logging.getLogger(__name__)

TELEGRAM_MAX_LEN = 4096


def _esc(text: str) -> str:
    return html.escape(str(text or ""), quote=False)


def _trim(text: str, limit: int) -> str:
    clean = str(text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 1)].rstrip() + "…"


def _score_badge(score: int) -> str:
    if score >= 80:
        return f"🟢 {score}/100"
    if score >= 65:
        return f"🟡 {score}/100"
    return f"⚪ {score}/100"


def is_quiet_hour(current_hour: int, quiet_hours: list[int]) -> bool:
    """Проверяет, попадает ли текущий час (0..23) в интервал тихих часов [start, end]."""
    if len(quiet_hours) != 2:
        return False
    start, end = quiet_hours[0], quiet_hours[1]
    if start == end:
        return False
    if start < end:
        return start <= current_hour < end
    return current_hour >= start or current_hour < end


def build_vacancy_keyboard(vacancy_id: int | None, current_stage: str = "new") -> dict[str, Any] | None:
    """Формирует inline-клавиатуру для карточки вакансии (работает в паре с python main.py --bot)."""
    if not vacancy_id or int(vacancy_id) <= 0:
        return None
    vid = int(vacancy_id)
    saved_lbl = "⭐ В избранном" if current_stage == "saved" else "⭐ Сохранить"
    applied_lbl = "✅ Откликнулся ✓" if current_stage == "applied" else "✅ Отклик"
    hidden_lbl = "👎 Скрыто" if current_stage == "hidden" else "👎 Скрыть"
    return {
        "inline_keyboard": [
            [
                {"text": saved_lbl, "callback_data": f"stage:saved:{vid}"},
                {"text": applied_lbl, "callback_data": f"stage:applied:{vid}"},
                {"text": hidden_lbl, "callback_data": f"stage:hidden:{vid}"},
            ],
            [
                {"text": "🚫 Компания", "callback_data": f"ban:{vid}"},
                {"text": "✉️ Переписать", "callback_data": f"rewrite:{vid}"},
                {"text": "🎯 Собес", "callback_data": f"prep:{vid}"},
            ],
        ]
    }


def format_vacancy_card(
    idx: int,
    vac: dict[str, Any],
    *,
    profile_name: str = "",
    max_len: int = TELEGRAM_MAX_LEN,
) -> str:
    """Собирает валидную HTML-карточку, гарантируя, что ни один HTML-тег не будет разрезан лимитом."""
    badge = _score_badge(int(vac.get("score", 0)))
    title = _trim(vac.get("title", "Без названия"), 140)
    company = _trim(vac.get("company", "Не указана"), 90)
    source = _trim(vac.get("source", ""), 40)
    salary = _trim(vac.get("salary", "Не указана"), 70)
    location = _trim(vac.get("location", "Не указан"), 80)
    url = str(vac.get("url") or "").strip()

    raw_contacts = str(vac.get("contacts") or "").strip()
    if not raw_contacts:
        own_ch = source.replace("tg:", "") if source.startswith("tg:") else ""
        found = extract_contacts(str(vac.get("description") or ""), own_channel=own_ch)
        raw_contacts = " ".join(found)

    budgets = [
        (360, 220, 220, 180, 260, 1100),
        (260, 170, 170, 140, 180, 700),
        (200, 120, 120, 100, 120, 380),
        (140, 90, 90, 0, 0, 0),
    ]

    for b_sum, b_pros, b_cons, b_rf, b_ats, b_cov in budgets:
        lines: list[str] = []
        if profile_name:
            lines.append(f"🧭 <i>{_esc(_trim(profile_name, 60))}</i>")
        lines.append(f"<b>{idx}. {_esc(title)}</b>")
        lines.append(f"🏢 {_esc(company)} | 🔎 {_esc(source)}")
        lines.append(f"💰 {_esc(salary)} | 📍 {_esc(location)}")
        lines.append(f"🎯 Совпадение: <b>{badge}</b>")
        lines.append("")

        summary = _trim(vac.get("summary", ""), b_sum)
        pros = _trim(vac.get("pros", "—") or "—", b_pros)
        cons = _trim(vac.get("cons", "—") or "—", b_cons)
        lines.append(f"📝 <b>Суть:</b> {_esc(summary)}")
        lines.append(f"✅ <b>Плюсы:</b> {_esc(pros)}")
        lines.append(f"⚠️ <b>Нюансы:</b> {_esc(cons)}")

        red_flags = _trim(vac.get("red_flags", ""), b_rf) if b_rf > 0 else ""
        if red_flags:
            lines.append(f"🚩 <b>Красные флаги:</b> {_esc(red_flags)}")

        ats_gaps = _trim(vac.get("ats_gaps", ""), b_ats) if b_ats > 0 else ""
        if ats_gaps:
            lines.append(f"🧩 <b>Подсветить в резюме:</b> {_esc(ats_gaps)}")

        cover = _trim(vac.get("cover_letter", ""), b_cov) if b_cov > 0 else ""
        if cover:
            lines.append("")
            lines.append(f"✉️ <b>Черновик отклика (нажми чтобы скопировать):</b>\n<code>{_esc(cover)}</code>")

        lines.append("")
        if raw_contacts:
            lines.append(f"👤 <b>Контакты:</b> {_esc(_trim(raw_contacts, 120))}")
        if url:
            lines.append(f'🔗 <a href="{_esc(url)}">Открыть вакансию</a>')

        rendered = "\n".join(lines).strip()
        if len(rendered) <= max_len:
            return rendered

    return (
        f"<b>{idx}. {_esc(_trim(title, 100))}</b>\n"
        f"🏢 {_esc(_trim(company, 60))} | 🎯 <b>{badge}</b>\n"
        f'🔗 <a href="{_esc(url)}">Открыть вакансию</a>'
    )


class TelegramNotifier:
    def __init__(self, bot_token: str, chat_id: str, retry_sleep_scale: float = 1.0) -> None:
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.retry_sleep_scale = retry_sleep_scale

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def _send_message(self, text: str, reply_markup: dict[str, Any] | None = None) -> bool:
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        for attempt in range(1, 4):
            try:
                resp = requests.post(url, json=payload, timeout=15)
                if resp.ok:
                    return True
                if resp.status_code == 429:
                    retry_after = 5
                    try:
                        retry_after = int((resp.json().get("parameters") or {}).get("retry_after") or 5)
                    except Exception:
                        pass
                    wait = min(retry_after + 1, 60) * self.retry_sleep_scale
                    logger.warning(
                        "Telegram HTTP 429 (попытка %d/3): пауза %.1fс...",
                        attempt,
                        wait,
                    )
                    if wait > 0:
                        time.sleep(wait)
                    continue

                try:
                    desc = resp.json().get("description", resp.text[:200])
                except Exception:
                    desc = resp.text[:200]
                logger.error(
                    "Ошибка отправки в Telegram (HTTP %s): %s. "
                    "Проверьте TELEGRAM_CHAT_ID и убедитесь, что нажали /start у бота.",
                    resp.status_code,
                    desc,
                )
                return False
            except Exception as exc:
                logger.warning("Сетевая ошибка Telegram (попытка %d/3): %s", attempt, type(exc).__name__)
                if attempt < 3 and self.retry_sleep_scale > 0:
                    time.sleep(2.0 * attempt * self.retry_sleep_scale)
        return False

    def send_digest(
        self,
        *,
        profile_name: str,
        total_collected: int,
        new_analyzed: int,
        queue_total: int,
        cards_to_send: list[dict[str, Any]],
        show_profile_header: bool = False,
        attach_buttons: bool = True,
    ) -> list[dict[str, Any]]:
        """Отправляет сводку и отобранные из очереди БД карточки. Возвращает успешно доставленные."""
        if not self.is_configured:
            logger.info("Telegram не настроен (нет токена или Chat ID) — пропуск отправки.")
            return []

        if not cards_to_send:
            logger.info("[%s] Очередь Telegram пуста — отправка не требуется.", profile_name)
            return []

        hidden_count = max(0, queue_total - len(cards_to_send))
        title_line = f"📡 <b>AI-Радар ({_esc(profile_name)}): свежий дайджест</b>"
        summary_text = (
            f"{title_line}\n\n"
            f"• Собрано с площадок: <b>{total_collected}</b>\n"
            f"• Оценено AI в этом запуске: <b>{new_analyzed}</b>\n"
            f"• В очереди на доставку: <b>{queue_total}</b>\n"
        )
        if hidden_count > 0:
            summary_text += (
                f"• Показываю топ-<b>{len(cards_to_send)}</b> "
                f"(ещё {hidden_count} останутся в очереди и придут позже).\n"
            )

        self._send_message(summary_text)
        if self.retry_sleep_scale > 0:
            time.sleep(0.35 * self.retry_sleep_scale)

        sent_items: list[dict[str, Any]] = []
        for idx, vac in enumerate(cards_to_send, start=1):
            card = format_vacancy_card(
                idx,
                vac,
                profile_name=profile_name if show_profile_header else "",
            )
            kb = (
                build_vacancy_keyboard(vac.get("id"), str(vac.get("user_stage") or "new"))
                if attach_buttons
                else None
            )
            if self._send_message(card, reply_markup=kb):
                sent_items.append(vac)
            if self.retry_sleep_scale > 0:
                time.sleep(0.4 * self.retry_sleep_scale)

        logger.info("[%s] Telegram: отправлено карточек %d/%d", profile_name, len(sent_items), len(cards_to_send))
        return sent_items

    def send_health_alert(self, profile_name: str, unhealthy: list[dict[str, Any]]) -> bool:
        """Отправляет уведомление о деградировавших/сломавшихся источниках."""
        if not self.is_configured or not unhealthy:
            return False
        lines = [
            f"🩺 <b>AI-Радар ({_esc(profile_name)}): проверьте источники</b>",
            "Эти площадки несколько запусков подряд дают ошибки или 0 вакансий:",
            "",
        ]
        for item in unhealthy:
            lines.append(
                f"• <b>{_esc(item['source'])}</b> ({item['consecutive_failures']} раз подряд): "
                f"{_esc(_trim(item.get('last_error', ''), 120))}"
            )
        return self._send_message("\n".join(lines))
