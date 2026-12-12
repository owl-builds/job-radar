"""Сборщики семейства HeadHunter: hh.ru, hh.kz и zarplata.ru (API + SSR + Full-Text Hydration)."""

from __future__ import annotations

import json
import logging
from typing import Any

from bs4 import BeautifulSoup

from job_radar.normalization import clean_html, interleave_groups, parse_salary_range
from job_radar.sources.base import BaseSource, SourceContext, Vacancy
from job_radar.sources.registry import register_source

logger = logging.getLogger(__name__)


class _HHFamilySource(BaseSource):
    host: str = "hh.ru"
    web_base: str = "https://hh.ru"

    def _collect_via_api(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]] | None:
        search = ctx.profile.search
        queries = search.queries
        if not queries:
            return [], []

        headers = {"Authorization": f"Bearer {ctx.hh_access_token}"} if ctx.hh_access_token else {}
        groups: list[list[Vacancy]] = []
        errors: list[str] = []
        seen_ids: set[str] = set()
        per_query = max(4, (search.max_per_source + len(queries) - 1) // max(len(queries), 1))

        for query in queries:
            query_items: list[Vacancy] = []
            params: dict[str, Any] = {
                "host": self.host,
                "text": query,
                "search_field": "name",
                "per_page": min(per_query * 2, 20),
                "order_by": "publication_time",
                "period": min(max(search.max_age_days, 1), 30) if search.max_age_days else 7,
            }
            if search.remote_only:
                params["schedule"] = "remote"
            if search.area_ids:
                params["area"] = search.area_ids

            try:
                resp = ctx.client.get("https://api.hh.ru/vacancies", params=params, headers=headers)
                if resp.status_code in (403, 400):
                    return None
                resp.raise_for_status()
                items = resp.json().get("items", [])
            except Exception as exc:
                errors.append(f"API '{query}': {exc}")
                logger.warning("%s (API): ошибка по запросу '%s': %s", self.name, query, exc)
                continue

            for item in items:
                if len(query_items) >= per_query:
                    break
                ext_id = str(item.get("id") or "").strip()
                if not ext_id or ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)

                snippet = item.get("snippet") or {}
                req = clean_html(str(snippet.get("requirement") or ""), max_len=1000)
                resp_txt = clean_html(str(snippet.get("responsibility") or ""), max_len=1000)
                desc = " | ".join(p for p in [f"Требования: {req}" if req else "", f"Обязанности: {resp_txt}" if resp_txt else ""] if p)

                area = (item.get("area") or {}).get("name") or "Не указан"
                schedule = (item.get("schedule") or {}).get("name") or ""
                location = f"{area} ({schedule})" if schedule else area

                sal_obj = item.get("salary") or {}
                parsed_sal = parse_salary_range(
                    raw_from=sal_obj.get("from"),
                    raw_to=sal_obj.get("to"),
                    currency_hint=str(sal_obj.get("currency") or ""),
                    rates=ctx.currency_rates,
                )

                query_items.append(
                    Vacancy(
                        source=self.name,
                        external_id=ext_id,
                        title=str(item.get("name") or "Без названия").strip(),
                        company=str((item.get("employer") or {}).get("name") or "Не указана").strip(),
                        url=str(item.get("alternate_url") or f"{self.web_base}/vacancy/{ext_id}"),
                        salary=parsed_sal.display,
                        salary_min_norm=parsed_sal.min_rub,
                        salary_max_norm=parsed_sal.max_rub,
                        salary_currency=parsed_sal.currency,
                        location=location,
                        published_at=str(item.get("published_at") or ""),
                        description=desc[:2500],
                    )
                )
            if query_items:
                groups.append(query_items)

        return interleave_groups(groups), errors

    def _collect_via_ssr(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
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
            params: dict[str, Any] = {
                "text": query,
                "search_field": "name",
                "items_on_page": min(per_query * 2, 20),
                "order_by": "publication_time",
                "search_period": min(max(search.max_age_days, 1), 30) if search.max_age_days else 7,
            }
            if search.remote_only:
                params["schedule"] = "remote"
            if search.area_ids:
                params["area"] = search.area_ids

            try:
                resp = ctx.client.get(f"{self.web_base}/search/vacancy", params=params, browser=True)
                resp.raise_for_status()
                vacs = self._parse_ssr_html(resp.text)
            except Exception as exc:
                errors.append(f"SSR '{query}': {exc}")
                logger.warning("%s (SSR): ошибка по запросу '%s': %s", self.name, query, exc)
                continue

            for item in vacs:
                if len(query_items) >= per_query:
                    break
                ext_id = str(item.get("vacancyId") or item.get("id") or "").strip()
                if not ext_id or ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)

                title = str(item.get("name") or "Без названия").strip()
                company = str((item.get("company") or {}).get("name") or "Не указана").strip()
                url = str((item.get("links") or {}).get("desktop") or f"{self.web_base}/vacancy/{ext_id}")
                area = str((item.get("area") or {}).get("name") or "Не указан").strip()

                snippet = item.get("snippet") or {}
                req_txt = clean_html(str(snippet.get("req") or ""), max_len=1000)
                resp_txt = clean_html(str(snippet.get("resp") or ""), max_len=1000)
                desc_parts = [
                    p
                    for p in [
                        f"Требования: {req_txt}" if req_txt else "",
                        f"Обязанности: {resp_txt}" if resp_txt else "",
                    ]
                    if p
                ]
                props = (item.get("vacancyProperties") or {}).get("properties") or []
                if props:
                    desc_parts.append("Формат: " + ", ".join(str(x) for x in props))
                if not desc_parts:
                    desc_parts = [f"Вакансия: {title}", f"Компания: {company}", f"Город: {area}"]

                comp = item.get("compensation") or {}
                parsed_sal = parse_salary_range(
                    raw_from=comp.get("from"),
                    raw_to=comp.get("to"),
                    currency_hint=str(comp.get("currencyCode") or comp.get("currency") or ""),
                    rates=ctx.currency_rates,
                )
                pub_time = (item.get("publicationTime") or {}).get("$") or ""

                query_items.append(
                    Vacancy(
                        source=self.name,
                        external_id=ext_id,
                        title=title,
                        company=company,
                        url=url,
                        salary=parsed_sal.display,
                        salary_min_norm=parsed_sal.min_rub,
                        salary_max_norm=parsed_sal.max_rub,
                        salary_currency=parsed_sal.currency,
                        location=area,
                        published_at=str(pub_time),
                        description=" | ".join(desc_parts)[:2500],
                    )
                )
            if query_items:
                groups.append(query_items)

        return interleave_groups(groups), errors

    @staticmethod
    def _parse_ssr_html(html_text: str) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html_text, "html.parser")
        tpl = soup.find("template", id="HH-Lux-InitialState")
        if not tpl or not tpl.text:
            return []
        data = json.loads(tpl.text)
        return (data.get("vacancySearchResult") or {}).get("vacancies") or []

    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        if ctx.hh_access_token:
            api_res = self._collect_via_api(ctx)
            if api_res is not None:
                logger.info("%s (API): собрано %d вакансий", self.name, len(api_res[0]))
                return api_res
            logger.info("%s: API недоступен, переключение на SSR-режим.", self.name)

        ssr_items, ssr_errors = self._collect_via_ssr(ctx)
        logger.info("%s (SSR): собрано %d вакансий", self.name, len(ssr_items))
        return ssr_items, ssr_errors

    def hydrate(self, vacancy: Vacancy, ctx: SourceContext) -> Vacancy:
        """Дозагружает полное описание и key_skills через публичный endpoint api.hh.ru/vacancies/{id}."""
        if vacancy.hydrated:
            return vacancy
        headers = {"Authorization": f"Bearer {ctx.hh_access_token}"} if ctx.hh_access_token else {}
        try:
            resp = ctx.client.get(
                f"https://api.hh.ru/vacancies/{vacancy.external_id}",
                params={"host": self.host},
                headers=headers,
            )
            if resp.ok:
                data = resp.json()
                full_desc = clean_html(str(data.get("description") or ""), max_len=3200)
                skills = [str(s.get("name")) for s in (data.get("key_skills") or []) if s.get("name")]
                exp = (data.get("experience") or {}).get("name") or ""
                emp = (data.get("employment") or {}).get("name") or ""
                sched = (data.get("schedule") or {}).get("name") or ""
                parts: list[str] = []
                if skills:
                    parts.append("Ключевые навыки: " + ", ".join(skills))
                meta_line = ", ".join(x for x in (exp, emp, sched) if x)
                if meta_line:
                    parts.append("Условия: " + meta_line)
                if full_desc:
                    parts.append(full_desc)
                if parts:
                    vacancy.description = "\n".join(parts)[:3500]
                if data.get("salary") and vacancy.salary == "Не указана":
                    sal = data["salary"]
                    parsed = parse_salary_range(
                        raw_from=sal.get("from"),
                        raw_to=sal.get("to"),
                        currency_hint=str(sal.get("currency") or ""),
                        rates=ctx.currency_rates,
                    )
                    vacancy.salary = parsed.display
                    vacancy.salary_min_norm = parsed.min_rub
                    vacancy.salary_max_norm = parsed.max_rub
                    vacancy.salary_currency = parsed.currency
                vacancy.hydrated = True
                vacancy.enrich_derived_fields(ctx.currency_rates)
        except Exception as exc:
            logger.debug("%s hydrate(%s) ошибка: %s", self.name, vacancy.external_id, exc)
        return vacancy


@register_source("hh")
class HHSource(_HHFamilySource):
    host = "hh.ru"
    web_base = "https://hh.ru"


@register_source("hh_kz")
class HHKzSource(_HHFamilySource):
    host = "hh.kz"
    web_base = "https://hh.kz"


@register_source("zarplata")
class ZarplataSource(_HHFamilySource):
    host = "zarplata.ru"
    web_base = "https://www.zarplata.ru"
