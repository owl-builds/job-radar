"""Сборщик вакансий с Getmatch.ru (публичный JSON API с пагинацией)."""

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

API_URL = "https://getmatch.ru/api/offers"


@register_source("getmatch")
class GetmatchSource(BaseSource):
    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        search = ctx.profile.search
        keywords = search.tg_keywords or search.queries
        compiled = compile_keyword_patterns(keywords)
        pages = ctx.profile.sources.getmatch_pages
        page_size = 50

        results: list[Vacancy] = []
        errors: list[str] = []
        seen_ids: set[str] = set()

        for page_idx in range(pages):
            if len(results) >= search.max_per_source:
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

            for item in offers:
                if len(results) >= search.max_per_source:
                    break
                ext_id = str(item.get("id") or "").strip()
                if not ext_id or ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)

                title = str(item.get("position") or "").strip()
                stack = " ".join(str(t) for t in (item.get("stack") or []))
                # Фильтруем по заголовку + стеку (чтобы случайное слово в длинном тексте не тянуло чужой стек)
                if not matches_keywords(f"{title} {stack}", compiled):
                    continue
                desc = clean_html(str(item.get("offer_description") or ""), max_len=2800)

                is_remote = "remote" in str(item.get("remote_options") or "").lower()
                if search.remote_only and not is_remote:
                    continue

                company = str(item.get("company_name") or "Не указана").strip()
                url_path = str(item.get("url") or f"/vacancies/{ext_id}")
                full_url = url_path if url_path.startswith("http") else f"https://getmatch.ru{url_path}"
                cities = ", ".join(item.get("cities") or [])
                location = f"Удалённо ({cities})" if (is_remote and cities) else ("Удалённо" if is_remote else (cities or "Не указан"))

                parsed_sal = parse_salary_range(
                    raw_from=item.get("salary_display_from"),
                    raw_to=item.get("salary_display_to"),
                    currency_hint=str(item.get("salary_currency") or "RUB"),
                    rates=ctx.currency_rates,
                )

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
                        description=f"Стек: {stack}. {desc}"[:3200],
                        hydrated=bool(desc),
                    )
                )

        logger.info("Getmatch: собрано %d вакансий", len(results))
        return results, errors
