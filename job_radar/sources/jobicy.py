"""Сборщик зарубежных удалённых вакансий с Jobicy.com (публичный REST API v2 без авторизации)."""

from __future__ import annotations

import logging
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

API_URL = "https://jobicy.com/api/v2/remote-jobs?count=50"


def _to_monthly_if_annual(raw_val: Any, is_annual: bool) -> int | None:
    if raw_val is None or raw_val == "":
        return None
    try:
        val = float(str(raw_val).replace(",", "").strip())
    except ValueError:
        return None
    if val <= 0:
        return None
    if is_annual and val >= 12000:
        return int(round(val / 12.0))
    return int(round(val))


def parse_jobicy_payload(
    payload: Any,
    keywords: list[str],
    max_items: int,
    currency_rates: dict[str, float] | None = None,
) -> list[Vacancy]:
    """Разбирает JSON-ответ Jobicy API v2 с поддержкой годовых вилок и мягкого RU->EN fallback."""
    if not isinstance(payload, dict):
        return []
    jobs = payload.get("jobs")
    if not isinstance(jobs, list):
        return []

    compiled, all_cyrillic = expand_keywords_for_en_sources(keywords)
    matched_results: list[Vacancy] = []
    fallback_results: list[Vacancy] = []
    cap = max(1, int(max_items or 50))

    for item in jobs:
        if not isinstance(item, dict):
            continue
        ext_id = str(item.get("id") or item.get("jobSlug") or "").strip()
        title = str(item.get("jobTitle") or item.get("title") or "").strip()
        if not ext_id or not title:
            continue

        company = str(item.get("companyName") or item.get("company") or "Не указана").strip() or "Не указана"
        industries = item.get("jobIndustry") or []
        if isinstance(industries, str):
            industries = [industries]
        job_types = item.get("jobType") or []
        if isinstance(job_types, str):
            job_types = [job_types]
        job_level = str(item.get("jobLevel") or "").strip()
        tags_list = [
            str(x).strip()
            for x in [*industries, *job_types, job_level]
            if str(x or "").strip() and str(x).strip().lower() != "any"
        ]
        tags = ", ".join(tags_list)

        raw_desc = str(item.get("jobDescription") or item.get("jobExcerpt") or item.get("description") or "")
        desc = clean_html(raw_desc, max_len=3200, preserve_newlines=True)
        geo = str(item.get("jobGeo") or item.get("location") or "Worldwide").strip() or "Worldwide"
        location = f"Remote ({geo})" if "remote" not in geo.lower() else geo

        has_annual = ("annualSalaryMin" in item and item.get("annualSalaryMin")) or (
            "annualSalaryMax" in item and item.get("annualSalaryMax")
        )
        sal_min = _to_monthly_if_annual(
            item.get("annualSalaryMin") if has_annual else item.get("salary_min"),
            is_annual=bool(has_annual),
        )
        sal_max = _to_monthly_if_annual(
            item.get("annualSalaryMax") if has_annual else item.get("salary_max"),
            is_annual=bool(has_annual),
        )
        sal_curr = str(item.get("salaryCurrency") or "USD").strip() or "USD"
        parsed_sal = parse_salary_range(
            str(item.get("salary") or ""),
            raw_from=sal_min,
            raw_to=sal_max,
            currency_hint=sal_curr,
            rates=currency_rates,
        )

        vac = Vacancy(
            source="jobicy",
            external_id=ext_id,
            title=title,
            company=company,
            url=str(item.get("url") or f"https://jobicy.com/jobs/{ext_id}"),
            salary=parsed_sal.display,
            salary_min_norm=parsed_sal.min_rub,
            salary_max_norm=parsed_sal.max_rub,
            salary_currency=parsed_sal.currency,
            location=location,
            published_at=str(item.get("pubDate") or item.get("published_at") or ""),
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


@register_source("jobicy")
class JobicySource(BaseSource):
    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        search = ctx.profile.search
        keywords = search.tg_keywords or search.queries
        try:
            payload = ctx.client.get_json(API_URL)
        except Exception as exc:
            logger.warning("Jobicy: ошибка загрузки: %s", exc)
            return [], [str(exc)]

        results = parse_jobicy_payload(
            payload,
            keywords,
            search.max_per_source,
            ctx.currency_rates,
        )
        logger.info("Jobicy: собрано %d вакансий", len(results))
        return results, []
