"""Сборщик вакансий с Geekjob.ru (публичный JSON API + Full-Text Hydration карточки)."""

from __future__ import annotations

import logging
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from job_radar.normalization import clean_html, interleave_groups, parse_salary_range
from job_radar.sources.base import (
    BaseSource,
    SourceContext,
    Vacancy,
    apply_json_ld_to_vacancy,
    extract_json_ld_job_posting,
)
from job_radar.sources.registry import register_source

logger = logging.getLogger(__name__)

API_URL = "https://geekjob.ru/json/find/vacancy?page=1&qs={query}"


@register_source("geekjob")
class GeekjobSource(BaseSource):
    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        search = ctx.profile.search
        queries = search.queries
        if not queries:
            return [], []

        groups: list[list[Vacancy]] = []
        errors: list[str] = []
        seen_ids: set[str] = set()
        per_query = max(4, (search.max_per_source + len(queries) - 1) // max(len(queries), 1))

        for query in queries:
            query_items: list[Vacancy] = []
            url = API_URL.format(query=quote_plus(query))
            if search.remote_only:
                url += "&rf=1"
            try:
                payload = ctx.client.get_json(url)
            except Exception as exc:
                errors.append(f"'{query}': {exc}")
                logger.warning("Geekjob: ошибка по запросу '%s': %s", query, exc)
                continue

            for item in payload.get("data", []):
                if len(query_items) >= per_query:
                    break
                ext_id = str(item.get("id") or "").strip()
                if not ext_id or ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)

                title = str(item.get("position") or "Без названия").strip()
                company = str((item.get("company") or {}).get("name") or "Не указана").strip()
                salary_raw = str(item.get("salary") or "").strip()
                parsed_sal = parse_salary_range(salary_raw, rates=ctx.currency_rates)
                city = str(item.get("city") or "").strip()
                is_remote = bool(item.get("remote"))
                if is_remote and city:
                    location = f"Удалённо ({city})"
                elif is_remote:
                    location = "Удалённо"
                else:
                    location = city or "Не указан"

                pub_obj = item.get("log") or {}
                published_at = str(pub_obj.get("modify") or "").strip()
                vacancy_url = f"https://geekjob.ru/vacancy/{ext_id}"

                desc_parts = [f"Позиция: {title}", f"Компания: {company}", f"Формат: {location}"]
                if item.get("level"):
                    desc_parts.append(f"Уровень: {item['level']}")

                query_items.append(
                    Vacancy(
                        source="geekjob",
                        external_id=ext_id,
                        title=title,
                        company=company,
                        url=vacancy_url,
                        salary=parsed_sal.display if (parsed_sal.min_rub or parsed_sal.max_rub) else (salary_raw or "Не указана"),
                        salary_min_norm=parsed_sal.min_rub,
                        salary_max_norm=parsed_sal.max_rub,
                        salary_currency=parsed_sal.currency,
                        location=location,
                        published_at=published_at,
                        description=" | ".join(desc_parts),
                    )
                )
            if query_items:
                groups.append(query_items)

        results = interleave_groups(groups)
        logger.info("Geekjob: собрано %d вакансий", len(results))
        return results, errors

    def hydrate(self, vacancy: Vacancy, ctx: SourceContext) -> Vacancy:
        """Дозагружает полное описание вакансии со страницы geekjob.ru/vacancy/{id}."""
        if vacancy.hydrated:
            return vacancy
        try:
            resp = ctx.client.get(vacancy.url, browser=True)
            if resp.ok:
                jp = extract_json_ld_job_posting(resp.text)
                if jp:
                    apply_json_ld_to_vacancy(vacancy, jp, ctx.currency_rates)
                else:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    desc_el = soup.select_one("#vacancy-description") or soup.select_one("article")
                    if desc_el:
                        full_text = clean_html(str(desc_el), max_len=3500)
                        if len(full_text) > len(vacancy.description):
                            vacancy.description = full_text
                vacancy.hydrated = True
                vacancy.enrich_derived_fields(ctx.currency_rates)
        except Exception as exc:
            logger.debug("Geekjob hydrate(%s) ошибка: %s", vacancy.external_id, exc)
        return vacancy
