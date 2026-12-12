"""Сборщик вакансий с SuperJob.ru (SSR-поиск + JSON-LD Full-Text Hydration)."""

from __future__ import annotations

import logging
import re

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

SEARCH_URL = "https://russia.superjob.ru/vacancy/search/"


def _extract_sj_company(card: BeautifulSoup | None) -> str:
    if not card:
        return "Не указана"
    el = card.select_one("a[href*='/clients/']") or card.select_one(".f-test-text-vacancy-item-company-name")
    if el:
        txt = el.get_text(" ", strip=True)
        if len(txt) >= 2:
            return txt[:120]
    return "Не указана"


def _extract_sj_salary(card: BeautifulSoup | None) -> str:
    if not card:
        return "Не указана"
    el = card.select_one(".f-test-text-company-item-salary")
    if el:
        txt = el.get_text(" ", strip=True)
        if txt:
            return txt[:80]
    return "Не указана"


@register_source("superjob")
class SuperJobSource(BaseSource):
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
            params = {"keywords": query}
            if search.remote_only:
                params["remote_work_binary"] = "2"

            try:
                resp = ctx.client.get(SEARCH_URL, params=params, browser=True)
                resp.raise_for_status()
                soup = BeautifulSoup(resp.text, "html.parser")
            except Exception as exc:
                errors.append(f"'{query}': {exc}")
                logger.warning("SuperJob: ошибка по запросу '%s': %s", query, exc)
                continue

            links = soup.find_all("a", href=re.compile(r"/vakansii/.*-\d+\.html"))
            for link in links:
                if len(query_items) >= per_query:
                    break
                href = str(link.get("href") or "")
                m = re.search(r"-(\d+)\.html", href)
                if not m:
                    continue
                ext_id = m.group(1)
                if ext_id in seen_ids:
                    continue

                title = link.get_text(" ", strip=True)
                if len(title) < 4:
                    continue
                seen_ids.add(ext_id)

                card = (
                    link.find_parent("div", class_=re.compile(r"f-test-search-result-item"))
                    or (link.parent.parent if link.parent else None)
                )
                card_text = card.get_text(" | ", strip=True) if card else title
                company = _extract_sj_company(card)
                salary_raw = _extract_sj_salary(card)
                parsed_sal = parse_salary_range(
                    salary_raw if salary_raw != "Не указана" else card_text,
                    rates=ctx.currency_rates,
                )
                full_url = href if href.startswith("http") else f"https://www.superjob.ru{href}"

                query_items.append(
                    Vacancy(
                        source="superjob",
                        external_id=ext_id,
                        title=title[:150],
                        company=company,
                        url=full_url,
                        salary=parsed_sal.display if (parsed_sal.min_rub or parsed_sal.max_rub) else salary_raw,
                        salary_min_norm=parsed_sal.min_rub,
                        salary_max_norm=parsed_sal.max_rub,
                        salary_currency=parsed_sal.currency,
                        location="Удалённо / РФ" if search.remote_only else "РФ",
                        published_at="",
                        description=card_text[:2000],
                    )
                )
            if query_items:
                groups.append(query_items)

        results = interleave_groups(groups)
        logger.info("SuperJob: собрано %d вакансий", len(results))
        return results, errors

    def hydrate(self, vacancy: Vacancy, ctx: SourceContext) -> Vacancy:
        """Дозагружает полную карточку SuperJob через schema.org JSON-LD."""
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
                    desc_el = soup.select_one(".f-test-vacancy-base-info") or soup.select_one("main")
                    if desc_el:
                        full_text = clean_html(str(desc_el), max_len=3200)
                        if len(full_text) > len(vacancy.description):
                            vacancy.description = full_text
                vacancy.hydrated = True
                vacancy.enrich_derived_fields(ctx.currency_rates)
        except Exception as exc:
            logger.debug("SuperJob hydrate(%s) ошибка: %s", vacancy.external_id, exc)
        return vacancy
