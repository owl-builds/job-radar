"""Сборщик вакансий из открытых Telegram-каналов (t.me/s/) с сохранением встроенных ссылок."""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from bs4 import BeautifulSoup, Tag

from job_radar.config_schema import DEFAULT_TELEGRAM_MARKERS
from job_radar.normalization import (
    compile_keyword_patterns,
    is_too_old,
    matches_keywords,
    normalize_text,
    parse_salary_range,
)
from job_radar.sources.base import BaseSource, SourceContext, Vacancy
from job_radar.sources.registry import register_source

logger = logging.getLogger(__name__)

# Анти-маркеры чужих резюме соискателей (отсекаются до AI)
CANDIDATE_RESUME_MARKERS = (
    "#резюме",
    "#ищуработу",
    "#ищу_работу",
    "#cv",
    "ищу работу",
    "ищу проект",
    "меня зовут ",
    "мое портфолио",
    "мое резюме",
    "открыт к предложениям",
    "открыта к предложениям",
    "рассмотрю предложения",
    "готов к работе",
    "looking for a job",
    "open to work",
)


_TG_HASHTAG_RE = re.compile(r"(?<!\w)#[A-Za-zА-Яа-яЁё0-9_+-]+")
_TG_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_TG_STRIP_CHARS = " \t•-–—#*🔥⚡🚀💼📌📍✅☑️✔️🟢🟡🔴🟣🔵💎🎯👉➡️▪️▫"

_EXPLICIT_COMPANY_RE = re.compile(
    r"^(?:компания|company|работодатель|employer|проект|команда)\s*[:—\-]\s*(.+)$",
    re.IGNORECASE,
)
_EXPLICIT_TITLE_RE = re.compile(
    r"^(?:вакансия|позиция|должность|роль|position|role|vacancy)\s*[:—\-]\s*(.+)$",
    re.IGNORECASE,
)
_META_SKIP_LINE_RE = re.compile(
    r"^(?:"
    r"полная\s+занятость|частичная\s+занятость|проектная\s+работа|стажировка"
    r"|формат(?:\s+работы)?\s*[:—\-]|график(?:\s+работы)?\s*[:—\-]|занятость\s*[:—\-]"
    r"|удаленн\w*|удалённ\w*|remote|гибрид\w*|офис\w*"
    r"|локация\s*[:—\-]|город\s*[:—\-]|опыт(?:\s+работы)?\s*[:—\-]|требуемый\s+опыт\s*[:—\-]"
    r"|зарплат\w*\s*[:—\-]|вилк\w*\s*[:—\-]|зп\s*[:—\-]|з/п\s*[:—\-]|оклад\s*[:—\-]|доход\s*[:—\-]"
    r"|контакт\w*\s*[:—\-]|отклик\w*\s*[:—\-]|ссылки\s+из\s+поста\s*[:—\-]"
    r"|чем\s+предстоит\s+заниматься|описание\s+вакансии|требования|обязанности|условия"
    r"|вакансия\s*$"
    r")",
    re.IGNORECASE,
)
_ROLE_HINT_RE = re.compile(
    r"(?:"
    r"разработчик|программист|инженер|developer|engineer|аналитик|analyst|менеджер|manager"
    r"|дизайнер|designer|тестировщик|\bqa\b|\baqa\b|devops|\bsre\b|backend|frontend|fullstack|full[\s-]?stack"
    r"|бэкенд|фронтенд|python|django|fastapi|flask|golang|go[\s-]+(?:dev|eng|разраб|программ|бэк)|java|node\.?js|react|vue|typescript|\bphp\b"
    r"|\bios\b|android|\bml\b|\bai\b|\bllm\b|data\s+scientist|data\s+engineer|архитектор|architect"
    r"|специалист|администратор|lead|лид|product|project|scrum|ассистент|стажер|стажёр|intern"
    r"|junior|middle|senior|builder|автоматизац\w*|парсер\w*|бот\w*"
    r")",
    re.IGNORECASE,
)
_SALARY_LINE_RE = re.compile(r"(?:[₽€$₸]|\b(?:rub|usd|eur|kzt|руб|тыс)\b|\d+\s*[kк]\b)", re.IGNORECASE)


def _clean_tg_line(line: str) -> str:
    """Очищает строку Telegram-поста от URL, хэштегов и декоративных символов."""
    no_url = _TG_URL_RE.sub(" ", line or "")
    no_tags = _TG_HASHTAG_RE.sub(" ", no_url)
    cleaned = re.sub(r"\s+", " ", no_tags).strip(_TG_STRIP_CHARS)
    return cleaned


def _is_plausible_company_line(line: str) -> bool:
    """Проверяет, похожа ли короткая строка в шапке поста на название компании (как 'Traffic Light')."""
    if not line or len(line) < 2 or len(line) > 52:
        return False
    if line.startswith(("@", "-", "•", "—")):
        return False
    if len(line.split()) > 6:
        return False
    if line.endswith((".", "!", "?", ":")):
        return False
    if _ROLE_HINT_RE.search(line) or _SALARY_LINE_RE.search(line) or _META_SKIP_LINE_RE.search(line):
        return False
    low = normalize_text(line)
    if low in ("ищем", "требуется", "приглашаем", "мы", "открыта", "нужен", "нужна", "вакансия", "дайджест") or low.startswith(
        ("ищем ", "требуется ", "приглашаем ", "мы ", "открыта ", "нужен ", "нужна ", "«")
    ):
        return False
    return bool(re.search(r"[A-Za-zА-Яа-яЁё]{2,}", line))


def extract_telegram_title_and_company(text: str, channel: str = "") -> tuple[str, str]:
    """Извлекает заголовок роли и название компании из Telegram-поста, игнорируя строки из хэштегов."""
    fallback_company = f"Telegram @{channel}" if channel else "Telegram"
    explicit_title = ""
    explicit_company = ""
    content_lines: list[str] = []

    for raw_line in (text or "").splitlines()[:20]:
        raw_stripped = raw_line.strip()
        if not raw_stripped:
            continue
        # Пропускаем строки, состоящие только из хэштегов, эмодзи и пунктуации
        clean = _clean_tg_line(raw_stripped)
        if len(re.findall(r"[A-Za-zА-Яа-яЁё0-9]", clean)) < 2:
            continue

        m_comp = _EXPLICIT_COMPANY_RE.match(clean)
        if m_comp and not explicit_company:
            cand_c = m_comp.group(1).strip(_TG_STRIP_CHARS + "\"'«»")
            if 2 <= len(cand_c) <= 80:
                explicit_company = cand_c[:80]
            continue

        m_title = _EXPLICIT_TITLE_RE.match(clean)
        if m_title and not explicit_title:
            cand_t = m_title.group(1).strip(_TG_STRIP_CHARS + "\"'«»")
            if len(cand_t) >= 4:
                explicit_title = cand_t[:120]
            continue

        if _META_SKIP_LINE_RE.search(clean) or _SALARY_LINE_RE.search(clean):
            continue
        if clean.startswith("@") and len(clean.split()) == 1:
            continue

        content_lines.append(clean)

    title = explicit_title
    company = explicit_company

    if not title and content_lines:
        # Типичный формат Хабр Карьеры / репостов: строка 0 — компания (Traffic Light), строка 1 — роль (Backend-разработчик)
        if len(content_lines) >= 2 and _is_plausible_company_line(content_lines[0]) and _ROLE_HINT_RE.search(content_lines[1]):
            if not company:
                company = content_lines[0][:80]
            title = content_lines[1][:120]
        else:
            # Ищем первую строку с маркером роли среди первых 6 содержательных строк
            role_idx: int | None = None
            for idx, ln in enumerate(content_lines[:6]):
                if _ROLE_HINT_RE.search(ln) and len(ln) >= 4:
                    role_idx = idx
                    break
            if role_idx is not None:
                title = content_lines[role_idx][:120]
                if not company and role_idx > 0 and _is_plausible_company_line(content_lines[role_idx - 1]):
                    company = content_lines[role_idx - 1][:80]
            else:
                for ln in content_lines:
                    if len(ln) >= 4:
                        title = ln[:120]
                        break

    if not title:
        title = "Вакансия из Telegram"
    if not company:
        company = fallback_company
    return title, company


def _extract_title(text: str) -> str:
    """Берёт содержательную строку названия роли из поста, пропуская хэштеги."""
    title, _ = extract_telegram_title_and_company(text)
    return title


def _extract_text_with_links(text_el: Tag) -> str:
    """Извлекает текст поста, сохраняя встроенные гиперссылки (<a href=...>), которых нет в тексте."""
    raw_text = text_el.get_text(separator="\n", strip=True)
    extra_links: list[str] = []
    seen_links: set[str] = set()
    for a in text_el.find_all("a", href=True):
        href = str(a.get("href") or "").strip()
        if not href or href.startswith(("?", "#")):
            continue
        if href in raw_text or href in seen_links:
            continue
        if "t.me/s/" in href:
            continue
        seen_links.add(href)
        extra_links.append(href)
    if extra_links:
        raw_text += "\nСсылки из поста: " + " | ".join(extra_links[:6])
    return raw_text


def parse_telegram_channel_html(
    channel: str,
    html_text: str,
    compiled_keywords: tuple[list[re.Pattern[str]], list[str]],
    job_markers: tuple[str, ...],
    max_per_channel: int = 8,
    max_age_days: int = 14,
    currency_rates: dict[str, float] | None = None,
) -> list[Vacancy]:
    """Чистая функция разбора HTML t.me/s/<channel> (удобна для юнит-тестов)."""
    soup = BeautifulSoup(html_text, "html.parser")
    wraps = soup.select(".tgme_widget_message_wrap")
    found: list[Vacancy] = []

    for wrap in reversed(wraps):
        if len(found) >= max_per_channel:
            break
        msg_el = wrap.select_one(".tgme_widget_message")
        text_el = wrap.select_one(".tgme_widget_message_text")
        if not msg_el or not text_el:
            continue

        post_id = str(msg_el.get("data-post") or "").strip()
        if not post_id:
            continue

        time_el = wrap.select_one("time")
        published_at = str(time_el.get("datetime") or "") if time_el else ""
        if is_too_old(published_at, max_age_days):
            continue

        raw_text = _extract_text_with_links(text_el)
        if len(raw_text) < 40:
            continue

        low = normalize_text(raw_text)
        if any(rm in low for rm in CANDIDATE_RESUME_MARKERS):
            continue
        if job_markers and not any(marker in low for marker in job_markers):
            continue
        if not matches_keywords(raw_text, compiled_keywords):
            continue

        parsed_sal = parse_salary_range(raw_text, rates=currency_rates, require_salary_context=True)
        post_url = f"https://t.me/{post_id}"
        title, company = extract_telegram_title_and_company(raw_text, channel)

        found.append(
            Vacancy(
                source=f"tg:@{channel}",
                external_id=post_id.replace("/", "_"),
                title=title,
                company=company,
                url=post_url,
                salary=parsed_sal.display if (parsed_sal.min_rub or parsed_sal.max_rub) else "См. пост",
                salary_min_norm=parsed_sal.min_rub,
                salary_max_norm=parsed_sal.max_rub,
                salary_currency=parsed_sal.currency,
                location="Удалённо / см. пост",
                published_at=published_at,
                description=raw_text[:12000],
                hydrated=True,
            )
        )
    return found


@register_source("telegram")
class TelegramChannelsSource(BaseSource):
    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        channels = ctx.profile.sources.telegram_channels
        if not channels:
            return [], []

        search = ctx.profile.search
        keywords = search.tg_keywords or search.queries
        compiled = compile_keyword_patterns(keywords)
        markers_raw = ctx.profile.sources.telegram_job_markers or DEFAULT_TELEGRAM_MARKERS
        markers = tuple(normalize_text(m) for m in markers_raw if m)
        max_per_ch = ctx.profile.sources.telegram_max_per_channel
        max_items = max(search.max_per_source * 3, 120)

        results: list[Vacancy] = []
        errors: list[str] = []

        def _fetch_one(ch: str) -> list[Vacancy]:
            resp = ctx.client.get(f"https://t.me/s/{ch}", browser=True, respect_rate_limit=False)
            resp.raise_for_status()
            return parse_telegram_channel_html(
                channel=ch,
                html_text=resp.text,
                compiled_keywords=compiled,
                job_markers=markers,
                max_per_channel=max_per_ch,
                max_age_days=search.max_age_days,
                currency_rates=ctx.currency_rates,
            )

        workers = min(8, max(1, len(channels)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_fetch_one, ch): ch for ch in channels}
            for fut in as_completed(futures):
                ch = futures[fut]
                try:
                    results.extend(fut.result())
                except Exception as exc:
                    errors.append(f"@{ch}: {exc}")
                    logger.debug("Telegram @%s ошибка: %s", ch, exc)

        results = results[:max_items]
        logger.info("Telegram-каналы (%d шт.): собрано %d вакансий", len(channels), len(results))
        return results, errors
