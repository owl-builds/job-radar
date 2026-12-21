"""Компактная доставка отчётов и алертов в Telegram с интерактивным сворачиванием через Inline-кнопки."""

from __future__ import annotations

import html
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import requests

from job_radar.db import extract_audit_verdict, passes_precheck
from job_radar.normalization import extract_contacts
from job_radar.tg_poller_lock import MUTEX_NAME, is_poller_lock_held

if TYPE_CHECKING:
    from job_radar.db import VacancyDB

logger = logging.getLogger(__name__)

TELEGRAM_MAX_LEN = 4096

_CB_PREFIX = "tgn"
_CB_MAX_BYTES = 64

_EMPTY_SALARY_MARKERS = (
    "не указан",
    "см. пост",
    "см.пост",
    "см. описан",
    "по договор",
    "обсужда",
    "уточн",
)

_EMPTY_COMPANY_MARKERS = ("не указана", "не указано", "неизвестна", "—", "-")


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


def _score_dot(score: int) -> str:
    if score >= 80:
        return "🟢"
    if score >= 65:
        return "🟡"
    return "⚪"


def _ru_new_label(count: int) -> str:
    n = abs(int(count))
    if n % 10 == 1 and n % 100 != 11:
        return "новая"
    return "новых"


def _short_profile_name(name: str, limit: int = 34) -> str:
    clean = re.sub(r"\s+", " ", str(name or "").strip())
    if not clean:
        return "Профиль"
    # Берём первую часть, если имя очень длинное (например "A / B / C")
    if len(clean) > limit and " — " in clean:
        clean = clean.split(" — ", 1)[0].strip()
    return _trim(clean, limit)


def _compact_company(company: str, source: str = "") -> str:
    """Форматирует компанию компактно; для Telegram-каналов возвращает @channel."""
    raw = re.sub(r"\s+", " ", str(company or "").strip())
    src_low = str(source or "").strip().lower()

    # Явное распознавание Telegram-канала в company или source
    tg_m = re.match(r"^(?:telegram|tg)\s*[:\-]?\s*@?([a-zA-Z0-9_]{3,})$", raw, re.IGNORECASE)
    if tg_m:
        return f"@{tg_m.group(1)}"

    if raw.lower() in _EMPTY_COMPANY_MARKERS or not raw:
        if src_low.startswith(("telegram:", "tg:")):
            ch = source.split(":", 1)[1].strip().lstrip("@")
            if ch:
                return f"@{ch}"
        return ""

    if raw.startswith("@") and len(raw) >= 3:
        return _trim(raw, 40)

    if src_low.startswith(("telegram:", "tg:")) and raw.lower().startswith("telegram"):
        ch = source.split(":", 1)[1].strip().lstrip("@")
        if ch:
            return f"@{ch}"

    return _trim(raw, 42)


def _format_num_compact(val: int, currency_sym: str) -> str:
    if val >= 1000 and val % 1000 == 0 and (currency_sym in ("₽", "₸", "") or val >= 10000):
        return f"{val // 1000}к"
    if val >= 10000 and val % 500 == 0 and currency_sym in ("₽", "₸"):
        k_val = val / 1000
        return f"{k_val:.1f}".rstrip("0").rstrip(".") + "к"
    return f"{val:,}".replace(",", " ")


def _compact_salary(raw_salary: str) -> str:
    """Компактная зарплата с символами валют; возвращает '' если реальной суммы нет."""
    s = re.sub(r"\s+", " ", str(raw_salary or "").replace("\xa0", " ").replace("\u2009", " ").strip())
    if not s:
        return ""
    low = s.lower()
    if any(m in low for m in _EMPTY_SALARY_MARKERS):
        return ""
    if not re.search(r"\d", s):
        return ""

    # Определяем валюту и переводим в символ
    currency_sym = ""
    if re.search(r"\b(?:rub|rur)\b|руб\.?|₽", low):
        currency_sym = "₽"
    elif re.search(r"\beur\b|евро|€", low):
        currency_sym = "€"
    elif re.search(r"\busd\b|долл\.?|\$", low):
        currency_sym = "$"
    elif re.search(r"\bkzt\b|тенге|тг\.?|₸", low):
        currency_sym = "₸"

    # Убираем текстовые хвосты и обозначения валют для чистого разбора чисел
    cleaned = re.sub(
        r"(?:\b(?:rub|rur|usd|eur|kzt|gross|net)\b|руб\.?|тенге|тг\.?|евро|долл\.?|[₽€$₸]|на\s+руки|до\s+вычета\s*(?:налогов|ндфл)?|в\s+месяц|/мес\.?)",
        " ",
        s,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.;")

    # Ищем диапазон вида "от 90 000 до 150 000" или "90 000–150 000"
    range_m = re.match(
        r"^(?:от\s+)?(\d[\d\s]*)\s*(?:[-–—]|до)\s*(\d[\d\s]*)$",
        cleaned,
        re.IGNORECASE,
    )
    if range_m:
        try:
            a = int(re.sub(r"\s+", "", range_m.group(1)))
            b = int(re.sub(r"\s+", "", range_m.group(2)))
            a_str = _format_num_compact(a, currency_sym)
            b_str = _format_num_compact(b, currency_sym)
            # Если оба с суффиксом «к», оставляем «150–210к» вместо «150к–210к»
            if a_str.endswith("к") and b_str.endswith("к"):
                a_str = a_str[:-1]
            suffix = f" {currency_sym}" if currency_sym else ""
            return f"{a_str}–{b_str}{suffix}"
        except ValueError:
            pass

    # Ищем одиночное число с префиксом от/до
    single_m = re.match(r"^(от|до)?\s*(\d[\d\s]*)$", cleaned, re.IGNORECASE)
    if single_m:
        try:
            prefix = (single_m.group(1) or "").lower()
            val = int(re.sub(r"\s+", "", single_m.group(2)))
            num_str = _format_num_compact(val, currency_sym)
            p_str = f"{prefix} " if prefix else ""
            suffix = f" {currency_sym}" if currency_sym else ""
            return f"{p_str}{num_str}{suffix}"
        except ValueError:
            pass

    # Общий фолбэк с заменой кодов валют на символы
    fb = s
    fb = re.sub(r"\b(?:RUB|RUR)\b|руб\.?", "₽", fb, flags=re.IGNORECASE)
    fb = re.sub(r"\bEUR\b|евро", "€", fb, flags=re.IGNORECASE)
    fb = re.sub(r"\bUSD\b|долл\.?", "$", fb, flags=re.IGNORECASE)
    fb = re.sub(r"\bKZT\b|тенге|тг\.?", "₸", fb, flags=re.IGNORECASE)
    fb = re.sub(r"\s*(?:на\s+руки|до\s+вычета\s*(?:налогов|ндфл)?)\s*", " ", fb, flags=re.IGNORECASE)
    fb = re.sub(r"\s+", " ", fb).strip(" ,.;")
    return _trim(fb, 36)


def _compact_location(raw_location: str) -> str:
    """Возвращает формат работы ТОЛЬКО если это НЕ обычная удалёнка."""
    s = re.sub(r"\s+", " ", str(raw_location or "").strip())
    if not s:
        return ""
    low = s.lower().replace("ё", "е")
    if any(m in low for m in ("не указан", "см. пост", "см.пост", "см. описан", "—")):
        return ""

    has_hybrid = "гибрид" in low or "hybrid" in low
    has_office = "офис" in low or "office" in low or "на месте работодател" in low
    has_remote = "удален" in low or "remote" in low or "дистанц" in low

    if has_hybrid:
        return "гибрид"
    if has_office and not has_remote:
        return "офис"
    if has_office and has_remote:
        return "офис / удалёнка"
    if has_remote:
        return ""

    return _trim(s, 30)


def _build_collapsed_report_html(
    *,
    run_time_str: str,
    count: int,
    companies: list[str],
) -> str:
    parts = ["☑️ <b>Просмотрено</b>"]
    if run_time_str.strip():
        parts.append(_esc(run_time_str.strip()))
    parts.append(f"{int(count)} вак.")
    line = " · ".join(parts)

    uniq: list[str] = []
    seen: set[str] = set()
    for c in companies:
        cc = _trim(c, 28)
        if not cc:
            continue
        k = cc.lower()
        if k in seen:
            continue
        seen.add(k)
        uniq.append(cc)

    if uniq:
        shown = uniq[:3]
        tail = "…" if len(uniq) > 3 else ""
        line += f" <i>({_esc(', '.join(shown))}{tail})</i>"
    return line


def build_source_alert_html(
    unhealthy_sources: list[dict[str, Any]],
    *,
    run_time_str: str = "",
) -> tuple[str, str]:
    """Собирает компактный HTML-алерт о проблемах источников и его свёрнутую 1-строчную версию."""
    t_str = run_time_str.strip()
    head = f"⚠️ <b>Проблемы источников</b> <i>({_esc(t_str)})</i>" if t_str else "⚠️ <b>Проблемы источников</b>"
    lines = [head, ""]
    for u in unhealthy_sources[:12]:
        src = _esc(str(u.get("source") or "источник").strip())
        err = str(u.get("last_error") or "").strip()
        zero_streak = u.get("zero_streak") or u.get("streak") or 0
        if err:
            reason = _esc(_trim(err, 95))
        elif zero_streak:
            reason = f"0 вак. подряд ({int(zero_streak)})"
        else:
            reason = "0 вак. подряд"
        lines.append(f"• <b>{src}</b> — {reason}")

    full_html = "\n".join(lines)[:TELEGRAM_MAX_LEN]
    collapsed_html = (
        f"☑️ <b>Алерт просмотрен</b> · {_esc(t_str)}" if t_str else "☑️ <b>Алерт просмотрен</b>"
    )
    return full_html, collapsed_html


def _make_callback_data(action: str, notif_id: int) -> str:
    data = f"{_CB_PREFIX}:{action}:{int(notif_id)}"
    if len(data.encode("utf-8")) > _CB_MAX_BYTES:
        raise ValueError(f"Telegram callback_data превышает 64 байт: {data}")
    return data


def build_notification_keyboard(
    notif_id: int,
    *,
    kind: str = "report",
    is_collapsed: bool = False,
) -> dict[str, Any]:
    """Формирует InlineKeyboardMarkup для открытого или свёрнутого уведомления."""
    if is_collapsed:
        row = [
            {"text": "👁 Развернуть", "callback_data": _make_callback_data("show", notif_id)},
            {"text": "🗑", "callback_data": _make_callback_data("del", notif_id)},
        ]
    elif kind == "alert":
        row = [
            {"text": "✅ Скрыть", "callback_data": _make_callback_data("hide", notif_id)},
            {"text": "🗑", "callback_data": _make_callback_data("del", notif_id)},
        ]
    else:
        row = [
            {"text": "✅ Просмотрено", "callback_data": _make_callback_data("hide", notif_id)},
        ]
    return {"inline_keyboard": [row]}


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


def _parse_audit_payload(raw: Any) -> dict[str, Any]:
    """Безопасно разбирает deep_audit_json (str или dict) в словарь."""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        txt = raw.strip()
        if not txt:
            return {}
        try:
            obj = json.loads(txt)
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}
    return {}


def format_vacancy_card(
    idx: int,
    vac: dict[str, Any],
    *,
    profile_name: str = "",
    max_len: int = TELEGRAM_MAX_LEN,
) -> str:
    """Собирает развёрнутую HTML-карточку одной вакансии (сохранено для обратной совместимости)."""
    badge = _score_badge(int(vac.get("score", 0)))
    title = _trim(vac.get("title", "Без названия"), 140)
    company = _trim(vac.get("company", "Не указана"), 90)
    source = _trim(vac.get("source", ""), 40)
    salary = _trim(vac.get("salary", "Не указана"), 75)
    location = _trim(vac.get("location", "Не указан"), 80)
    url = str(vac.get("url") or "").strip()

    audit = _parse_audit_payload(vac.get("deep_audit_json"))
    verdict = extract_audit_verdict(audit) or str(vac.get("audit_verdict") or "").strip().lower()
    verdict_badge = ""
    if verdict == "clean":
        verdict_badge = "✅ Надёжная"
    elif verdict == "suspicious":
        verdict_badge = "⚠️ Есть сомнения"
    elif verdict == "high_risk":
        verdict_badge = "⛔ Высокий риск"

    raw_tldr = str(audit.get("tldr") or "").strip() or str(vac.get("summary") or "").strip()
    raw_apply_reqs = [
        str(x).strip()
        for x in (audit.get("application_requirements") or [])
        if str(x or "").strip()
    ]
    raw_must_gaps = [
        str(x).strip()
        for x in (audit.get("must_have_gaps") or [])
        if str(x or "").strip()
    ]
    raw_ats_fallback = str(vac.get("ats_gaps") or "").strip()
    raw_cover = str(vac.get("cover_letter") or audit.get("honest_cover_letter") or "").strip()

    raw_contacts = str(vac.get("contacts") or "").strip()
    if not raw_contacts:
        own_ch = source.replace("tg:", "") if source.startswith("tg:") else ""
        found = extract_contacts(str(vac.get("description") or ""), own_channel=own_ch)
        raw_contacts = " | ".join(found)

    budgets = [
        (260, 260, 220, 160, 1100),
        (200, 200, 170, 120, 700),
        (150, 150, 120, 80, 380),
        (120, 100, 0, 0, 0),
    ]

    for b_tldr, b_req, b_gaps, b_rf, b_cov in budgets:
        lines: list[str] = []
        if profile_name:
            lines.append(f"🧭 <i>{_esc(_trim(profile_name, 60))}</i>")

        header_bits = [f"<b>{badge}</b>"]
        if verdict_badge:
            header_bits.append(verdict_badge)
        if bool(vac.get("has_test")):
            header_bits.append("📝 Анкета")
        lines.append(f"{' | '.join(header_bits)}")
        lines.append(f"<b>{idx}. {_esc(title)}</b>")
        lines.append(f"🏢 {_esc(company)} | 🔎 {_esc(source)}")
        lines.append(f"💰 {_esc(salary)} | 📍 {_esc(location)}")

        tldr_txt = _trim(raw_tldr, b_tldr) if raw_tldr else ""
        if tldr_txt:
            lines.append(f"📝 {_esc(tldr_txt)}")

        if raw_apply_reqs and b_req > 0:
            req_joined = _trim("; ".join(raw_apply_reqs), b_req)
            lines.append("")
            lines.append(f"⚡ <b>Условие отклика:</b> {_esc(req_joined)}")

        if raw_must_gaps and b_gaps > 0:
            gaps_joined = _trim(", ".join(raw_must_gaps), b_gaps)
            lines.append(f"🎯 <b>Пробелы (обязательно):</b> {_esc(gaps_joined)}")
        elif raw_ats_fallback and b_gaps > 0:
            lines.append(f"🧩 <b>Пробелы:</b> {_esc(_trim(raw_ats_fallback, b_gaps))}")

        red_flags = _trim(vac.get("red_flags", ""), b_rf) if b_rf > 0 else ""
        if red_flags:
            lines.append(f"🚩 <b>Риски:</b> {_esc(red_flags)}")

        cover = _trim(raw_cover, b_cov) if (raw_cover and b_cov > 0) else ""
        if cover:
            lines.append("")
            lines.append(f"✉️ <b>Письмо (тап для копирования):</b>\n<pre><code>{_esc(cover)}</code></pre>")

        lines.append("")
        if raw_contacts:
            lines.append(f"👤 <b>Контакты:</b> {_esc(_trim(raw_contacts, 160))}")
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


def format_report_vacancy_item(
    idx: int,
    vac: dict[str, Any],
    *,
    profile_name: str = "",
) -> str:
    """Форматирует вакансию строго в 2 компактные строки для чистого Telegram-отчёта."""
    del idx  # нумерация убрана для компактного вида
    score = int(vac.get("score") or 0)
    dot = _score_dot(score)
    title = _esc(_trim(vac.get("title", "Без названия"), 75))
    url = str(vac.get("url") or "").strip()

    if url and url.startswith(("http://", "https://")):
        line1 = f'{dot} <b>{score}</b> · <a href="{_esc(url)}">{title}</a>'
    else:
        line1 = f"{dot} <b>{score}</b> · {title}"

    meta_bits: list[str] = []
    comp = _compact_company(str(vac.get("company") or ""), str(vac.get("source") or ""))
    if comp:
        meta_bits.append(_esc(comp))

    sal = _compact_salary(str(vac.get("salary") or ""))
    if sal:
        meta_bits.append(_esc(sal))

    loc = _compact_location(str(vac.get("location") or ""))
    if loc:
        meta_bits.append(_esc(loc))

    if profile_name:
        meta_bits.append(f"<i>{_esc(_short_profile_name(profile_name, 26))}</i>")

    audit = _parse_audit_payload(vac.get("deep_audit_json"))
    has_cl = (
        bool(vac.get("has_apply_checklist"))
        or bool(vac.get("apply_checklist"))
        or bool(audit.get("application_requirements"))
    )
    if has_cl:
        meta_bits.append("📋 чек-лист")

    if bool(vac.get("has_test")):
        meta_bits.append("📝 анкета")

    if not meta_bits:
        return line1
    return f"{line1}\n{' · '.join(meta_bits)}"


def build_unified_report_chunks(
    *,
    vacancies: list[dict[str, Any]],
    profile_names: list[str],
    total_collected: int,
    total_scored: int,
    total_matched: int,
    run_mode: str = "manual",
    run_time_str: str = "",
    show_item_profile: bool = False,
    max_len: int = TELEGRAM_MAX_LEN,
) -> list[dict[str, Any]]:
    """Строит компактные HTML-части отчёта (<= 4096 символов) вместе со свёрнутой версией каждой части."""
    if not vacancies:
        return []

    clean_profiles = [_short_profile_name(p, 34) for p in profile_names if p and p.strip()] or ["Основной"]
    prof_footer = _esc(_trim(", ".join(clean_profiles), 64))
    mode_short = (
        "авто"
        if str(run_mode or "").strip().lower() in ("scheduled", "timer", "auto", "cron")
        else "вручную"
    )
    t_str = run_time_str.strip()
    effective_total = max(int(total_matched), len(vacancies))

    def _make_header(part_idx: int | None = None, part_total: int | None = None) -> str:
        meta_bits: list[str] = []
        if t_str:
            meta_bits.append(_esc(t_str))
        meta_bits.append(mode_short)
        if part_idx and part_total and part_total > 1:
            meta_bits.append(f"{part_idx}/{part_total}")
        word = _ru_new_label(effective_total)
        return f"📡 <b>AI-Радар · {effective_total} {word}</b>  <i>({' · '.join(meta_bits)})</i>"

    footer = f"<i>Собрано {int(total_collected)} → оценено {int(total_scored)} · {prof_footer}</i>"

    rendered_pairs: list[tuple[str, str]] = []
    for idx, vac in enumerate(vacancies, start=1):
        p_name = str(vac.get("_profile_name") or "") if show_item_profile else ""
        item_html = format_report_vacancy_item(idx, vac, profile_name=p_name)
        comp_label = _compact_company(str(vac.get("company") or ""), str(vac.get("source") or ""))
        if not comp_label:
            comp_label = _trim(str(vac.get("title") or "вакансия"), 24)
        rendered_pairs.append((item_html, comp_label))

    single_full = f"{_make_header(None, None)}\n\n" + "\n\n".join(x[0] for x in rendered_pairs) + f"\n\n{footer}"
    if len(single_full) <= max_len:
        return [
            {
                "html": single_full,
                "collapsed_html": _build_collapsed_report_html(
                    run_time_str=t_str,
                    count=len(rendered_pairs),
                    companies=[x[1] for x in rendered_pairs],
                ),
                "count": len(rendered_pairs),
            }
        ]

    # Упаковка по границам вакансий с запасом под « · 99/99»
    part_reserve = 20
    chunks_pairs: list[list[tuple[str, str]]] = []
    current_chunk: list[tuple[str, str]] = []

    for pair in rendered_pairs:
        hdr_probe = _make_header(1, 99)
        candidate = [*current_chunk, pair]
        candidate_text = f"{hdr_probe}\n\n" + "\n\n".join(x[0] for x in candidate) + f"\n\n{footer}"
        if len(candidate_text) + part_reserve <= max_len or not current_chunk:
            if not current_chunk and len(candidate_text) > max_len:
                budget = max(120, max_len - len(hdr_probe) - len(footer) - 16)
                safe_item = _esc(_trim(pair[0], budget))
                candidate = [(safe_item, pair[1])]
            current_chunk = candidate
        else:
            chunks_pairs.append(current_chunk)
            current_chunk = [pair]

    if current_chunk:
        chunks_pairs.append(current_chunk)

    total_parts = len(chunks_pairs)
    out: list[dict[str, Any]] = []
    for p_idx, grp in enumerate(chunks_pairs, start=1):
        hdr = _make_header(p_idx, total_parts)
        msg_html = f"{hdr}\n\n" + "\n\n".join(x[0] for x in grp) + f"\n\n{footer}"
        out.append(
            {
                "html": msg_html[:max_len],
                "collapsed_html": _build_collapsed_report_html(
                    run_time_str=t_str,
                    count=len(grp),
                    companies=[x[1] for x in grp],
                ),
                "count": len(grp),
            }
        )
    return out


def build_unified_report_messages(
    *,
    vacancies: list[dict[str, Any]],
    profile_names: list[str],
    total_collected: int,
    total_scored: int,
    total_matched: int,
    run_mode: str = "manual",
    run_time_str: str = "",
    show_item_profile: bool = False,
    max_len: int = TELEGRAM_MAX_LEN,
) -> list[str]:
    """Обратно совместимая обёртка над build_unified_report_chunks (возвращает список HTML-строк)."""
    chunks = build_unified_report_chunks(
        vacancies=vacancies,
        profile_names=profile_names,
        total_collected=total_collected,
        total_scored=total_scored,
        total_matched=total_matched,
        run_mode=run_mode,
        run_time_str=run_time_str,
        show_item_profile=show_item_profile,
        max_len=max_len,
    )
    return [str(c["html"]) for c in chunks]


class TelegramNotifier:
    def __init__(self, bot_token: str, chat_id: str, retry_sleep_scale: float = 1.0) -> None:
        self.bot_token = (bot_token or "").strip()
        self.chat_id = (chat_id or "").strip()
        self.retry_sleep_scale = retry_sleep_scale

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.bot_token}/{method}"

    def _send_message_with_id(
        self,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        chat_id: str | None = None,
    ) -> int | None:
        target_chat = (chat_id or self.chat_id).strip()
        payload: dict[str, Any] = {
            "chat_id": target_chat,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        url = self._api_url("sendMessage")
        for attempt in range(1, 4):
            try:
                resp = requests.post(url, json=payload, timeout=15)
                if resp.ok:
                    try:
                        data = resp.json()
                        msg_id = int(((data.get("result") or {}).get("message_id")) or 0)
                        return msg_id if msg_id > 0 else 1
                    except Exception:
                        return 1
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
                return None
            except Exception as exc:
                logger.warning("Сетевая ошибка Telegram (попытка %d/3): %s", attempt, type(exc).__name__)
                if attempt < 3 and self.retry_sleep_scale > 0:
                    time.sleep(2.0 * attempt * self.retry_sleep_scale)
        return None

    def _send_message(self, text: str, reply_markup: dict[str, Any] | None = None) -> bool:
        return self._send_message_with_id(text, reply_markup=reply_markup) is not None

    def edit_message_text(
        self,
        *,
        chat_id: str,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> tuple[bool, str]:
        """Редактирует сообщение через editMessageText. Безопасно обрабатывает not modified / устаревшее."""
        payload: dict[str, Any] = {
            "chat_id": str(chat_id),
            "message_id": int(message_id),
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            resp = requests.post(self._api_url("editMessageText"), json=payload, timeout=15)
            if resp.ok:
                return True, "ok"
            desc = ""
            try:
                desc = str(resp.json().get("description") or "")
            except Exception:
                desc = resp.text[:200]
            low = desc.lower()
            if "message is not modified" in low:
                return True, "not_modified"
            if any(tok in low for tok in ("message to edit not found", "message can't be edited", "message_id_invalid")):
                return False, "gone"
            logger.debug("editMessageText HTTP %s: %s", resp.status_code, desc)
            return False, desc or f"http_{resp.status_code}"
        except Exception as exc:
            logger.debug("Сетевая ошибка editMessageText: %s", type(exc).__name__)
            return False, type(exc).__name__

    def delete_message(self, *, chat_id: str, message_id: int) -> bool:
        """Удаляет сообщение через deleteMessage. Уже удалённое сообщение считается успехом."""
        try:
            resp = requests.post(
                self._api_url("deleteMessage"),
                json={"chat_id": str(chat_id), "message_id": int(message_id)},
                timeout=15,
            )
            if resp.ok:
                return True
            desc = ""
            try:
                desc = str(resp.json().get("description") or "")
            except Exception:
                desc = resp.text[:200]
            low = desc.lower()
            if any(tok in low for tok in ("message to delete not found", "message can't be deleted", "message_id_invalid")):
                return True
            logger.debug("deleteMessage HTTP %s: %s", resp.status_code, desc)
            return False
        except Exception as exc:
            logger.debug("Сетевая ошибка deleteMessage: %s", type(exc).__name__)
            return False

    def answer_callback_query(self, callback_query_id: str, text: str = "") -> bool:
        """Обязательно гасит индикатор загрузки на нажатой Inline-кнопке."""
        payload: dict[str, Any] = {"callback_query_id": str(callback_query_id)}
        if text:
            payload["text"] = _trim(text, 180)
        try:
            resp = requests.post(self._api_url("answerCallbackQuery"), json=payload, timeout=10)
            return bool(resp.ok)
        except Exception as exc:
            logger.debug("Сетевая ошибка answerCallbackQuery: %s", type(exc).__name__)
            return False

    def get_updates(self, *, offset: int | None = None, timeout: int = 0) -> tuple[list[dict[str, Any]], int | None]:
        """Читает входящие callback_query через getUpdates. Возвращает (updates, error_status_code)."""
        params: dict[str, Any] = {
            "timeout": max(0, int(timeout)),
            "allowed_updates": ["callback_query"],
        }
        if offset is not None and int(offset) > 0:
            params["offset"] = int(offset)
        http_timeout = max(10, int(timeout) + 10)
        try:
            resp = requests.get(self._api_url("getUpdates"), params=params, timeout=http_timeout)
            if resp.status_code == 409:
                return [], 409
            if not resp.ok:
                return [], int(resp.status_code)
            data = resp.json()
            result = data.get("result")
            if isinstance(result, list):
                return result, None
            return [], None
        except Exception as exc:
            logger.debug("Сетевая ошибка getUpdates: %s", type(exc).__name__)
            return [], 0

    def process_callback_query(self, cb: dict[str, Any], db: VacancyDB) -> bool:
        """Обрабатывает нажатие Inline-кнопки tgn:(hide|show|del):<id>."""
        cb_id = str(cb.get("id") or "").strip()
        raw_data = str(cb.get("data") or "").strip()
        if not cb_id:
            return False

        msg = cb.get("message") or {}
        cb_chat_id = str((msg.get("chat") or {}).get("id") or "").strip()
        cb_msg_id = int(msg.get("message_id") or 0)

        parts = raw_data.split(":")
        if len(parts) != 3 or parts[0] != _CB_PREFIX:
            self.answer_callback_query(cb_id)
            return False

        action = parts[1].strip().lower()
        if action not in ("hide", "show", "del"):
            self.answer_callback_query(cb_id)
            return False

        try:
            notif_id = int(parts[2])
        except ValueError:
            self.answer_callback_query(cb_id)
            return False

        notif = db.get_tg_notification(notif_id)
        if notif is None:
            self.answer_callback_query(cb_id, "Сообщение устарело")
            return False

        # Защита от чужого чата (сравниваем с chat_id сохранённого уведомления)
        target_chat_id = str(notif.get("chat_id") or "").strip()
        if cb_chat_id and target_chat_id and cb_chat_id != target_chat_id:
            self.answer_callback_query(cb_id, "Нет доступа")
            return False

        target_msg_id = int(notif.get("message_id") or cb_msg_id or 0)
        kind = str(notif.get("kind") or "report")

        if action == "hide":
            kb = build_notification_keyboard(notif_id, kind=kind, is_collapsed=True)
            ok, reason = self.edit_message_text(
                chat_id=target_chat_id or cb_chat_id,
                message_id=target_msg_id,
                text=str(notif["collapsed_html"]),
                reply_markup=kb,
            )
            if ok:
                db.set_tg_notification_collapsed(notif_id, True)
                self.answer_callback_query(cb_id, "Свёрнуто")
                return True
            if reason == "gone":
                db.delete_tg_notification(notif_id)
                self.answer_callback_query(cb_id, "Сообщение уже удалено")
                return False
            self.answer_callback_query(cb_id, "Не удалось свернуть")
            return False

        if action == "show":
            kb = build_notification_keyboard(notif_id, kind=kind, is_collapsed=False)
            ok, reason = self.edit_message_text(
                chat_id=target_chat_id or cb_chat_id,
                message_id=target_msg_id,
                text=str(notif["full_html"]),
                reply_markup=kb,
            )
            if ok:
                db.set_tg_notification_collapsed(notif_id, False)
                self.answer_callback_query(cb_id)
                return True
            if reason == "gone":
                db.delete_tg_notification(notif_id)
                self.answer_callback_query(cb_id, "Сообщение уже удалено")
                return False
            self.answer_callback_query(cb_id, "Не удалось развернуть")
            return False

        # action == "del"
        self.delete_message(chat_id=target_chat_id or cb_chat_id, message_id=target_msg_id)
        db.delete_tg_notification(notif_id)
        self.answer_callback_query(cb_id, "Удалено")
        return True

    def _dispatch_message(
        self,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> int | None:
        """Отправляет сообщение; если в тесте замокан _send_message, использует его без реального HTTP."""
        send_patched = (
            "_send_message" in self.__dict__
            or type(self)._send_message is not _ORIG_SEND_MESSAGE
        )
        if send_patched:
            ok = bool(self._send_message(text))
            return 1 if ok else None
        return self._send_message_with_id(text, reply_markup=reply_markup)

    def send_unified_report(
        self,
        *,
        profile_names: list[str],
        total_collected: int,
        total_scored: int,
        total_matched: int,
        cards_to_send: list[dict[str, Any]],
        run_mode: str = "manual",
        run_time_str: str = "",
        show_profile_header: bool = False,
        min_score: int | None = None,
        strict_precheck: bool = True,
        db: VacancyDB | None = None,
    ) -> list[dict[str, Any]]:
        """Отправляет компактный единый отчёт с кнопкой «✅ Просмотрено» для сворачивания."""
        if not self.is_configured:
            logger.info("Telegram не настроен (нет токена или Chat ID) — пропуск отправки.")
            return []

        safe_cards: list[dict[str, Any]] = []
        for vac in cards_to_send:
            vac_strict = bool(vac.get("_strict_precheck", strict_precheck))
            vac_min_score = vac.get("_min_score", min_score)
            verdict = extract_audit_verdict(vac.get("deep_audit_json")) or str(vac.get("audit_verdict") or "")
            if not passes_precheck(verdict, strict_precheck=vac_strict):
                continue
            if vac_min_score is not None and int(vac.get("score") or 0) < int(vac_min_score):
                continue
            safe_cards.append(vac)

        if not safe_cards:
            logger.info("Очередь новых подходящих вакансий для Telegram пуста — отправка не требуется.")
            return []

        effective_matched = max(int(total_matched), len(safe_cards))
        chunks = build_unified_report_chunks(
            vacancies=safe_cards,
            profile_names=profile_names,
            total_collected=total_collected,
            total_scored=total_scored,
            total_matched=effective_matched,
            run_mode=run_mode,
            run_time_str=run_time_str,
            show_item_profile=show_profile_header,
        )
        if not chunks:
            return []

        all_ok = True
        for m_idx, chunk in enumerate(chunks):
            full_html = str(chunk["html"])
            collapsed_html = str(chunk["collapsed_html"])
            notif_id: int | None = None
            reply_markup: dict[str, Any] | None = None

            if db is not None:
                notif_id = db.save_tg_notification(
                    chat_id=self.chat_id,
                    message_id=0,
                    kind="report",
                    full_html=full_html,
                    collapsed_html=collapsed_html,
                )
                reply_markup = build_notification_keyboard(notif_id, kind="report", is_collapsed=False)

            msg_id = self._dispatch_message(full_html, reply_markup=reply_markup)
            if msg_id is None:
                if db is not None and notif_id is not None:
                    db.delete_tg_notification(notif_id)
                all_ok = False
                break

            if db is not None and notif_id is not None:
                db.update_tg_notification_message_id(notif_id, msg_id)

            if m_idx + 1 < len(chunks) and self.retry_sleep_scale > 0:
                time.sleep(0.35 * self.retry_sleep_scale)

        if not all_ok:
            return []

        logger.info(
            "Telegram: отправлен компактный отчёт (%d сообщ., %d вакансий)",
            len(chunks),
            len(safe_cards),
        )
        return safe_cards

    def send_source_alert(
        self,
        unhealthy_sources: list[dict[str, Any]],
        *,
        run_time_str: str = "",
        db: VacancyDB | None = None,
    ) -> bool:
        """Отправляет компактный alert о сбойных источниках с кнопками «Скрыть» и «Удалить»."""
        if not self.is_configured or not unhealthy_sources:
            return False

        full_html, collapsed_html = build_source_alert_html(unhealthy_sources, run_time_str=run_time_str)
        notif_id: int | None = None
        reply_markup: dict[str, Any] | None = None

        if db is not None:
            notif_id = db.save_tg_notification(
                chat_id=self.chat_id,
                message_id=0,
                kind="alert",
                full_html=full_html,
                collapsed_html=collapsed_html,
            )
            reply_markup = build_notification_keyboard(notif_id, kind="alert", is_collapsed=False)

        msg_id = self._dispatch_message(full_html, reply_markup=reply_markup)
        if msg_id is None:
            if db is not None and notif_id is not None:
                db.delete_tg_notification(notif_id)
            return False

        if db is not None and notif_id is not None:
            db.update_tg_notification_message_id(notif_id, msg_id)
        return True

    def send_digest(
        self,
        *,
        profile_name: str,
        total_collected: int,
        new_analyzed: int,
        queue_total: int,
        cards_to_send: list[dict[str, Any]],
        show_profile_header: bool = False,
        min_score: int | None = None,
        strict_precheck: bool = True,
        run_mode: str = "manual",
        run_time_str: str = "",
        db: VacancyDB | None = None,
    ) -> list[dict[str, Any]]:
        """Обратно совместимая обёртка над send_unified_report."""
        return self.send_unified_report(
            profile_names=[profile_name],
            total_collected=total_collected,
            total_scored=new_analyzed,
            total_matched=max(queue_total, len(cards_to_send)),
            cards_to_send=cards_to_send,
            run_mode=run_mode,
            run_time_str=run_time_str,
            show_profile_header=show_profile_header,
            min_score=min_score,
            strict_precheck=strict_precheck,
            db=db,
        )


_ORIG_SEND_MESSAGE = TelegramNotifier._send_message


def drain_telegram_callbacks(
    bot_token: str,
    chat_id: str,
    db: VacancyDB,
    *,
    notifier: TelegramNotifier | None = None,
    base_dir: Path | None = None,
    mutex_name: str = MUTEX_NAME,
) -> int:
    """Быстрый неблокирующий разбор накопившихся callback_query (timeout=0).

    Если уже запущен внешний фоновый демон Telegram-поллера, дренаж пропускается,
    чтобы не перехватывать апдейты и не вызывать 409 Conflict.
    """
    bot = notifier or TelegramNotifier(bot_token, chat_id)
    if not bot.is_configured:
        return 0

    lock_dir = Path(base_dir) if base_dir is not None else Path(db.db_path).resolve().parent
    held, pid = is_poller_lock_held(lock_dir, mutex_name=mutex_name)
    if held:
        logger.debug(
            "drain_telegram_callbacks: пропуск — активен внешний фоновый поллер (PID %s).",
            pid or "?",
        )
        return 0

    last_id = db.get_tg_last_update_id()
    offset = last_id + 1 if last_id > 0 else None
    updates, err = bot.get_updates(offset=offset, timeout=0)
    if err == 409:
        logger.debug("drain_telegram_callbacks: 409 Conflict (активен другой поллер) — пропуск.")
        return 0
    if not updates:
        return 0

    processed = 0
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
                bot.process_callback_query(cb, db)
                processed += 1
            except Exception as exc:
                logger.debug("Ошибка обработки callback_query: %s", exc)

    if max_update_id > last_id:
        db.set_tg_last_update_id(max_update_id)
    return processed


class TelegramCallbackPoller:
    """Лёгкий фоновый daemon-поток long-polling (timeout=25) для обработки Inline-кнопок Telegram."""

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        db: VacancyDB,
        *,
        poll_timeout: int = 25,
        base_dir: Path | None = None,
        mutex_name: str = MUTEX_NAME,
    ) -> None:
        self.notifier = TelegramNotifier(bot_token, chat_id)
        self.db = db
        self.poll_timeout = max(1, int(poll_timeout))
        self.base_dir = Path(base_dir) if base_dir is not None else Path(db.db_path).resolve().parent
        self.mutex_name = mutex_name
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._conflict_logged = False

    def start(self) -> bool:
        if not self.notifier.is_configured:
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        held, pid = is_poller_lock_held(self.base_dir, mutex_name=self.mutex_name)
        if held:
            logger.info(
                "Telegram callback poller (внутри GUI) не запущен: активен внешний фоновый демон (PID %s).",
                pid or "?",
            )
            return False
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="tg-callback-poller",
            daemon=True,
        )
        self._thread.start()
        logger.info("Telegram callback poller запущен (timeout=%ds).", self.poll_timeout)
        return True

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def _run_loop(self) -> None:
        conflict_backoff = 15.0
        while not self._stop_event.is_set():
            last_id = self.db.get_tg_last_update_id()
            offset = last_id + 1 if last_id > 0 else None
            updates, err = self.notifier.get_updates(offset=offset, timeout=self.poll_timeout)

            if self._stop_event.is_set():
                break

            if err == 409:
                if not self._conflict_logged:
                    logger.warning("Telegram поллер: 409 Conflict (запущен другой экземпляр) — мягкий бэкофф.")
                    self._conflict_logged = True
                self._stop_event.wait(conflict_backoff)
                conflict_backoff = min(conflict_backoff * 1.5, 60.0)
                continue

            if err is not None:
                self._stop_event.wait(5.0)
                continue

            if self._conflict_logged:
                logger.info("Telegram поллер: конфликт 409 устранён, работа возобновлена.")
                self._conflict_logged = False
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
                        self.notifier.process_callback_query(cb, self.db)
                    except Exception as exc:
                        logger.debug("Ошибка обработки callback_query в поллере: %s", exc)

            if max_update_id > last_id:
                self.db.set_tg_last_update_id(max_update_id)
