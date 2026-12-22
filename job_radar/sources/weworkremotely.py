"""Сборщик зарубежных удалённых вакансий с WeWorkRemotely.com (публичный RSS-фид без авторизации)."""

from __future__ import annotations

import hashlib
import logging
import xml.etree.ElementTree as ET

from job_radar.normalization import (
    clean_html,
    expand_keywords_for_en_sources,
    matches_keywords,
    parse_salary_range,
)
from job_radar.sources.base import BaseSource, SourceContext, Vacancy
from job_radar.sources.registry import register_source

logger = logging.getLogger(__name__)

RSS_URL = "https://weworkremotely.com/remote-jobs.rss"


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _child_text(elem: ET.Element, name: str) -> str:
    target = name.lower()
    for ch in elem:
        if _local_tag(ch.tag) == target and ch.text:
            return ch.text.strip()
    return ""


def _split_wwr_title(raw_title: str, explicit_company: str = "") -> tuple[str, str]:
    clean_t = (raw_title or "").strip()
    comp = (explicit_company or "").strip()
    if comp:
        prefix = f"{comp}:"
        if clean_t.lower().startswith(prefix.lower()):
            clean_t = clean_t[len(prefix) :].strip()
        return clean_t or "Без названия", comp
    if ": " in clean_t:
        left, right = clean_t.split(": ", 1)
        if left.strip() and right.strip() and len(left.strip()) <= 80:
            return right.strip(), left.strip()
    return clean_t or "Без названия", "WeWorkRemotely"


def parse_weworkremotely_rss(
    xml_text: str,
    keywords: list[str],
    max_items: int,
    currency_rates: dict[str, float] | None = None,
) -> list[Vacancy]:
    """Разбирает RSS XML WeWorkRemotely через ElementTree с мягким RU->EN fallback."""
    raw = (xml_text or "").strip()
    if not raw:
        return []
    root = ET.fromstring(raw)

    compiled, all_cyrillic = expand_keywords_for_en_sources(keywords)
    matched_results: list[Vacancy] = []
    fallback_results: list[Vacancy] = []
    cap = max(1, int(max_items or 50))

    items = [el for el in root.iter() if _local_tag(el.tag) == "item"]
    for item_el in items:
        raw_title = _child_text(item_el, "title")
        link = _child_text(item_el, "link")
        guid = _child_text(item_el, "guid")
        if not raw_title and not link:
            continue

        explicit_comp = _child_text(item_el, "company")
        title, company = _split_wwr_title(raw_title, explicit_comp)
        url = link or (guid if guid.startswith("http") else "")
        ext_seed = guid or url or f"{company}:{title}"
        ext_id = (
            ext_seed.rstrip("/").rsplit("/", 1)[-1]
            if ext_seed.startswith("http")
            else ext_seed
        ).strip()
        if not ext_id or len(ext_id) > 80:
            ext_id = hashlib.sha1(ext_seed.encode("utf-8")).hexdigest()[:16]

        region = _child_text(item_el, "region") or "Worldwide"
        category = _child_text(item_el, "category")
        job_type = _child_text(item_el, "type")
        tags = ", ".join(x for x in (category, job_type) if x)
        pub_date = _child_text(item_el, "pubdate")
        desc_html = _child_text(item_el, "description")
        desc = clean_html(desc_html, max_len=3200, preserve_newlines=True)

        parsed_sal = parse_salary_range(
            desc,
            currency_hint="USD",
            rates=currency_rates,
            require_salary_context=True,
        )
        location = f"Remote ({region})" if "remote" not in region.lower() else region

        vac = Vacancy(
            source="weworkremotely",
            external_id=ext_id,
            title=title,
            company=company,
            url=url or f"https://weworkremotely.com/remote-jobs/{ext_id}",
            salary=parsed_sal.display,
            salary_min_norm=parsed_sal.min_rub,
            salary_max_norm=parsed_sal.max_rub,
            salary_currency=parsed_sal.currency,
            location=location,
            published_at=pub_date,
            description=(f"Category: {tags}\n{desc}" if tags else desc)[:3400],
            hydrated=True,
        )

        searchable = f"{title} {company} {tags} {desc}"
        if matches_keywords(searchable, compiled):
            matched_results.append(vac)
            if len(matched_results) >= cap:
                break
        elif all_cyrillic and len(fallback_results) < min(cap, 15):
            fallback_results.append(vac)

    return matched_results if matched_results else fallback_results


@register_source("weworkremotely")
class WeWorkRemotelySource(BaseSource):
    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        search = ctx.profile.search
        keywords = search.tg_keywords or search.queries
        try:
            resp = ctx.client.get(RSS_URL)
            resp.raise_for_status()
            xml_text = resp.text
        except Exception as exc:
            logger.warning("WeWorkRemotely: ошибка загрузки RSS: %s", exc)
            return [], [str(exc)]

        try:
            results = parse_weworkremotely_rss(
                xml_text,
                keywords,
                search.max_per_source,
                ctx.currency_rates,
            )
        except ET.ParseError as exc:
            logger.warning("WeWorkRemotely: некорректный XML RSS: %s", exc)
            return [], [f"RSS XML error: {exc}"]

        logger.info("WeWorkRemotely: собрано %d вакансий", len(results))
        return results, []
