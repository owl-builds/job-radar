"""Базовые модели вакансии, контекста сбора и абстрактного коннектора источника."""

from __future__ import annotations

import json
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from bs4 import BeautifulSoup

from job_radar.config_schema import ProfileConfig
from job_radar.http_client import HttpClient
from job_radar.normalization import clean_html, extract_contacts, parse_salary_range

logger = logging.getLogger(__name__)


@dataclass
class Vacancy:
    source: str
    external_id: str
    title: str
    company: str
    url: str
    salary: str = "Не указана"
    salary_min_norm: int | None = None
    salary_max_norm: int | None = None
    salary_currency: str = ""
    location: str = "Не указан"
    published_at: str = ""
    description: str = ""
    contacts: str = ""
    has_test: bool = False
    hydrated: bool = False
    raw_meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "external_id": self.external_id,
            "title": self.title,
            "company": self.company,
            "url": self.url,
            "salary": self.salary,
            "salary_min_norm": self.salary_min_norm,
            "salary_max_norm": self.salary_max_norm,
            "salary_currency": self.salary_currency,
            "location": self.location,
            "published_at": self.published_at,
            "description": self.description,
            "contacts": self.contacts,
            "has_test": bool(self.has_test),
        }

    def enrich_derived_fields(self, currency_rates: dict[str, float]) -> None:
        """Вычисляет нормализованную зарплату и извлекает контакты из текста."""
        if self.salary_min_norm is None and self.salary_max_norm is None:
            parsed = parse_salary_range(
                self.salary if self.salary not in ("Не указана", "См. описание", "См. пост") else "",
                rates=currency_rates,
            )
            if parsed.min_rub or parsed.max_rub:
                self.salary_min_norm = parsed.min_rub
                self.salary_max_norm = parsed.max_rub
                self.salary_currency = parsed.currency
                if self.salary in ("Не указана", "См. описание", "См. пост", ""):
                    self.salary = parsed.display

        own_ch = self.source.replace("tg:", "") if self.source.startswith("tg:") else ""
        found_contacts = extract_contacts(f"{self.description}\n{self.salary}", own_channel=own_ch)
        if found_contacts:
            self.contacts = ", ".join(found_contacts)


@dataclass
class SourceContext:
    profile: ProfileConfig
    client: HttpClient
    hh_access_token: str = ""
    currency_rates: dict[str, float] = field(default_factory=dict)


@dataclass
class SourceFetchResult:
    source_name: str
    items: list[Vacancy] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    duration_ms: int = 0


class BaseSource(ABC):
    """Единый контракт для всех подключаемых источников вакансий."""

    name: str = ""

    @abstractmethod
    def _collect(self, ctx: SourceContext) -> tuple[list[Vacancy], list[str]]:
        """Внутренняя логика сбора: возвращает (список вакансий, список ошибок)."""

    def fetch(self, ctx: SourceContext) -> SourceFetchResult:
        started = time.perf_counter()
        try:
            items, errors = self._collect(ctx)
        except Exception as exc:
            logger.warning("Источник '%s': критическая ошибка сбора: %s", self.name, exc)
            items, errors = [], [str(exc)]
        duration_ms = int((time.perf_counter() - started) * 1000)
        for vac in items:
            vac.enrich_derived_fields(ctx.currency_rates)
        return SourceFetchResult(
            source_name=self.name,
            items=items,
            errors=errors,
            duration_ms=duration_ms,
        )

    def hydrate(self, vacancy: Vacancy, ctx: SourceContext) -> Vacancy:
        """Опциональная дозагрузка полной карточки вакансии (описание, стек, компания, ЗП)."""
        return vacancy


def extract_json_ld_job_posting(html_text: str) -> dict[str, Any] | None:
    """Извлекает структурированный объект schema.org JobPosting из HTML-страницы."""
    soup = BeautifulSoup(html_text, "html.parser")
    for script in soup.find_all("script", type="application/ld+json"):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        candidates = data if isinstance(data, list) else [data]
        for node in candidates:
            if not isinstance(node, dict):
                continue
            if node.get("@type") == "JobPosting":
                return node
            graph = node.get("@graph")
            if isinstance(graph, list):
                for item in graph:
                    if isinstance(item, dict) and item.get("@type") == "JobPosting":
                        return item
    return None


def apply_json_ld_to_vacancy(vacancy: Vacancy, jp: dict[str, Any], rates: dict[str, float]) -> None:
    """Обогащает Vacancy полями из schema.org JobPosting."""
    org = jp.get("hiringOrganization")
    if isinstance(org, dict) and org.get("name"):
        vacancy.company = str(org["name"]).strip()
    elif isinstance(org, str) and org.strip():
        vacancy.company = org.strip()

    desc = jp.get("description")
    if desc:
        cleaned = clean_html(str(desc), max_len=20000, preserve_newlines=True)
        if len(cleaned) > len(vacancy.description):
            vacancy.description = cleaned

    date_posted = jp.get("datePosted")
    if date_posted and not vacancy.published_at:
        vacancy.published_at = str(date_posted).strip()

    base_sal = jp.get("baseSalary")
    if isinstance(base_sal, dict):
        curr = str(base_sal.get("currency") or "RUB")
        val = base_sal.get("value")
        if isinstance(val, dict):
            parsed = parse_salary_range(
                raw_from=val.get("minValue") or val.get("value"),
                raw_to=val.get("maxValue"),
                currency_hint=curr,
                rates=rates,
            )
            if parsed.min_rub or parsed.max_rub:
                vacancy.salary = parsed.display
                vacancy.salary_min_norm = parsed.min_rub
                vacancy.salary_max_norm = parsed.max_rub
                vacancy.salary_currency = parsed.currency

    job_loc = jp.get("jobLocation")
    if isinstance(job_loc, list) and job_loc:
        job_loc = job_loc[0]
    if isinstance(job_loc, dict):
        addr = job_loc.get("address")
        if isinstance(addr, dict):
            city = str(addr.get("addressLocality") or addr.get("addressRegion") or "").strip()
            if city and vacancy.location in ("РФ", "Не указан", "Удалённо / РФ"):
                vacancy.location = f"Удалённо ({city})" if "удалён" in vacancy.location.lower() else city
