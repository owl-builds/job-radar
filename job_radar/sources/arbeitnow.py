"""Сборщик зарубежных и удалённых вакансий с Arbeitnow.com (публичный REST API без авторизации)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from job_radar.normalization import (
    clean_html,
    expand_keywords_for_en_sources,
    matches_keywords,
    parse_salary_range,
)
from job_radar.sources.base import BaseSource, SourceContext, Vacancy
from job_radar.sources.registry import register_source

logger = logging.getLogger(__name__)

API_URL = "https://www.arbeitnow.com/api/job-board-api"


def _format_created_at(raw_val: Any) -> str:
    if raw_val is None or raw_val == "":
        return ""
    if isinstance(raw_val, (int, float)):
        try:
            return datetime.fromtimestamp(float(raw_val), tz=timezone.utc).isoformat(timespec="seconds")
        except (OSError, OverflowError, ValueError):
            return str(raw_val)
    s = str(raw_val).strip()
    if s.isdigit():
        try:
            return datetime.fromtimestamp(float(s), tz=timezone.utc).isoformat(timespec="seconds")
        except (OSError, OverflowError, ValueError):
            return s
    return s


def parse_arbeitnow_payload(
    payload: Any,
    keywords: list[str],
    max_items: int,
    currency_rates: dict[str, float] | None = None,
) -> list[Vacancy]:
    """Разбирает JSON-ответ Arbeitnow API с фильтрацией по ключевым словам и мягким RU->EN fallback."""
    if not isinstance(payload, dict):
        return []
    jobs = payload.get("data")
    if not isinstance(jobs, list):
        jobs = payload.get("jobs") if isinstance(payload.get("jobs"), list) else []

    compiled, all_cyrillic = expand_keywords_for_en_sources(keywords)
    matched_results: list[Vacancy] = []
    fallback_results: list[Vacancy] = []
    cap = max(1, int(max_items or 50))

    for item in jobs:
        if not isinstance(item, dict):
            continue
        ext_id = str(item.get("slug") or item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        if not ext_id or not title:
            continue

        company = str(item.get("company_name") or item.get("company") or "Не указана").strip() or "Не указана"
        raw_tags = item.get("tags") or []
        job_types = item.get("job_types") or []
        tags_list = [str(t).strip() for t in [*raw_tags, *job_types] if str(t or "").strip()]
        tags = ", ".join(tags_list)
        desc = clean_html(str(item.get("description") or ""), max_len=3200, preserve_newlines=True)

        loc_raw = str(item.get("location") or "").strip()
        is_remote = bool(item.get("remote")) or "remote" in tags.lower() or "remote" in loc_raw.lower()
        if is_remote:
            location = f"Remote ({loc_raw})" if loc_raw and loc_raw.lower() != "remote" else "Remote (Europe / Global)"
        else:
            location = loc_raw or "Europe"

        sal_raw = str(item.get("salary") or "").strip()
        parsed_sal = parse_salary_range(
            sal_raw or desc,
            currency_hint="EUR",
            rates=currency_rates,
            require_salary_context=not bool(sal_raw),
        )
        sal_display = (
            parsed_sal.display
            if (parsed_sal.min_rub or parsed_sal.max_rub)
            else (sal_raw or "Не указана")
        )

        vac = Vacancy(
            source="arbeitnow",
            external_id=ext_id,
            title=title,
            company=company,
            url=str(item.get("url") or f"https://www.arbeitnow.com/view/{ext_id}"),
            salary=sal_display,
            salary_min_norm=parsed_sal.min_rub,
            salary_max_norm=parsed_sal.max_rub,
            salary_currency=parsed_sal.currency,
            location=location,
            published_at=_format_created_at(item.get("created_at") or item.get("published_at")),
            description=(f"Tags: {tags}\n{desc}" if tags else desc)[:3400],
            hydrated=True,
        )

        searchable = f"{title} {tags} {desc}"
        if matches_keywords(searchable, compiled):
            matched_results.append(vac)
            if len(matched_results) >= cap:
                break
        elif all_cyrillic and len(fallback_results) < min(cap, 15):
            fallback_results.append(vac)

    return matched_results if matched_results else fallback_results


@register_source("arbeitnow")
class ArbeitnowSource(BaseSource):
    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        search = ctx.profile.search
        keywords = search.tg_keywords or search.queries
        try:
            payload = ctx.client.get_json(API_URL)
        except Exception as exc:
            logger.warning("Arbeitnow: ошибка загрузки: %s", exc)
            return [], [str(exc)]

        results = parse_arbeitnow_payload(
            payload,
            keywords,
            search.max_per_source,
            ctx.currency_rates,
        )
        logger.info("Arbeitnow: собрано %d вакансий", len(results))
        return results, []
