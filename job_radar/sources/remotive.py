"""Сборщик Global Remote вакансий с Remotive.com (публичный REST API без ключей)."""

from __future__ import annotations

import logging

from job_radar.normalization import (
    clean_html,
    compile_keyword_patterns,
    matches_keywords,
    parse_salary_range,
)
from job_radar.sources.base import BaseSource, SourceContext, Vacancy
from job_radar.sources.registry import register_source

logger = logging.getLogger(__name__)

API_URL = "https://remotive.com/api/remote-jobs"


def parse_remotive_payload(
    payload: dict,
    keywords: list[str],
    max_items: int,
    currency_rates: dict[str, float] | None = None,
) -> list[Vacancy]:
    """Разбирает JSON-ответ Remotive API и фильтрует по ключевым словам."""
    compiled = compile_keyword_patterns(keywords)
    jobs = payload.get("jobs") or []
    results: list[Vacancy] = []

    for item in jobs:
        if len(results) >= max_items:
            break
        ext_id = str(item.get("id") or "").strip()
        if not ext_id:
            continue
        title = str(item.get("title") or "Без названия").strip()
        company = str(item.get("company_name") or "Не указана").strip()
        tags = ", ".join(str(t) for t in (item.get("tags") or []))
        desc = clean_html(str(item.get("description") or ""), max_len=3000)
        searchable = f"{title} {tags} {desc}"
        if not matches_keywords(searchable, compiled):
            continue

        sal_raw = str(item.get("salary") or "").strip()
        parsed_sal = parse_salary_range(sal_raw, currency_hint="USD", rates=currency_rates)
        loc = str(item.get("candidate_required_location") or "Worldwide").strip()

        results.append(
            Vacancy(
                source="remotive",
                external_id=ext_id,
                title=title,
                company=company,
                url=str(item.get("url") or f"https://remotive.com/remote-jobs/{ext_id}"),
                salary=parsed_sal.display if (parsed_sal.min_rub or parsed_sal.max_rub) else (sal_raw or "Не указана"),
                salary_min_norm=parsed_sal.min_rub,
                salary_max_norm=parsed_sal.max_rub,
                salary_currency=parsed_sal.currency,
                location=f"Remote ({loc})",
                published_at=str(item.get("publication_date") or ""),
                description=(f"Tags: {tags}\n{desc}" if tags else desc)[:3200],
                hydrated=True,
            )
        )
    return results


@register_source("remotive")
class RemotiveSource(BaseSource):
    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        search = ctx.profile.search
        keywords = search.tg_keywords or search.queries
        try:
            payload = ctx.client.get_json(API_URL, params={"limit": 100})
        except Exception as exc:
            logger.warning("Remotive: ошибка загрузки: %s", exc)
            return [], [str(exc)]

        results = parse_remotive_payload(payload, keywords, search.max_per_source, ctx.currency_rates)
        logger.info("Remotive: собрано %d вакансий", len(results))
        return results, []
