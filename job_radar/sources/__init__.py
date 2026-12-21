"""Пакет подключаемых источников вакансий."""

from job_radar.sources.base import BaseSource, SourceContext, SourceFetchResult, Vacancy
from job_radar.sources.registry import (
    ensure_builtin_sources_loaded,
    get_source,
    list_registered_sources,
    register_source,
)

__all__ = [
    "BaseSource",
    "SourceContext",
    "SourceFetchResult",
    "Vacancy",
    "ensure_builtin_sources_loaded",
    "get_source",
    "list_registered_sources",
    "register_source",
]
