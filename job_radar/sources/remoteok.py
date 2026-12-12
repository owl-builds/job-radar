"""Сборщик Global Remote вакансий с RemoteOK.com (публичный JSON API без ключей)."""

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

API_URL = "https://remoteok.com/api"


@register_source("remoteok")
class RemoteOKSource(BaseSource):
    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        search = ctx.profile.search
        keywords = search.tg_keywords or search.queries
        compiled = compile_keyword_patterns(keywords)

        try:
            payload = ctx.client.get_json(API_URL)
        except Exception as exc:
            logger.warning("RemoteOK: ошибка загрузки: %s", exc)
            return [], [str(exc)]

        if not isinstance(payload, list):
            return [], ["Неожиданный формат ответа RemoteOK"]

        results: list[Vacancy] = []
        for item in payload:
            if not isinstance(item, dict) or not item.get("position"):
                continue
            if len(results) >= search.max_per_source:
                break

            ext_id = str(item.get("id") or item.get("slug") or "").strip()
            if not ext_id:
                continue

            title = str(item.get("position") or "").strip()
            company = str(item.get("company") or "Не указана").strip()
            tags = ", ".join(str(t) for t in (item.get("tags") or []))
            desc = clean_html(str(item.get("description") or ""), max_len=3000)
            searchable = f"{title} {tags} {desc}"
            if not matches_keywords(searchable, compiled):
                continue

            parsed_sal = parse_salary_range(
                raw_from=item.get("salary_min"),
                raw_to=item.get("salary_max"),
                currency_hint="USD",
                rates=ctx.currency_rates,
            )
            loc = str(item.get("location") or "Worldwide").strip() or "Worldwide"
            url = str(item.get("url") or f"https://remoteok.com/remote-jobs/{ext_id}")

            results.append(
                Vacancy(
                    source="remoteok",
                    external_id=ext_id,
                    title=title,
                    company=company,
                    url=url,
                    salary=parsed_sal.display,
                    salary_min_norm=parsed_sal.min_rub,
                    salary_max_norm=parsed_sal.max_rub,
                    salary_currency=parsed_sal.currency,
                    location=f"Remote ({loc})",
                    published_at=str(item.get("date") or ""),
                    description=(f"Tags: {tags}\n{desc}" if tags else desc)[:3200],
                    hydrated=True,
                )
            )

        logger.info("RemoteOK: собрано %d вакансий", len(results))
        return results, []
