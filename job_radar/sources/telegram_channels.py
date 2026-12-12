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


def _extract_title(text: str) -> str:
    """Берёт первую содержательную строку поста как заголовок вакансии."""
    for line in text.splitlines():
        clean = re.sub(r"\s+", " ", line).strip(" •-—#*🔥⚡🚀💼📌📍✅🟢🟡")
        if len(clean) >= 6:
            return clean[:120]
    return text[:100].strip() or "Вакансия из Telegram"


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

        parsed_sal = parse_salary_range(raw_text, rates=currency_rates)
        post_url = f"https://t.me/{post_id}"

        found.append(
            Vacancy(
                source=f"tg:@{channel}",
                external_id=post_id.replace("/", "_"),
                title=_extract_title(raw_text),
                company=f"Telegram @{channel}",
                url=post_url,
                salary=parsed_sal.display if (parsed_sal.min_rub or parsed_sal.max_rub) else "См. пост",
                salary_min_norm=parsed_sal.min_rub,
                salary_max_norm=parsed_sal.max_rub,
                salary_currency=parsed_sal.currency,
                location="Удалённо / см. пост",
                published_at=published_at,
                description=raw_text[:3000],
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
