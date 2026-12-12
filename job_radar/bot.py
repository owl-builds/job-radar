"""Интерактивный Telegram-бот (long-polling): обработка inline-кнопок, CRM-команд и AI Copilot."""

from __future__ import annotations

import html
import logging
import threading
import time
from typing import Any

import requests

from job_radar.config_schema import ProfileConfig, RuntimeSettings
from job_radar.db import VacancyDB
from job_radar.exporters.telegram_notifier import (
    build_vacancy_keyboard,
    format_vacancy_card,
)
from job_radar.llm.copilot import generate_interview_prep, rewrite_cover_letter
from job_radar.llm.router import LLMRouter
from job_radar.pipeline import run_pipeline

logger = logging.getLogger("telegram_bot")


def _esc(text: str) -> str:
    return html.escape(str(text or ""), quote=False)


class InteractiveTelegramBot:
    """Двусторонний бот управления радаром и Mini-CRM (без внешних тяжёлых фреймворков)."""

    def __init__(
        self,
        settings: RuntimeSettings,
        *,
        db: VacancyDB | None = None,
        router: LLMRouter | None = None,
    ) -> None:
        self.settings = settings
        self.token = settings.telegram_bot_token
        self.db = db or VacancyDB(settings.db_path, settings.config.tz_offset_hours)
        self.router = router if router is not None else LLMRouter.from_config(settings.config.llm)
        self.allowed_chat_ids = self._collect_allowed_chats()
        self._pipeline_lock = threading.Lock()
        self._running_pipeline = False

    def _collect_allowed_chats(self) -> set[str]:
        ids: set[str] = set()
        if self.settings.telegram_chat_id:
            ids.add(str(self.settings.telegram_chat_id).strip())
        for p in self.settings.config.profiles:
            if p.telegram_chat_id_override.strip():
                ids.add(p.telegram_chat_id_override.strip())
        return ids

    def _get_profile(self, profile_id: str) -> ProfileConfig:
        for p in self.settings.config.profiles:
            if p.id == profile_id:
                return p
        return self.settings.config.profiles[0]

    def _api(self, method: str, payload: dict[str, Any], timeout: int = 20) -> dict[str, Any]:
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        resp = requests.post(url, json=payload, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def _send(
        self,
        chat_id: str | int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> bool:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:4090],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            self._api("sendMessage", payload)
            return True
        except Exception as exc:
            logger.error("Ошибка sendMessage: %s", exc)
            return False

    def _answer_callback(self, callback_id: str, text: str, show_alert: bool = False) -> None:
        try:
            self._api(
                "answerCallbackQuery",
                {"callback_query_id": callback_id, "text": text[:190], "show_alert": show_alert},
            )
        except Exception as exc:
            logger.debug("Ошибка answerCallbackQuery: %s", exc)

    def _edit_markup(self, chat_id: str | int, message_id: int, reply_markup: dict[str, Any] | None) -> None:
        try:
            self._api(
                "editMessageReplyMarkup",
                {"chat_id": chat_id, "message_id": message_id, "reply_markup": reply_markup or {"inline_keyboard": []}},
            )
        except Exception as exc:
            logger.debug("Ошибка editMessageReplyMarkup: %s", exc)

    def _is_authorized(self, chat_id: str | int | None) -> bool:
        if not self.allowed_chat_ids:
            return False
        return str(chat_id or "").strip() in self.allowed_chat_ids

    def handle_update(self, update: dict[str, Any]) -> None:
        """Обрабатывает один объект Update из Telegram (команду или нажатие inline-кнопки)."""
        if "callback_query" in update:
            self._handle_callback(update["callback_query"])
        elif "message" in update:
            self._handle_message(update["message"])

    def _handle_message(self, msg: dict[str, Any]) -> None:
        chat_id = (msg.get("chat") or {}).get("id")
        if not self._is_authorized(chat_id):
            logger.warning("Игнорируем сообщение от неавторизованного chat_id=%s", chat_id)
            return

        text = str(msg.get("text") or "").strip()
        if not text.startswith("/"):
            return

        parts = text.split(maxsplit=1)
        cmd = parts[0].split("@")[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/start", "/help"):
            paused = self.db.get_bot_state("paused", "0") == "1"
            self._send(
                chat_id,
                "📡 <b>Universal AI Job Radar v2 — Панель управления</b>\n\n"
                f"Статус рассылки: <b>{'⏸ на паузе' if paused else '▶️ активна'}</b>\n\n"
                "<b>Команды:</b>\n"
                "• /top [N] — показать лучшие новые вакансии с кнопками\n"
                "• /saved — избранные вакансии\n"
                "• /applied — активные отклики и собеседования\n"
                "• /stats — статистика БД, воронка CRM и источники\n"
                "• /run — запустить внеплановый сбор и скоринг\n"
                "• /blacklist — заблокированные компании (/unblock &lt;имя&gt;)\n"
                "• /pause / /resume — пауза или возобновление дайджестов\n\n"
                "💡 Нажатия <b>⭐ / ✅ / 👎</b> автоматически обучают AI-скорер под твой вкус.",
            )
            return

        if cmd == "/stats":
            analytics = self.db.get_analytics()
            st = analytics["stats"]
            stages = analytics["stages"]
            lines = [
                "📊 <b>Статистика AI Job Radar v2</b>",
                f"• Всего в базе: <b>{st['total']}</b> (оценено AI: {st['scored']}, ошибок AI: {st['ai_errors']})",
                f"• Средний балл: <b>{st['avg_score']}</b> | Медиана ЗП: <b>{analytics['median_salary_rub']:,} ₽</b>".replace(",", " "),
                "",
                "<b>Воронка CRM:</b>",
                f"• Новые: {stages['new']} | ⭐ Избранные: {stages['saved']} | ✅ Отклики: {stages['applied']} | 🎙 Собесы: {stages['interview']} | 🏆 Офферы: {stages['offer']}",
            ]
            if analytics["top_skill_gaps"]:
                top_g = ", ".join(f"{g['skill']} ({g['count']})" for g in analytics["top_skill_gaps"][:6])
                lines.append(f"\n🧩 <b>Частые пробелы (skill-gap):</b> {_esc(top_g)}")
            self._send(chat_id, "\n".join(lines))
            return

        if cmd == "/top":
            try:
                count = max(1, min(10, int(arg))) if arg else 5
            except ValueError:
                count = 5
            items = self.db.search_vacancies(stage="new", min_score=50, limit=count)
            if not items:
                self._send(chat_id, "Новых подходящих вакансий (score ≥ 50) пока нет. Попробуй /run.")
                return
            for idx, vac in enumerate(items, start=1):
                card = format_vacancy_card(idx, vac)
                kb = build_vacancy_keyboard(vac.get("id"), str(vac.get("user_stage") or "new"))
                self._send(chat_id, card, reply_markup=kb)
            return

        if cmd == "/saved":
            items = self.db.search_vacancies(stage="saved", limit=10)
            if not items:
                self._send(chat_id, "В избранном пока пусто. Нажми ⭐ под любой карточкой.")
                return
            lines = ["⭐ <b>Избранные вакансии:</b>", ""]
            for i, v in enumerate(items, start=1):
                lines.append(
                    f'{i}. <b>[{v["score"]}]</b> <a href="{_esc(v["url"])}">{_esc(v["title"])}</a> — {_esc(v["company"])} ({_esc(v["salary"])})'
                )
            self._send(chat_id, "\n".join(lines))
            return

        if cmd == "/applied":
            applied = self.db.search_vacancies(stage="applied", limit=10)
            interviews = self.db.search_vacancies(stage="interview", limit=10)
            combined = interviews + applied
            if not combined:
                self._send(chat_id, "Активных откликов пока нет.")
                return
            lines = ["✅ <b>Активные отклики и собеседования:</b>", ""]
            for i, v in enumerate(combined, start=1):
                badge = "🎙 Собес" if v["user_stage"] == "interview" else "✅ Отклик"
                fu = f" | ⏰ {v['follow_up_at']}" if v.get("follow_up_at") else ""
                lines.append(
                    f'{i}. {badge} — <a href="{_esc(v["url"])}">{_esc(v["title"])}</a> ({_esc(v["company"])}){_esc(fu)}'
                )
            self._send(chat_id, "\n".join(lines))
            return

        if cmd == "/blacklist":
            lines = ["🚫 <b>Заблокированные компании:</b>", ""]
            found_any = False
            for prof in self.settings.config.profiles:
                blocked = self.db.get_blocked_companies(prof.id)
                for b in blocked:
                    found_any = True
                    lines.append(f"• [{prof.id}] {_esc(b['company_raw'])} (<code>/unblock {b['company_norm']}</code>)")
            if not found_any:
                self._send(chat_id, "Динамический чёрный список компаний пуст.")
            else:
                self._send(chat_id, "\n".join(lines))
            return

        if cmd == "/unblock":
            if not arg:
                self._send(chat_id, "Использование: <code>/unblock название_компании</code>")
                return
            removed = any(self.db.unblock_company(p.id, arg.lower()) for p in self.settings.config.profiles)
            self._send(chat_id, "✅ Компания удалена из блоклиста." if removed else "Компания не найдена в блоклисте.")
            return

        if cmd == "/pause":
            self.db.set_bot_state("paused", "1")
            self._send(chat_id, "⏸ Авторассылка поставлена на паузу. Для возобновления отправь /resume.")
            return

        if cmd == "/resume":
            self.db.set_bot_state("paused", "0")
            self._send(chat_id, "▶️ Авторассылка возобновлена.")
            return

        if cmd == "/run":
            with self._pipeline_lock:
                if self._running_pipeline:
                    self._send(chat_id, "⏳ Сбор уже выполняется — дождись завершения текущего запуска.")
                    return
                self._running_pipeline = True
            self._send(chat_id, "🚀 Запускаю сбор и AI-скоринг вакансий в фоне...")

            def _bg_run() -> None:
                try:
                    report = run_pipeline(self.settings)
                    st = report.get("db_stats") or {}
                    self._send(
                        chat_id,
                        f"✅ Прогон завершён! Всего в БД: <b>{st.get('total', 0)}</b>, оценено: <b>{st.get('scored', 0)}</b>.",
                    )
                except Exception as exc:
                    logger.error("Ошибка фонового /run: %s", exc)
                    self._send(chat_id, f"❌ Ошибка при выполнении сбора: {_esc(str(exc)[:200])}")
                finally:
                    with self._pipeline_lock:
                        self._running_pipeline = False

            threading.Thread(target=_bg_run, daemon=True).start()

    def _handle_callback(self, cb: dict[str, Any]) -> None:
        cb_id = str(cb.get("id") or "")
        msg = cb.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        message_id = int(msg.get("message_id") or 0)
        if not self._is_authorized(chat_id):
            self._answer_callback(cb_id, "Нет доступа", show_alert=True)
            return

        data = str(cb.get("data") or "")
        parts = data.split(":")
        action = parts[0] if parts else ""

        try:
            if action == "stage" and len(parts) == 3:
                new_stage = parts[1]
                vid = int(parts[2])
                vac = self.db.get_vacancy_by_id(vid)
                if not vac:
                    self._answer_callback(cb_id, "Вакансия не найдена в БД")
                    return
                self.db.update_user_stage(vid, new_stage)
                labels = {
                    "saved": "⭐ Сохранено в избранное (+фидбек для AI)",
                    "applied": "✅ Отмечено как «Откликнулся» (+фидбек для AI)",
                    "hidden": "👎 Скрыто (-фидбек для AI, похожие будут ниже)",
                }
                self._answer_callback(cb_id, labels.get(new_stage, f"Этап: {new_stage}"))
                if message_id:
                    self._edit_markup(chat_id, message_id, build_vacancy_keyboard(vid, new_stage))
                return

            if action == "ban" and len(parts) == 2:
                vid = int(parts[1])
                vac = self.db.get_vacancy_by_id(vid)
                if not vac:
                    self._answer_callback(cb_id, "Вакансия не найдена")
                    return
                ok = self.db.block_company(str(vac["profile_id"]), str(vac["company"]))
                if ok:
                    self._answer_callback(cb_id, f"🚫 Компания «{vac['company']}» добавлена в чёрный список")
                    if message_id:
                        self._edit_markup(chat_id, message_id, build_vacancy_keyboard(vid, "hidden"))
                else:
                    self._answer_callback(cb_id, "У вакансии не указана конкретная компания для блокировки")
                return

            if action == "rewrite" and len(parts) == 2:
                vid = int(parts[1])
                vac = self.db.get_vacancy_by_id(vid)
                if not vac:
                    self._answer_callback(cb_id, "Вакансия не найдена")
                    return
                if not self.router.is_available:
                    self._answer_callback(cb_id, "LLM не настроен (нет API-ключа)", show_alert=True)
                    return
                self._answer_callback(cb_id, "✍️ Генерирую новый вариант письма...")
                profile = self._get_profile(str(vac["profile_id"]))
                new_letter = rewrite_cover_letter(self.router, profile, vac)
                self.db.update_cover_letter(vid, new_letter)
                self._send(
                    chat_id,
                    f"✉️ <b>Обновлённый черновик для «{_esc(vac['title'])}»:</b>\n\n<code>{_esc(new_letter)}</code>",
                )
                return

            if action == "prep" and len(parts) == 2:
                vid = int(parts[1])
                vac = self.db.get_vacancy_by_id(vid)
                if not vac:
                    self._answer_callback(cb_id, "Вакансия не найдена")
                    return
                prep_text = str(vac.get("interview_prep") or "").strip()
                if not prep_text:
                    if not self.router.is_available:
                        self._answer_callback(cb_id, "LLM не настроен (нет API-ключа)", show_alert=True)
                        return
                    self._answer_callback(cb_id, "🎯 Готовлю шпаргалку к собеседованию...")
                    profile = self._get_profile(str(vac["profile_id"]))
                    prep_text = generate_interview_prep(self.router, profile, vac)
                    self.db.update_interview_prep(vid, prep_text)
                else:
                    self._answer_callback(cb_id, "🎯 Отправляю сохранённый план подготовки")
                self._send(
                    chat_id,
                    f"🎯 <b>Подготовка к собеседованию — {_esc(vac['title'])} ({_esc(vac['company'])})</b>\n\n{_esc(prep_text)}",
                )
                return

            self._answer_callback(cb_id, "Неизвестное действие")
        except Exception as exc:
            logger.error("Ошибка обработки callback '%s': %s", data, exc)
            self._answer_callback(cb_id, f"Ошибка: {str(exc)[:100]}", show_alert=True)

    def run_forever(self, poll_timeout: int = 25) -> None:
        """Запускает бесконечный цикл long-polling getUpdates."""
        if not self.token:
            raise RuntimeError("Не задан TELEGRAM_BOT_TOKEN в .env")
        if not self.allowed_chat_ids:
            raise RuntimeError("Не задан TELEGRAM_CHAT_ID в .env")

        offset = int(self.db.get_bot_state("last_update_id", "0") or 0)
        logger.info(
            "Интерактивный Telegram-бот запущен (разрешённые чаты: %s, offset=%d). Ctrl+C для выхода.",
            ", ".join(sorted(self.allowed_chat_ids)),
            offset,
        )
        while True:
            try:
                res = self._api(
                    "getUpdates",
                    {
                        "offset": offset,
                        "timeout": poll_timeout,
                        "allowed_updates": ["message", "callback_query"],
                    },
                    timeout=poll_timeout + 10,
                )
                for upd in res.get("result") or []:
                    upd_id = int(upd.get("update_id") or 0)
                    if upd_id >= offset:
                        offset = upd_id + 1
                        self.db.set_bot_state("last_update_id", str(offset))
                    self.handle_update(upd)
            except KeyboardInterrupt:
                logger.info("Остановка Telegram-бота по Ctrl+C.")
                break
            except Exception as exc:
                logger.warning("Ошибка polling getUpdates: %s. Повтор через 3с...", exc)
                time.sleep(3)
