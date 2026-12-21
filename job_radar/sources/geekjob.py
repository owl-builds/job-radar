"""Сборщик вакансий с Geekjob.ru (быстрая общая лента JSON API + Full-Text Hydration карточки)."""

from __future__ import annotations

import logging

from bs4 import BeautifulSoup

from job_radar.normalization import (
    clean_html,
    compile_keyword_patterns,
    matches_keywords,
    parse_salary_range,
)
from job_radar.sources.base import (
    BaseSource,
    SourceContext,
    Vacancy,
    apply_json_ld_to_vacancy,
    extract_json_ld_job_posting,
)
from job_radar.sources.registry import register_source

logger = logging.getLogger(__name__)

FEED_URL = "https://geekjob.ru/json/find/vacancy"


@register_source("geekjob")
class GeekjobSource(BaseSource):
    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        search = ctx.profile.search
        keywords = search.tg_keywords or search.queries
        compiled = compile_keyword_patterns(keywords)
        pages = ctx.profile.sources.geekjob_pages

        results: list[Vacancy] = []
        errors: list[str] = []
        seen_ids: set[str] = set()

        for page in range(1, pages + 1):
            if len(results) >= search.max_per_source:
                break
            params: dict[str, int] = {"page": page}
            if search.remote_only:
                params["rf"] = 1
            try:
                payload = ctx.client.get_json(FEED_URL, params=params)
                data = payload.get("data") or []
            except Exception as exc:
                errors.append(f"page {page}: {exc}")
                logger.warning("Geekjob: ошибка загрузки страницы %d: %s", page, exc)
                break

            if not data:
                break

            for item in data:
                if len(results) >= search.max_per_source:
                    break
                ext_id = str(item.get("id") or "").strip()
                if not ext_id or ext_id in seen_ids:
                    continue

                title = str(item.get("position") or "Без названия").strip()
                tags_str = " ".join(str(x) for x in (item.get("tags") or []) if x)
                if not matches_keywords(f"{title} {tags_str}", compiled):
                    continue

                seen_ids.add(ext_id)
                company = str((item.get("company") or {}).get("name") or "Не указана").strip()
                salary_raw = str(item.get("salary") or "").strip()
                parsed_sal = parse_salary_range(salary_raw, rates=ctx.currency_rates)
                city = str(item.get("city") or "").strip()
                fmt_obj = item.get("jobFormat") or {}
                is_remote = bool(item.get("remote") or fmt_obj.get("remote"))
                is_inhouse = bool(fmt_obj.get("inhouse"))

                if is_remote and city:
                    location = f"{city} (Удалённо)"
                elif is_remote:
                    location = "Удалённо"
                elif city and is_inhouse:
                    location = f"{city} (Офис)"
                else:
                    location = city or "Не указан"

                pub_obj = item.get("log") or {}
                published_at = str(pub_obj.get("modify") or "").strip()
                vacancy_url = f"https://geekjob.ru/vacancy/{ext_id}"

                desc_parts = [f"Позиция: {title}", f"Компания: {company}", f"Формат: {location}"]
                if tags_str:
                    desc_parts.append(f"Теги: {tags_str}")
                if item.get("level"):
                    desc_parts.append(f"Уровень: {item['level']}")

                results.append(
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

        logger.info("Geekjob: собрано %d вакансий (проверено до %d стр.)", len(results), pages)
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
                    desc_el = (
                        soup.select_one("#vacancy-description")
                        or soup.select_one(".vacancy-description")
                        or soup.select_one("article")
                    )
                    if desc_el:
                        full_text = clean_html(str(desc_el), max_len=20000, preserve_newlines=True)
                        if len(full_text) > len(vacancy.description):
                            vacancy.description = full_text
                vacancy.hydrated = True
                vacancy.enrich_derived_fields(ctx.currency_rates)
        except Exception as exc:
            logger.debug("Geekjob hydrate(%s) ошибка: %s", vacancy.external_id, exc)
        return vacancy
