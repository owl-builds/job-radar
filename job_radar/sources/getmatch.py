"""Сборщик вакансий с Getmatch.ru (публичный JSON API v2 + обратная совместимость со старыми полями)."""

from __future__ import annotations

import logging
import re
from typing import Any

from job_radar.normalization import (
    clean_html,
    compile_keyword_patterns,
    matches_keywords,
    parse_salary_range,
)
from job_radar.sources.base import BaseSource, SourceContext, Vacancy
from job_radar.sources.registry import register_source

logger = logging.getLogger(__name__)

API_URL = "https://getmatch.ru/api/offers"


def _extract_getmatch_stack(item: dict[str, Any]) -> str:
    skills_objs = item.get("skills_objects")
    if isinstance(skills_objs, list) and skills_objs:
        names = [
            str(s.get("name") or s.get("slug") or "").strip()
            for s in skills_objs
            if isinstance(s, dict) and (s.get("name") or s.get("slug"))
        ]
        if names:
            return ", ".join(names)
    legacy_stack = item.get("stack")
    if isinstance(legacy_stack, list) and legacy_stack:
        return ", ".join(str(t).strip() for t in legacy_stack if str(t).strip())
    return ""


def _extract_getmatch_remote_and_location(item: dict[str, Any]) -> tuple[bool, str]:
    loc_items = item.get("location_items")
    loc_reqs = item.get("location_requirements")

    is_remote = False
    is_hybrid = False
    labels: list[str] = []

    if isinstance(loc_items, list) and loc_items:
        for li in loc_items:
            if not isinstance(li, dict) or li.get("exclude"):
                continue
            fmt = str(li.get("format") or "").strip().lower()
            lbl = str(li.get("label") or "").strip()
            if "remote" in fmt:
                is_remote = True
            elif "hybrid" in fmt:
                is_hybrid = True
            if lbl and lbl not in labels:
                labels.append(lbl)

    if isinstance(loc_reqs, list) and loc_reqs:
        for lr in loc_reqs:
            if not isinstance(lr, dict) or lr.get("exclude"):
                continue
            fmt = str(lr.get("format") or "").strip().lower()
            if "remote" in fmt:
                is_remote = True
            elif "hybrid" in fmt:
                is_hybrid = True
            if not labels:
                city_or_country = str(lr.get("city") or lr.get("country") or "").strip()
                if city_or_country and city_or_country not in labels:
                    labels.append(city_or_country)

    # Обратная совместимость со старыми полями remote_options / cities
    if not loc_items and not loc_reqs:
        if "remote" in str(item.get("remote_options") or "").lower():
            is_remote = True
        for city in item.get("cities") or []:
            c_str = str(city).strip()
            if c_str and c_str not in labels:
                labels.append(c_str)

    cities_str = ", ".join(labels[:4])
    if is_remote:
        location = f"Удалённо ({cities_str})" if cities_str else "Удалённо"
    elif is_hybrid:
        location = f"{cities_str} (Гибрид)" if cities_str else "Гибрид"
    else:
        location = cities_str or "Не указан"
    return is_remote, location


def _extract_getmatch_company(item: dict[str, Any]) -> str:
    comp_obj = item.get("company")
    if isinstance(comp_obj, dict):
        name = str(comp_obj.get("name") or "").strip()
        if name:
            return name
    legacy = str(item.get("company_name") or "").strip()
    return legacy or "Не указана"


def _parse_getmatch_salary(item: dict[str, Any], currency_rates: dict[str, float]):
    raw_desc = str(item.get("salary_description") or "")
    clean_desc = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", raw_desc).strip()
    taxes = str(item.get("salary_taxes") or "").strip().lower()
    gross_hint: bool | None = False if taxes == "net" else (True if taxes == "gross" else None)
    return parse_salary_range(
        text=clean_desc,
        raw_from=item.get("salary_display_from"),
        raw_to=item.get("salary_display_to"),
        currency_hint=str(item.get("salary_currency") or ""),
        gross_hint=gross_hint,
        rates=currency_rates,
    )


def parse_getmatch_offers(
    offers: list[dict[str, Any]],
    *,
    compiled_keywords: tuple[list[re.Pattern[str]], list[str]],
    remote_only: bool,
    max_items: int,
    currency_rates: dict[str, float],
    seen_ids: set[str] | None = None,
) -> list[Vacancy]:
    """Разбирает массив offers из API Getmatch в нормализованные карточки Vacancy."""
    seen = seen_ids if seen_ids is not None else set()
    results: list[Vacancy] = []

    for item in offers:
        if len(results) >= max_items:
            break
        if not isinstance(item, dict) or item.get("is_active") is False:
            continue

        ext_id = str(item.get("id") or "").strip()
        if not ext_id or ext_id in seen:
            continue
        seen.add(ext_id)

        title = str(item.get("position") or "").strip()
        stack = _extract_getmatch_stack(item)
        if not matches_keywords(f"{title} {stack}", compiled_keywords):
            continue

        is_remote, location = _extract_getmatch_remote_and_location(item)
        if remote_only and not is_remote:
            continue

        raw_html = str(item.get("offer_description") or item.get("description_html") or "")
        desc = clean_html(raw_html, max_len=18000, preserve_newlines=True)
        company = _extract_getmatch_company(item)
        url_path = str(item.get("url") or f"/vacancies/{ext_id}")
        full_url = url_path if url_path.startswith("http") else f"https://getmatch.ru{url_path}"
        parsed_sal = _parse_getmatch_salary(item, currency_rates)

        full_desc = f"Стек: {stack}. {desc}" if stack else desc
        results.append(
            Vacancy(
                source="getmatch",
                external_id=ext_id,
                title=title or "Без названия",
                company=company,
                url=full_url,
                salary=parsed_sal.display,
                salary_min_norm=parsed_sal.min_rub,
                salary_max_norm=parsed_sal.max_rub,
                salary_currency=parsed_sal.currency,
                location=location,
                published_at=str(item.get("published_at") or ""),
                description=full_desc[:20000],
                hydrated=bool(desc),
            )
        )
    return results


@register_source("getmatch")
class GetmatchSource(BaseSource):
    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        search = ctx.profile.search
        keywords = search.tg_keywords or search.queries
        compiled = compile_keyword_patterns(keywords)
        pages = max(ctx.profile.sources.getmatch_pages, 4)
        page_size = 50

        results: list[Vacancy] = []
        errors: list[str] = []
        seen_ids: set[str] = set()

        for page_idx in range(pages):
            remaining = search.max_per_source - len(results)
            if remaining <= 0:
                break
            params = {"limit": page_size, "offset": page_idx * page_size}
            try:
                payload = ctx.client.get_json(API_URL, params=params)
                offers = payload.get("offers", [])
            except Exception as exc:
                errors.append(f"page {page_idx + 1}: {exc}")
                logger.warning("Getmatch: ошибка загрузки (страница %d): %s", page_idx + 1, exc)
                break

            if not offers:
                break

            chunk = parse_getmatch_offers(
                offers,
                compiled_keywords=compiled,
                remote_only=search.remote_only,
                max_items=remaining,
                currency_rates=ctx.currency_rates,
                seen_ids=seen_ids,
            )
            results.extend(chunk)

        logger.info("Getmatch: собрано %d вакансий", len(results))
        return results, errors
