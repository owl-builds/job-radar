"""Сборщик вакансий с Хабр Карьеры (RSS + Full-Text Hydration страницы вакансии)."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from job_radar.normalization import clean_html, interleave_groups
from job_radar.sources.base import (
    BaseSource,
    SourceContext,
    Vacancy,
    apply_json_ld_to_vacancy,
    extract_json_ld_job_posting,
)
from job_radar.sources.registry import register_source

logger = logging.getLogger(__name__)

RSS_URL = "https://career.habr.com/vacancies/rss?q={query}&type=all"


@register_source("habr")
class HabrSource(BaseSource):
    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        search = ctx.profile.search
        queries = search.queries
        if not queries:
            return [], []

        groups: list[list[Vacancy]] = []
        errors: list[str] = []
        seen_urls: set[str] = set()
        per_query = max(4, (search.max_per_source + len(queries) - 1) // max(len(queries), 1))

        for query in queries:
            query_items: list[Vacancy] = []
            url = RSS_URL.format(query=quote_plus(query))
            if search.remote_only:
                url += "&remote=true"
            try:
                resp = ctx.client.get(url)
                resp.raise_for_status()
                root = ET.fromstring(resp.content)
            except Exception as exc:
                errors.append(f"'{query}': {exc}")
                logger.warning("Хабр Карьера: ошибка по запросу '%s': %s", query, exc)
                continue

            for item in root.findall("./channel/item"):
                if len(query_items) >= per_query:
                    break
                link = (item.findtext("link") or "").strip()
                if not link or link in seen_urls:
                    continue
                seen_urls.add(link)

                title = (item.findtext("title") or "").strip()
                desc = clean_html(item.findtext("description") or "", max_len=15000, preserve_newlines=True)
                pub_date = (item.findtext("pubDate") or "").strip()
                author = (item.findtext("author") or "").strip() or "Не указана"
                ext_id = link.rstrip("/").split("/")[-1]

                query_items.append(
                    Vacancy(
                        source="habr",
                        external_id=ext_id,
                        title=title,
                        company=author,
                        url=link,
                        salary="См. описание",
                        location="Удалённо / РФ" if search.remote_only else "РФ",
                        published_at=pub_date,
                        description=desc,
                    )
                )
            if query_items:
                groups.append(query_items)

        results = interleave_groups(groups)
        logger.info("Хабр Карьера: собрано %d вакансий", len(results))
        return results, errors

    def hydrate(self, vacancy: Vacancy, ctx: SourceContext) -> Vacancy:
        """Дозагружает полную карточку Хабр Карьеры (зарплата, навыки, полное описание)."""
        if vacancy.hydrated:
            return vacancy
        try:
            resp = ctx.client.get(vacancy.url, browser=True)
            if resp.ok:
                jp = extract_json_ld_job_posting(resp.text)
                if jp:
                    apply_json_ld_to_vacancy(vacancy, jp, ctx.currency_rates)
                soup = BeautifulSoup(resp.text, "html.parser")
                sal_el = soup.select_one(".basic-salary")
                if sal_el and vacancy.salary in ("См. описание", "Не указана"):
                    sal_txt = sal_el.get_text(" ", strip=True)
                    if sal_txt:
                        vacancy.salary = sal_txt
                body_el = soup.select_one(".vacancy-description__text")
                if body_el:
                    full_desc = clean_html(str(body_el), max_len=20000, preserve_newlines=True)
                    if len(full_desc) > len(vacancy.description):
                        vacancy.description = full_desc
                vacancy.hydrated = True
                vacancy.enrich_derived_fields(ctx.currency_rates)
        except Exception as exc:
            logger.debug("Habr hydrate(%s) ошибка: %s", vacancy.external_id, exc)
        return vacancy
