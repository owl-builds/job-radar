"""Плагинный реестр источников вакансий."""

from __future__ import annotations

from collections.abc import Callable

from job_radar.sources.base import BaseSource

_SOURCE_REGISTRY: dict[str, type[BaseSource]] = {}


def register_source(name: str) -> Callable[[type[BaseSource]], type[BaseSource]]:
    """Декоратор регистрации класса-источника по имени."""

    def decorator(cls: type[BaseSource]) -> type[BaseSource]:
        cls.name = name
        _SOURCE_REGISTRY[name] = cls
        return cls

    return decorator


def get_source(name: str) -> BaseSource | None:
    cls = _SOURCE_REGISTRY.get(name)
    return cls() if cls is not None else None


def list_registered_sources() -> list[str]:
    return sorted(_SOURCE_REGISTRY.keys())


def ensure_builtin_sources_loaded() -> None:
    """Импортирует все встроенные коннекторы, чтобы заполнить реестр."""
    from job_radar.sources import (  # noqa: F401
        geekjob,
        getmatch,
        habr,
        hh,
        rabota,
        remoteok,
        remotive,
        superjob,
        telegram_channels,
    )
