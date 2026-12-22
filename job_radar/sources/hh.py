"""Сборщики семейства HeadHunter: hh.ru, hh.kz и zarplata.ru.

Поддерживает:
- Двухрежимный поиск: `queries` строго по заголовку (`search_field=name`) и `fulltext_queries` по всему описанию.
- Официальный API + автоматический SSR fallback + извлечение формата работы (Удалённо/Гибрид).
- Full-Text Hydration через публичный endpoint `api.hh.ru/vacancies/{id}` с HTML fallback.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from bs4 import BeautifulSoup

from job_radar.normalization import (
    clean_html,
    interleave_groups,
    is_kazakhstan_or_kzt_vacancy,
    parse_salary_range,
    should_restrict_ru_market,
)
from job_radar.sources.base import BaseSource, SourceContext, Vacancy
from job_radar.sources.registry import register_source

logger = logging.getLogger(__name__)


def _build_query_plan(queries: list[str], fulltext_queries: list[str]) -> list[tuple[str, bool]]:
    """Возвращает список (запрос, искать_только_в_заголовке)."""
    plan: list[tuple[str, bool]] = [(q, True) for q in queries if q]
    seen_ft: set[str] = set()
    for fq in fulltext_queries:
        low = fq.strip().lower()
        if low and low not in seen_ft:
            seen_ft.add(low)
            plan.append((fq.strip(), False))
    return plan


def _as_bool_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes")
    return False


def _extract_hh_has_test(data: dict[str, Any] | None) -> bool:
    """Извлекает признак обязательной анкеты/теста при отклике из JSON API/SSR hh.ru и zarplata.ru."""
    if not isinstance(data, dict):
        return False
    if _as_bool_flag(data.get("has_test")):
        return True
    test_obj = data.get("test")
    if isinstance(test_obj, dict) and _as_bool_flag(test_obj.get("required")):
        return True
    if _as_bool_flag(data.get("hasTest")) or _as_bool_flag(data.get("@hasTest")):
        return True
    return False


def _extract_ssr_work_format(item: dict[str, Any]) -> str:
    """Извлекает пометку удалёнки/гибрида из SSR-карточки hh.ru / hh.kz / zarplata.ru."""
    raw_dump = json.dumps(
        item.get("workFormats") or item.get("vacancyProperties") or {},
        ensure_ascii=False,
    ).lower()
    if "remote" in raw_dump or "удал" in raw_dump or bool(item.get("@remoteWork") or item.get("remoteWork")):
        return "Удалённо"
    if "hybrid" in raw_dump or "гибрид" in raw_dump:
        return "Гибрид"
    return ""


class _HHFamilySource(BaseSource):
    host: str = "hh.ru"
    web_base: str = "https://hh.ru"

    def _restrict_to_ru_only(self, ctx: SourceContext) -> bool:
        return self.name == "hh" and should_restrict_ru_market(ctx.profile)

    def _is_rejected_kz_item(self, vac: Vacancy, restrict_ru: bool) -> bool:
        if not restrict_ru:
            return False
        return is_kazakhstan_or_kzt_vacancy(
            salary=vac.salary,
            salary_currency=vac.salary_currency,
            location=vac.location,
            url=vac.url,
            title=vac.title,
        )

    def _collect_via_api(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]] | None:
        search = ctx.profile.search
        plan = _build_query_plan(search.queries, search.fulltext_queries)
        if not plan:
            return [], []

        restrict_ru = self._restrict_to_ru_only(ctx)
        headers = {"Authorization": f"Bearer {ctx.hh_access_token}"} if ctx.hh_access_token else {}
        groups: list[list[Vacancy]] = []
        errors: list[str] = []
        seen_ids: set[str] = set()
        per_query = max(3, (search.max_per_source + len(plan) - 1) // max(len(plan), 1))

        for query, title_only in plan:
            query_items: list[Vacancy] = []
            params: dict[str, Any] = {
                "host": self.host,
                "text": query,
                "per_page": min(per_query * 2, 20),
                "order_by": "publication_time",
                "period": min(max(search.max_age_days, 1), 30) if search.max_age_days else 7,
            }
            if title_only:
                params["search_field"] = "name"
            if search.remote_only:
                params["schedule"] = "remote"
            if search.area_ids:
                params["area"] = search.area_ids
            elif restrict_ru:
                params["area"] = "113"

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
                desc = " | ".join(
                    p
                    for p in [
                        f"Требования: {req}" if req else "",
                        f"Обязанности: {resp_txt}" if resp_txt else "",
                    ]
                    if p
                )

                area = (item.get("area") or {}).get("name") or "Не указан"
                schedule = (item.get("schedule") or {}).get("name") or ""
                work_fmt = ", ".join(
                    (wf.get("name") or "") for wf in (item.get("work_format") or []) if wf.get("name")
                )
                fmt_label = work_fmt or schedule
                location = f"{area} ({fmt_label})" if fmt_label else area

                sal_obj = item.get("salary") or {}
                raw_sal_curr = str(sal_obj.get("currency") or "").strip()
                sal_gross = sal_obj.get("gross") if isinstance(sal_obj.get("gross"), bool) else None
                parsed_sal = parse_salary_range(
                    raw_from=sal_obj.get("from"),
                    raw_to=sal_obj.get("to"),
                    currency_hint=raw_sal_curr,
                    gross_hint=sal_gross,
                    rates=ctx.currency_rates,
                )

                vac = Vacancy(
                    source=self.name,
                    external_id=ext_id,
                    title=str(item.get("name") or "Без названия").strip(),
                    company=str((item.get("employer") or {}).get("name") or "Не указана").strip(),
                    url=str(item.get("alternate_url") or f"{self.web_base}/vacancy/{ext_id}"),
                    salary=parsed_sal.display,
                    salary_min_norm=parsed_sal.min_rub,
                    salary_max_norm=parsed_sal.max_rub,
                    salary_currency=parsed_sal.currency or raw_sal_curr.upper(),
                    location=location,
                    published_at=str(item.get("published_at") or ""),
                    description=desc[:2500],
                    has_test=_extract_hh_has_test(item),
                )
                if self._is_rejected_kz_item(vac, restrict_ru):
                    continue
                query_items.append(vac)
            if query_items:
                groups.append(query_items)

        return interleave_groups(groups), errors

    def _collect_via_ssr(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        search = ctx.profile.search
        plan = _build_query_plan(search.queries, search.fulltext_queries)
        if not plan:
            return [], []

        restrict_ru = self._restrict_to_ru_only(ctx)
        groups: list[list[Vacancy]] = []
        errors: list[str] = []
        seen_ids: set[str] = set()
        per_query = max(3, (search.max_per_source + len(plan) - 1) // max(len(plan), 1))

        for query, title_only in plan:
            query_items: list[Vacancy] = []
            params: dict[str, Any] = {
                "text": query,
                "items_on_page": min(per_query * 2, 20),
                "order_by": "publication_time",
                "search_period": min(max(search.max_age_days, 1), 30) if search.max_age_days else 7,
            }
            if title_only:
                params["search_field"] = "name"
            if search.remote_only:
                params["schedule"] = "remote"
            if search.area_ids:
                params["area"] = search.area_ids
            elif restrict_ru:
                params["area"] = "113"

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
                fmt = _extract_ssr_work_format(item)
                location = f"{area} ({fmt})" if fmt else area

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
                if not desc_parts:
                    desc_parts = [f"Вакансия: {title}", f"Компания: {company}", f"Локация: {location}"]

                comp = item.get("compensation") or {}
                raw_comp_curr = str(comp.get("currencyCode") or comp.get("currency") or "").strip()
                comp_gross = comp.get("gross") if isinstance(comp.get("gross"), bool) else None
                parsed_sal = parse_salary_range(
                    raw_from=comp.get("from"),
                    raw_to=comp.get("to"),
                    currency_hint=raw_comp_curr,
                    gross_hint=comp_gross,
                    rates=ctx.currency_rates,
                )
                pub_time = (item.get("publicationTime") or {}).get("$") or ""

                vac = Vacancy(
                    source=self.name,
                    external_id=ext_id,
                    title=title,
                    company=company,
                    url=url,
                    salary=parsed_sal.display,
                    salary_min_norm=parsed_sal.min_rub,
                    salary_max_norm=parsed_sal.max_rub,
                    salary_currency=parsed_sal.currency or raw_comp_curr.upper(),
                    location=location,
                    published_at=str(pub_time),
                    description=" | ".join(desc_parts)[:2500],
                    has_test=_extract_hh_has_test(item),
                )
                if self._is_rejected_kz_item(vac, restrict_ru):
                    continue
                query_items.append(vac)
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
        """Дозагружает полное описание и key_skills через API с автоматическим HTML fallback."""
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
                if _extract_hh_has_test(data):
                    vacancy.has_test = True
                full_desc = clean_html(str(data.get("description") or ""), max_len=20000, preserve_newlines=True)
                skills = [str(s.get("name")) for s in (data.get("key_skills") or []) if s.get("name")]
                exp = (data.get("experience") or {}).get("name") or ""
                emp = (data.get("employment") or {}).get("name") or ""
                sched = (data.get("schedule") or {}).get("name") or ""
                work_fmts = [str(wf.get("name")) for wf in (data.get("work_format") or []) if wf.get("name")]
                parts: list[str] = []
                if skills:
                    parts.append("Ключевые навыки: " + ", ".join(skills))
                meta_line = ", ".join(x for x in (exp, emp, sched, *work_fmts) if x)
                if meta_line:
                    parts.append("Условия: " + meta_line)
                    if any("удал" in m.lower() or "remote" in m.lower() for m in (sched, *work_fmts)):
                        if "удал" not in vacancy.location.lower():
                            vacancy.location = f"{vacancy.location} (Удалённо)"
                if full_desc:
                    parts.append(full_desc)
                if parts:
                    vacancy.description = "\n".join(parts)[:20000]
                if data.get("salary"):
                    sal = data["salary"]
                    sal_gross = sal.get("gross") if isinstance(sal.get("gross"), bool) else None
                    cur_sal_low = (vacancy.salary or "").lower()
                    needs_sal_update = (
                        vacancy.salary == "Не указана"
                        or (
                            sal_gross is not None
                            and "на руки" not in cur_sal_low
                            and "до вычета" not in cur_sal_low
                        )
                    )
                    if needs_sal_update:
                        parsed = parse_salary_range(
                            raw_from=sal.get("from"),
                            raw_to=sal.get("to"),
                            currency_hint=str(sal.get("currency") or ""),
                            gross_hint=sal_gross,
                            rates=ctx.currency_rates,
                        )
                        if parsed.min_rub or parsed.max_rub:
                            vacancy.salary = parsed.display
                            vacancy.salary_min_norm = parsed.min_rub
                            vacancy.salary_max_norm = parsed.max_rub
                            vacancy.salary_currency = parsed.currency
                vacancy.hydrated = True
                vacancy.enrich_derived_fields(ctx.currency_rates)
                return vacancy
        except Exception as exc:
            logger.debug("%s hydrate API(%s) ошибка: %s", self.name, vacancy.external_id, exc)

        # Fallback: парсинг HTML-страницы карточки по data-qa
        try:
            resp = ctx.client.get(vacancy.url, browser=True)
            if resp.ok:
                soup = BeautifulSoup(resp.text, "html.parser")
                desc_el = soup.find(attrs={"data-qa": "vacancy-description"})
                fmt_parts = []
                for qa in ("work-formats-text", "vacancy-view-work-schedule", "vacancy-experience"):
                    el = soup.find(attrs={"data-qa": qa})
                    if el:
                        fmt_parts.append(el.get_text(" ", strip=True))
                if desc_el:
                    full_text = clean_html(str(desc_el), max_len=20000, preserve_newlines=True)
                    if fmt_parts:
                        fmt_str = " | ".join(fmt_parts)
                        vacancy.description = f"Условия: {fmt_str}\n{full_text}"[:20000]
                        if ("удал" in fmt_str.lower() or "remote" in fmt_str.lower()) and "удал" not in vacancy.location.lower():
                            vacancy.location = f"{vacancy.location} (Удалённо)"
                    elif len(full_text) > len(vacancy.description):
                        vacancy.description = full_text
                sal_el = soup.find(attrs={"data-qa": "vacancy-salary"})
                if sal_el:
                    sal_txt = clean_html(str(sal_el), max_len=200)
                    parsed_html_sal = parse_salary_range(sal_txt, rates=ctx.currency_rates)
                    cur_sal_low = (vacancy.salary or "").lower()
                    if (parsed_html_sal.min_rub or parsed_html_sal.max_rub) and (
                        vacancy.salary == "Не указана"
                        or (
                            parsed_html_sal.is_gross is not None
                            and "на руки" not in cur_sal_low
                            and "до вычета" not in cur_sal_low
                        )
                    ):
                        vacancy.salary = parsed_html_sal.display
                        vacancy.salary_min_norm = parsed_html_sal.min_rub
                        vacancy.salary_max_norm = parsed_html_sal.max_rub
                        vacancy.salary_currency = parsed_html_sal.currency
                if (
                    soup.find(attrs={"data-qa": "vacancy-response-with-test"}) is not None
                    or '"has_test":true' in resp.text
                    or '"hasTest":true' in resp.text
                ):
                    vacancy.has_test = True
                vacancy.hydrated = True
                vacancy.enrich_derived_fields(ctx.currency_rates)
        except Exception as exc:
            logger.debug("%s hydrate HTML(%s) ошибка: %s", self.name, vacancy.external_id, exc)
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
