"""Валидация конфигурации (Pydantic v2), загрузка .env и автомиграция legacy config.yaml (v1)."""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator, model_validator

logger = logging.getLogger(__name__)

DEFAULT_CURRENCY_RATES: dict[str, float] = {
    "RUB": 1.0,
    "RUR": 1.0,
    "KZT": 0.19,
    "USD": 95.0,
    "EUR": 103.0,
    "BYN": 29.0,
    "UZS": 0.0075,
}

DEFAULT_TELEGRAM_MARKERS: list[str] = [
    "ваканс",
    "#вакансия",
    "#job",
    "#работа",
    "ищем",
    "ищу ",
    "требуется",
    "нужен ",
    "нужна ",
    "вилка",
    "зарплат",
    "резюме",
    "отклик",
    "оклад",
    "удалён",
    "удален",
    "компания",
    "проект",
    "hiring",
    "looking for",
    "salary",
    "remote",
    "₽",
    "руб",
    "₸",
    "тг",
    "$",
    "€",
]


def resolve_base_dir() -> Path:
    """Определяет корень проекта (устойчиво к PyInstaller и запуску из любой директории)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


LLMProviderKind = Literal["gemini", "mistral", "groq", "openrouter", "openai", "deepseek", "ollama", "custom"]
GenderMode = Literal["auto", "female", "male", "neutral"]
TargetMarket = Literal["ru", "cis", "global_en"]
TargetLanguage = Literal["ru", "en"]
ProfessionDomain = Literal["general", "it", "business_ved", "creative"]

DEFAULT_GEMINI_MODEL_NAME = "gemini-3.5-flash-lite"

# Единый справочник поддерживаемых LLM-провайдеров: метаданные, дефолтные URL, модели и ссылки на ключи
LLM_PROVIDER_CATALOG: dict[str, dict[str, Any]] = {
    "gemini": {
        "label": "Google Gemini (бесплатно)",
        "transport": "gemini",
        "default_base_url": "",
        "default_model": "gemini-3.5-flash-lite",
        "models": [
            "gemini-3.5-flash-lite",
        ],
        "default_api_key_env": "GEMINI_API_KEY",
        "requires_key": True,
        "key_url": "https://aistudio.google.com/apikey",
        "key_link_text": "получить бесплатный ключ Google AI Studio ↗",
    },
    "mistral": {
        "label": "Mistral AI",
        "transport": "openai_compatible",
        "default_base_url": "https://api.mistral.ai/v1",
        "default_model": "mistral-medium-latest",
        "models": [
            "mistral-large-latest",
            "mistral-medium-latest",
            "mistral-small-latest",
            "open-mistral-nemo",
        ],
        "default_api_key_env": "MISTRAL_API_KEY",
        "requires_key": True,
        "key_url": "https://console.mistral.ai/api-keys",
        "key_link_text": "получить ключ Mistral La Plateforme ↗",
    },
    "groq": {
        "label": "Groq",
        "transport": "openai_compatible",
        "default_base_url": "https://api.groq.com/openai/v1",
        "default_model": "llama-3.1-8b-instant",
        "models": [
            "llama-3.1-8b-instant",
            "qwen/qwen3-32b",
        ],
        "default_api_key_env": "GROQ_API_KEY",
        "requires_key": True,
        "key_url": "https://console.groq.com/keys",
        "key_link_text": "получить бесплатный ключ Groq Console ↗",
    },
    "openrouter": {
        "label": "OpenRouter",
        "transport": "openai_compatible",
        "default_base_url": "https://openrouter.ai/api/v1",
        "default_model": "google/gemini-2.5-flash",
        "models": [
            "google/gemini-2.5-flash",
            "meta-llama/llama-3.3-70b-instruct:free",
            "deepseek/deepseek-chat-v3-0324:free",
        ],
        "default_api_key_env": "OPENROUTER_API_KEY",
        "requires_key": True,
        "key_url": "https://openrouter.ai/keys",
        "key_link_text": "получить ключ OpenRouter ↗",
    },
    "openai": {
        "label": "OpenAI",
        "transport": "openai_compatible",
        "default_base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "models": [
            "gpt-4o-mini",
            "gpt-4.1-mini",
            "gpt-4o",
        ],
        "default_api_key_env": "OPENAI_API_KEY",
        "requires_key": True,
        "key_url": "https://platform.openai.com/api-keys",
        "key_link_text": "получить ключ OpenAI Platform ↗",
    },
    "deepseek": {
        "label": "DeepSeek",
        "transport": "openai_compatible",
        "default_base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "models": [
            "deepseek-chat",
            "deepseek-reasoner",
        ],
        "default_api_key_env": "DEEPSEEK_API_KEY",
        "requires_key": True,
        "key_url": "https://platform.deepseek.com/api_keys",
        "key_link_text": "получить ключ DeepSeek Platform ↗",
    },
    "ollama": {
        "label": "Ollama (локально)",
        "transport": "openai_compatible",
        "default_base_url": "http://localhost:11434/v1",
        "default_model": "qwen2.5:7b",
        "models": [
            "qwen2.5:7b",
            "llama3.1:8b",
            "gemma3:4b",
        ],
        "default_api_key_env": "OLLAMA_API_KEY",
        "requires_key": False,
        "key_url": "",
        "key_link_text": "локальный или кастомный endpoint (ключ при необходимости)",
    },
    "custom": {
        "label": "Свой OpenAI-compatible",
        "transport": "openai_compatible",
        "default_base_url": "",
        "default_model": "",
        "models": [],
        "default_api_key_env": "LLM_API_KEY",
        "requires_key": False,
        "key_url": "",
        "key_link_text": "локальный или кастомный endpoint (ключ при необходимости)",
    },
}


def infer_provider_kind(provider: str, base_url: str = "") -> LLMProviderKind:
    """Определяет нормализованный ключ провайдера (gemini/mistral/groq/openrouter/openai/deepseek/ollama/custom)."""
    low = str(provider or "").strip().lower()
    if low in ("gemini", "mistral", "groq", "openrouter", "openai", "deepseek", "ollama"):
        return low  # type: ignore[return-value]
    if "gemini" in low:
        return "gemini"
    url_low = str(base_url or "").strip().lower()
    if "mistral.ai" in url_low or "mistral" in low:
        return "mistral"
    if "groq.com" in url_low or "groq" in low:
        return "groq"
    if "openrouter.ai" in url_low or "openrouter" in low:
        return "openrouter"
    if "deepseek.com" in url_low or "deepseek" in low:
        return "deepseek"
    if "api.openai.com" in url_low or low == "openai":
        return "openai"
    if "11434" in url_low or "ollama" in url_low or "ollama" in low:
        return "ollama"
    return "custom"


def default_api_key_env_for_provider(provider: str) -> str:
    """Возвращает стандартное имя переменной .env для выбранного провайдера."""
    kind = infer_provider_kind(provider)
    return str(LLM_PROVIDER_CATALOG[kind]["default_api_key_env"])


def default_base_url_for_provider(provider: str) -> str:
    """Возвращает стандартный Base URL для выбранного провайдера."""
    kind = infer_provider_kind(provider)
    return str(LLM_PROVIDER_CATALOG[kind]["default_base_url"])


def default_model_for_provider(provider: str) -> str:
    """Возвращает рекомендуемую модель по умолчанию для выбранного провайдера."""
    kind = infer_provider_kind(provider)
    return str(LLM_PROVIDER_CATALOG[kind]["default_model"])


class LLMProviderConfig(BaseModel):
    provider: Literal["gemini", "openai_compatible"] = "gemini"
    model: str = DEFAULT_GEMINI_MODEL_NAME
    api_key_env: str = "GEMINI_API_KEY"
    base_url: str = ""
    rpm_limit: float = Field(default=15.0, ge=0.0)
    timeout_sec: int = Field(default=45, ge=5, le=300)
    temperature: float = Field(default=0.25, ge=0.0, le=1.5)
    max_retries: int = Field(default=3, ge=1, le=10)
    entry_id: str = ""
    provider_name: str = ""
    allow_empty_key: bool = False
    strict_key_env: bool = False

    @model_validator(mode="after")
    def enforce_gemini_flash_lite(self) -> LLMProviderConfig:
        if self.provider == "gemini" or (self.provider_name or "").strip().lower() == "gemini":
            self.model = DEFAULT_GEMINI_MODEL_NAME
        return self

    def resolve_api_key(self) -> str:
        """Извлекает API-ключ из окружения с учётом запасных переменных (или строго по api_key_env)."""
        if self.api_key_env:
            val = os.getenv(self.api_key_env, "").strip()
            if val:
                return val
            if self.strict_key_env:
                return ""
        if self.provider == "gemini":
            return os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("LLM_API_KEY", "").strip()
        return os.getenv("LLM_API_KEY", "").strip() or os.getenv("OPENAI_API_KEY", "").strip()


class LLMProviderEntry(BaseModel):
    """Запись одного провайдера в упорядоченной цепочке LLM (основной + резервы)."""

    id: str = "primary"
    provider: LLMProviderKind = "gemini"
    model: str = DEFAULT_GEMINI_MODEL_NAME
    api_key_env: str = ""
    base_url: str = ""
    enabled: bool = True
    rpm_limit: float = Field(default=15.0, ge=0.0)
    timeout_sec: int = Field(default=45, ge=5, le=300)
    temperature: float = Field(default=0.25, ge=0.0, le=1.5)
    max_retries: int = Field(default=3, ge=1, le=10)

    @field_validator("id", mode="before")
    @classmethod
    def clean_entry_id(cls, v: Any) -> str:
        raw = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(v or "").strip()).strip("_")
        return raw or "primary"

    @field_validator("provider", mode="before")
    @classmethod
    def normalize_provider(cls, v: Any) -> str:
        low = str(v or "").strip().lower()
        if low in ("gemini", "mistral", "groq", "openrouter", "openai", "deepseek", "ollama", "custom"):
            return low
        return infer_provider_kind(low)

    @model_validator(mode="after")
    def fill_defaults(self) -> LLMProviderEntry:
        # Уточняем custom -> конкретный провайдер по base_url, если задан известный URL
        if self.provider == "custom" and self.base_url:
            inferred = infer_provider_kind("custom", self.base_url)
            if inferred != "custom":
                self.provider = inferred
        self.base_url = (self.base_url or "").strip()
        if not self.base_url and self.provider != "gemini":
            self.base_url = default_base_url_for_provider(self.provider)
        if self.provider == "gemini":
            self.base_url = ""
            self.model = DEFAULT_GEMINI_MODEL_NAME
        else:
            self.model = (self.model or "").strip() or default_model_for_provider(self.provider)
        self.api_key_env = (self.api_key_env or "").strip()
        if not self.api_key_env:
            self.api_key_env = default_api_key_env_for_provider(self.provider)
        return self

    def requires_api_key(self) -> bool:
        """Возвращает False для ollama и custom (где ключ может быть не нужен)."""
        return self.provider not in ("ollama", "custom")

    def resolve_api_key(self) -> str:
        """Извлекает API-ключ записи из окружения (не подставляя чужой ключ для резервных env-переменных)."""
        if self.api_key_env:
            val = os.getenv(self.api_key_env, "").strip()
            if val:
                return val
            default_env = default_api_key_env_for_provider(self.provider)
            # Если задана выделенная переменная (например GEMINI_API_KEY_2 или LLM_BACKUP_1_KEY) — не фолбечимся на чужую
            if self.api_key_env != default_env or self.id != "primary":
                return ""
        if self.provider == "gemini":
            return os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("LLM_API_KEY", "").strip()
        if self.provider == "openai":
            return os.getenv("OPENAI_API_KEY", "").strip() or os.getenv("LLM_API_KEY", "").strip()
        return os.getenv(default_api_key_env_for_provider(self.provider), "").strip() or os.getenv(
            "LLM_API_KEY", ""
        ).strip()

    def to_provider_config(self) -> LLMProviderConfig:
        """Конвертирует запись цепочки в транспортную конфигурацию LLMProviderConfig."""
        transport: Literal["gemini", "openai_compatible"] = "gemini" if self.provider == "gemini" else "openai_compatible"
        default_env = default_api_key_env_for_provider(self.provider)
        strict_env = bool(self.api_key_env and (self.api_key_env != default_env or self.id != "primary"))
        return LLMProviderConfig(
            provider=transport,
            model=self.model,
            api_key_env=self.api_key_env or default_env,
            base_url="" if transport == "gemini" else (self.base_url or default_base_url_for_provider(self.provider)),
            rpm_limit=self.rpm_limit,
            timeout_sec=self.timeout_sec,
            temperature=self.temperature,
            max_retries=self.max_retries,
            entry_id=self.id,
            provider_name=self.provider,
            allow_empty_key=not self.requires_api_key(),
            strict_key_env=strict_env,
        )


def _entry_from_legacy_provider_config(cfg: LLMProviderConfig, entry_id: str) -> LLMProviderEntry:
    kind = infer_provider_kind(cfg.provider_name or cfg.provider, cfg.base_url)
    return LLMProviderEntry(
        id=entry_id,
        provider=kind,
        model=cfg.model or default_model_for_provider(kind),
        api_key_env=cfg.api_key_env or default_api_key_env_for_provider(kind),
        base_url=cfg.base_url or default_base_url_for_provider(kind),
        enabled=True,
        rpm_limit=cfg.rpm_limit,
        timeout_sec=cfg.timeout_sec,
        temperature=cfg.temperature,
        max_retries=cfg.max_retries,
    )


class LLMConfig(BaseModel):
    primary: LLMProviderConfig = Field(default_factory=LLMProviderConfig)
    fallbacks: list[LLMProviderConfig] = Field(default_factory=list)
    providers: list[LLMProviderEntry] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def accept_legacy_flat_fields(cls, data: Any) -> Any:
        """Поддерживает устаревшие плоские поля primary_provider / primary_model / fallback_providers."""
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        has_legacy_flat = any(k in raw for k in ("primary_provider", "primary_model", "fallback_providers"))
        if has_legacy_flat and not raw.get("providers"):
            prim_dict = dict(raw.get("primary") or {})
            if raw.get("primary_provider") and "provider" not in prim_dict:
                kind = infer_provider_kind(str(raw["primary_provider"]), str(prim_dict.get("base_url") or ""))
                prim_dict["provider"] = "gemini" if kind == "gemini" else "openai_compatible"
                prim_dict["provider_name"] = kind
                if kind != "gemini" and not prim_dict.get("base_url"):
                    prim_dict["base_url"] = default_base_url_for_provider(kind)
                if not prim_dict.get("api_key_env"):
                    prim_dict["api_key_env"] = default_api_key_env_for_provider(kind)
            if raw.get("primary_model") and "model" not in prim_dict:
                prim_dict["model"] = str(raw["primary_model"]).strip()
            raw["primary"] = prim_dict

            fb_raw = raw.get("fallback_providers")
            if isinstance(fb_raw, list) and not raw.get("fallbacks"):
                converted_fbs: list[dict[str, Any]] = []
                for item in fb_raw:
                    if isinstance(item, str) and item.strip():
                        kind = infer_provider_kind(item.strip())
                        converted_fbs.append(
                            {
                                "provider": "gemini" if kind == "gemini" else "openai_compatible",
                                "provider_name": kind,
                                "model": default_model_for_provider(kind),
                                "api_key_env": default_api_key_env_for_provider(kind),
                                "base_url": default_base_url_for_provider(kind),
                            }
                        )
                    elif isinstance(item, dict):
                        it = dict(item)
                        kind = infer_provider_kind(str(it.get("provider") or ""), str(it.get("base_url") or ""))
                        it["provider"] = "gemini" if kind == "gemini" else "openai_compatible"
                        it.setdefault("provider_name", kind)
                        it.setdefault("model", default_model_for_provider(kind))
                        it.setdefault("api_key_env", default_api_key_env_for_provider(kind))
                        it.setdefault("base_url", default_base_url_for_provider(kind))
                        converted_fbs.append(it)
                raw["fallbacks"] = converted_fbs
        return raw

    @model_validator(mode="after")
    def sync_primary_from_providers(self) -> LLMConfig:
        if self.providers:
            first_active = next((p for p in self.providers if p.enabled), self.providers[0])
            self.primary = first_active.to_provider_config()
        return self

    def resolved_providers(self) -> list[LLMProviderEntry]:
        """Возвращает упорядоченную цепочку провайдеров (из providers или автоматически из legacy-полей)."""
        if self.providers:
            return list(self.providers)
        chain = [_entry_from_legacy_provider_config(self.primary, "primary")]
        for idx, fb in enumerate(self.fallbacks, start=1):
            chain.append(_entry_from_legacy_provider_config(fb, f"backup_{idx}"))
        return chain


class HttpConfig(BaseModel):
    user_agent: str = "Otklik/4.0"
    browser_user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    timeout_sec: int = Field(default=15, ge=3, le=120)
    max_workers: int = Field(default=6, ge=1, le=24)
    per_host_delay_sec: float = Field(default=0.25, ge=0.0, le=10.0)
    proxy: str = ""

    def resolve_proxy(self) -> str:
        return (
            self.proxy.strip()
            or os.getenv("HTTPS_PROXY", "").strip()
            or os.getenv("HTTP_PROXY", "").strip()
        )


class DeliveryConfig(BaseModel):
    max_telegram_cards: int = Field(default=10, ge=1, le=50)
    quiet_hours: list[int] = Field(default_factory=list)
    health_alert_threshold: int = Field(default=3, ge=0, le=20)
    export_limit: int = Field(default=2000, ge=50, le=50000)

    @field_validator("quiet_hours")
    @classmethod
    def validate_quiet_hours(cls, v: list[int]) -> list[int]:
        if not v:
            return []
        if len(v) != 2 or not all(0 <= h <= 23 for h in v):
            raise ValueError("quiet_hours должен быть пустым или содержать 2 часа [start, end] от 0 до 23")
        return v


class FilterConfig(BaseModel):
    queries: list[str] = Field(default_factory=list)
    fulltext_queries: list[str] = Field(default_factory=list)
    tg_keywords: list[str] = Field(default_factory=list)
    stop_words_title: list[str] = Field(default_factory=list)
    stop_words_description: list[str] = Field(default_factory=list)
    company_blacklist: list[str] = Field(default_factory=list)
    remote_only: bool = False
    allowed_office_cities: list[str] = Field(default_factory=list)
    area_ids: list[str] = Field(default_factory=list)
    min_salary: int | None = Field(default=None, ge=0)
    salary_currency: str = "RUB"
    max_age_days: int = Field(default=14, ge=0, le=365)
    max_per_source: int = Field(default=60, ge=1, le=500)
    fuzzy_dedup_threshold: int = Field(default=88, ge=0, le=100)
    hydrate_top_n: int = Field(default=50, ge=0, le=300)

    @model_validator(mode="before")
    @classmethod
    def merge_exclude_companies_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("exclude_companies"):
            raw = dict(data)
            ex = raw.get("exclude_companies")
            ex_list = [str(x).strip() for x in (ex if isinstance(ex, list) else str(ex).replace("\n", ",").split(",")) if str(x).strip()]
            base = raw.get("company_blacklist") or []
            base_list = [str(x).strip() for x in (base if isinstance(base, list) else str(base).replace("\n", ",").split(",")) if str(x).strip()]
            merged: list[str] = []
            seen: set[str] = set()
            for item in [*base_list, *ex_list]:
                low = item.lower()
                if low not in seen:
                    seen.add(low)
                    merged.append(item)
            raw["company_blacklist"] = merged
            return raw
        return data

    @field_validator(
        "queries",
        "fulltext_queries",
        "tg_keywords",
        "stop_words_title",
        "stop_words_description",
        "company_blacklist",
        "allowed_office_cities",
        "area_ids",
        mode="before",
    )
    @classmethod
    def clean_str_list(cls, v: Any) -> list[str]:
        if not v:
            return []
        return [str(x).strip() for x in v if str(x).strip()]


class ScoringConfig(BaseModel):
    min_score: int = Field(default=60, ge=0, le=100)
    max_ai_per_run: int = Field(default=40, ge=1, le=500)
    batch_size: int = Field(default=6, ge=1, le=15)
    generate_cover_letter: bool = True
    extract_red_flags: bool = True
    strict_precheck: bool = True
    max_ai_retries: int = Field(default=3, ge=1, le=10)


_REMOVED_SOURCES: frozenset[str] = frozenset({"superjob"})


class SourcesConfig(BaseModel):
    enabled: dict[str, bool] = Field(
        default_factory=lambda: {
            "habr": True,
            "geekjob": True,
            "getmatch": True,
            "telegram": True,
            "hh": True,
            "hh_kz": False,
            "zarplata": True,
            "rabota": True,
            "remotive": False,
            "remoteok": False,
            "arbeitnow": False,
            "jobicy": False,
            "weworkremotely": False,
        }
    )
    telegram_channels: list[str] = Field(default_factory=list)
    telegram_job_markers: list[str] = Field(default_factory=list)
    telegram_max_per_channel: int = Field(default=8, ge=1, le=50)
    geekjob_pages: int = Field(default=3, ge=1, le=10)
    getmatch_pages: int = Field(default=3, ge=1, le=10)

    @field_validator("enabled", mode="before")
    @classmethod
    def drop_removed_sources(cls, v: Any) -> Any:
        if not isinstance(v, dict):
            return v
        out: dict[str, bool] = {}
        for k, val in v.items():
            key = str(k).strip()
            low = key.lower()
            if low in _REMOVED_SOURCES:
                continue
            if low == "telegram_channels":
                out.setdefault("telegram", bool(val))
                continue
            out[key] = bool(val)
        return out

    @field_validator("telegram_channels", mode="before")
    @classmethod
    def clean_channels(cls, v: Any) -> list[str]:
        if not v:
            return []
        return [str(ch).strip().lstrip("@") for ch in v if str(ch).strip()]


_CYR_TRANSLIT_MAP: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def sanitize_profile_id(value: str) -> str:
    """Приводит идентификатор профиля к безопасному ASCII slug [a-z0-9_-]."""
    low = str(value or "").strip().lower()
    translit = "".join(_CYR_TRANSLIT_MAP.get(ch, ch) for ch in low)
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", translit)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_-")
    return cleaned


class SkillTiers(BaseModel):
    """Карта честности кандидата: строгое разделение реального опыта руками, AI-assisted стека и запрещённых заявлений."""

    hands_on_experience: list[str] = Field(default_factory=list)
    ai_assisted_stack: list[str] = Field(default_factory=list)
    hard_no_claims: list[str] = Field(default_factory=list)

    @field_validator("hands_on_experience", "ai_assisted_stack", "hard_no_claims", mode="before")
    @classmethod
    def clean_tier_lists(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, str):
            return [x.strip(" -•*\t") for x in v.splitlines() if x.strip(" -•*\t")]
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return []

    def is_populated(self) -> bool:
        return bool(self.hands_on_experience or self.ai_assisted_stack or self.hard_no_claims)


class CandidateFactSheet(BaseModel):
    """Структурированный паспорт фактов кандидата для фактического заземления LLM."""

    confirmed_skills: list[str] = Field(default_factory=list)
    confirmed_domains: list[str] = Field(default_factory=list)
    experience_breakdown: list[str] = Field(default_factory=list)
    not_claimed_domains: list[str] = Field(default_factory=list)
    projects_brief: list[str] = Field(default_factory=list)

    @field_validator(
        "confirmed_skills",
        "confirmed_domains",
        "experience_breakdown",
        "not_claimed_domains",
        "projects_brief",
        mode="before",
    )
    @classmethod
    def clean_fact_lists(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, str):
            return [x.strip() for x in v.splitlines() if x.strip()]
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return []

    def is_populated(self) -> bool:
        """Возвращает True, если в паспорте заполнен хотя бы один список фактов."""
        return bool(
            self.confirmed_skills
            or self.confirmed_domains
            or self.experience_breakdown
            or self.not_claimed_domains
            or self.projects_brief
        )


class LearningRuleConfig(BaseModel):
    """Правило самообучения AI, привязанное к профилю и синхронизируемое с БД."""

    scope: Literal["scoring", "audit", "letter", "all"] = "all"
    rule_text: str = ""
    enabled: bool = True
    origin: Literal["manual", "auto_reflection", "letter_diff", "mentor_critique"] = "manual"

    @field_validator("scope", mode="before")
    @classmethod
    def normalize_scope(cls, v: Any) -> str:
        low = str(v or "all").strip().lower()
        return low if low in ("scoring", "audit", "letter", "all") else "all"

    @field_validator("origin", mode="before")
    @classmethod
    def normalize_origin(cls, v: Any) -> str:
        low = str(v or "manual").strip().lower()
        return low if low in ("manual", "auto_reflection", "letter_diff", "mentor_critique") else "manual"

    @field_validator("rule_text", mode="before")
    @classmethod
    def clean_rule_text(cls, v: Any) -> str:
        return str(v or "").strip()


def normalize_languages_map(raw: Any) -> dict[str, str]:
    """Приводит блок языков к словарю вида {'ru': 'родной', 'en': 'B1 — ...'}."""
    if not raw:
        return {}
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for k, val in raw.items():
            key = str(k or "").strip().lower()
            lvl = str(val or "").strip()
            if key and lvl:
                out[key] = lvl
        return out
    lines: list[str] = []
    if isinstance(raw, str):
        lines = [ln.strip(" -•*\t") for ln in raw.splitlines() if ln.strip(" -•*\t")]
    elif isinstance(raw, list):
        lines = [str(x).strip(" -•*\t") for x in raw if str(x or "").strip(" -•*\t")]
    for item in lines:
        if ":" in item:
            k_part, v_part = item.split(":", 1)
        elif "—" in item:
            k_part, v_part = item.split("—", 1)
        elif " - " in item:
            k_part, v_part = item.split(" - ", 1)
        else:
            continue
        key = k_part.strip().lower()
        lvl = v_part.strip()
        if key and lvl:
            out[key] = lvl
    return out


def _dedup_str_items(values: list[Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        item = str(raw or "").strip()
        if not item:
            continue
        low = item.lower()
        if low not in seen:
            seen.add(low)
            out.append(item)
    return out


class ProfileConfig(BaseModel):
    id: str = "default"
    name: str = "Default Profile"
    enabled: bool = True
    language: Literal["ru", "en"] = "ru"
    gender_mode: GenderMode = "auto"
    target_market: TargetMarket = "ru"
    target_language: TargetLanguage = "ru"
    profession_domain: ProfessionDomain = "general"
    notify_desktop: bool = True
    notify_telegram: bool = False
    notify_sound: bool = False
    bio: str = ""
    email: str = ""
    portfolio_url: str = ""
    telegram_contact: str = ""
    whatsapp_contact: str = ""
    salary_expectation: str = ""
    languages: dict[str, str] = Field(default_factory=dict)
    excluded_projects_for_letters: list[str] = Field(default_factory=list)
    non_target_roles: list[str] = Field(default_factory=list)
    learning_rules: list[LearningRuleConfig] = Field(default_factory=list)
    honesty_rules: str = ""
    projects_bank: str = ""
    skill_tiers: SkillTiers = Field(default_factory=SkillTiers)
    real_cases: str = ""
    facts: CandidateFactSheet = Field(default_factory=CandidateFactSheet)
    must_have: list[str] = Field(default_factory=list)
    nice_to_have: list[str] = Field(default_factory=list)
    deal_breakers: list[str] = Field(default_factory=list)
    custom_instructions: str = ""
    letter_style: str = (
        "Живой, предметный и честный стиль без канцелярита, с разбивкой на абзацы (800-1600 символов) "
        "и точечным подбором релевантных проектов."
    )
    letter_constraints: list[str] = Field(default_factory=list)
    search: FilterConfig = Field(default_factory=FilterConfig)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    sources: SourcesConfig = Field(default_factory=SourcesConfig)
    telegram_chat_id_override: str = ""

    @model_validator(mode="before")
    @classmethod
    def accept_role_penalties_alias(cls, data: Any) -> Any:
        if isinstance(data, dict):
            raw = dict(data)
            if not raw.get("non_target_roles") and raw.get("role_penalties"):
                raw["non_target_roles"] = raw.get("role_penalties")

            # Мягкая нормализация новых enum-полей v4.2 со безопасными дефолтами для старых YAML
            gm = str(raw.get("gender_mode") or "auto").strip().lower()
            raw["gender_mode"] = gm if gm in ("auto", "female", "male", "neutral") else "auto"

            tm = str(raw.get("target_market") or "ru").strip().lower()
            raw["target_market"] = tm if tm in ("ru", "cis", "global_en") else "ru"

            pd = str(raw.get("profession_domain") or "general").strip().lower()
            raw["profession_domain"] = pd if pd in ("general", "it", "business_ved", "creative") else "general"

            has_tlang = "target_language" in raw and raw.get("target_language") is not None
            has_lang = "language" in raw and raw.get("language") is not None
            if has_tlang:
                tl = str(raw.get("target_language") or "").strip().lower()
                norm_tl = tl if tl in ("ru", "en") else "ru"
                raw["target_language"] = norm_tl
                raw["language"] = norm_tl
            elif has_lang:
                lg = str(raw.get("language") or "").strip().lower()
                norm_lg = lg if lg in ("ru", "en") else "ru"
                raw["language"] = norm_lg
                raw["target_language"] = norm_lg

            # Прозрачная синхронизация company_blacklist / exclude_companies / search.company_blacklist
            raw_search_in = raw.get("search")
            search_is_dict = isinstance(raw_search_in, dict)
            search_obj = dict(raw_search_in) if search_is_dict else {}

            def _as_list(val: Any) -> list[str]:
                if not val:
                    return []
                if isinstance(val, list):
                    return [str(x).strip() for x in val if str(x).strip()]
                return [x.strip() for x in str(val).replace("\n", ",").split(",") if x.strip()]

            top_bl = _as_list(raw.pop("company_blacklist", None))
            ex_bl = _as_list(raw.get("exclude_companies"))
            if search_is_dict:
                srch_bl = _as_list(search_obj.get("company_blacklist")) + _as_list(search_obj.get("exclude_companies"))
            elif isinstance(raw_search_in, FilterConfig):
                srch_bl = list(raw_search_in.company_blacklist or [])
            else:
                srch_bl = []

            merged_bl = _dedup_str_items([*srch_bl, *top_bl, *ex_bl])
            if merged_bl or top_bl or ex_bl:
                if isinstance(raw_search_in, FilterConfig):
                    raw_search_in.company_blacklist = list(merged_bl)
                else:
                    search_obj["company_blacklist"] = list(merged_bl)
                    raw["search"] = search_obj
            return raw
        return data

    @property
    def company_blacklist(self) -> list[str]:
        return self.search.company_blacklist

    @model_validator(mode="after")
    def sync_v42_profile_mirrors(self) -> ProfileConfig:
        if self.target_language in ("ru", "en") and self.language != self.target_language:
            object.__setattr__(self, "language", self.target_language)
        return self

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "company_blacklist":
            cleaned = _dedup_str_items(value if isinstance(value, list) else [])
            self.search.company_blacklist = list(cleaned)
            return
        super().__setattr__(name, value)
        if name == "target_language" and value in ("ru", "en"):
            object.__setattr__(self, "language", value)
        elif name == "language" and value in ("ru", "en"):
            object.__setattr__(self, "target_language", value)

    @field_validator("languages", mode="before")
    @classmethod
    def clean_languages(cls, v: Any) -> dict[str, str]:
        return normalize_languages_map(v)

    @field_validator("excluded_projects_for_letters", mode="before")
    @classmethod
    def clean_excluded_projects(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, str):
            raw_items = [x.strip(" -•*\t") for x in v.replace("\n", ",").split(",")]
        elif isinstance(v, list):
            raw_items = [str(x).strip() for x in v]
        else:
            return []
        out: list[str] = []
        seen: set[str] = set()
        for item in raw_items:
            if not item:
                continue
            low = item.lower()
            if low not in seen:
                seen.add(low)
                out.append(item)
        return out

    @field_validator("non_target_roles", mode="before")
    @classmethod
    def clean_non_target_roles(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, str):
            raw_items = [x.strip(" -•*\t") for x in v.splitlines()]
        elif isinstance(v, list):
            raw_items = [str(x).strip() for x in v]
        else:
            return []
        out: list[str] = []
        seen: set[str] = set()
        for item in raw_items:
            if not item:
                continue
            low = item.lower()
            if low not in seen:
                seen.add(low)
                out.append(item)
        return out

    @field_validator("learning_rules", mode="before")
    @classmethod
    def clean_learning_rules(cls, v: Any) -> list[Any]:
        if not v or not isinstance(v, list):
            return []
        out: list[Any] = []
        for item in v:
            if isinstance(item, str) and item.strip():
                out.append({"scope": "all", "rule_text": item.strip(), "enabled": True})
            elif isinstance(item, dict) and str(item.get("rule_text") or "").strip():
                out.append(item)
            elif isinstance(item, LearningRuleConfig) and item.rule_text.strip():
                out.append(item)
        return out

    @field_validator("skill_tiers", mode="before")
    @classmethod
    def clean_skill_tiers(cls, v: Any) -> Any:
        if v is None:
            return SkillTiers()
        return v

    @field_validator("real_cases", mode="before")
    @classmethod
    def clean_real_cases(cls, v: Any) -> str:
        if not v:
            return ""
        if isinstance(v, list):
            return "\n".join(str(x).strip() for x in v if str(x).strip())
        return str(v).strip()

    @field_validator("facts", mode="before")
    @classmethod
    def clean_facts(cls, v: Any) -> Any:
        if v is None:
            return CandidateFactSheet()
        return v

    @field_validator(
        "custom_instructions",
        "email",
        "portfolio_url",
        "telegram_contact",
        "whatsapp_contact",
        "salary_expectation",
        "honesty_rules",
        "projects_bank",
        mode="before",
    )
    @classmethod
    def clean_optional_strings(cls, v: Any) -> str:
        if v is None:
            return ""
        return str(v).strip()

    @field_validator("id")
    @classmethod
    def clean_id(cls, v: str) -> str:
        cleaned = sanitize_profile_id(v)
        if not cleaned:
            raise ValueError("Идентификатор профиля (id) не может быть пустым")
        return cleaned


class AppConfig(BaseModel):
    version: int = 2
    tz_offset_hours: int = Field(default=3, ge=-12, le=14)
    active_profile_id: str = ""
    gender_mode: GenderMode = "auto"
    target_market: TargetMarket = "ru"
    target_language: TargetLanguage = "ru"
    profession_domain: ProfessionDomain = "general"
    notify_desktop: bool = True
    notify_telegram: bool = False
    notify_sound: bool = False
    llm: LLMConfig = Field(default_factory=LLMConfig)
    http: HttpConfig = Field(default_factory=HttpConfig)
    delivery: DeliveryConfig = Field(default_factory=DeliveryConfig)
    currency_rates: dict[str, float] = Field(default_factory=lambda: dict(DEFAULT_CURRENCY_RATES))
    profile_files: list[str] = Field(default_factory=list)
    profiles: list[ProfileConfig] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def normalize_app_v42_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        gm = str(raw.get("gender_mode") or "auto").strip().lower()
        raw["gender_mode"] = gm if gm in ("auto", "female", "male", "neutral") else "auto"
        tm = str(raw.get("target_market") or "ru").strip().lower()
        raw["target_market"] = tm if tm in ("ru", "cis", "global_en") else "ru"
        tl = str(raw.get("target_language") or "ru").strip().lower()
        raw["target_language"] = tl if tl in ("ru", "en") else "ru"
        pd = str(raw.get("profession_domain") or "general").strip().lower()
        raw["profession_domain"] = pd if pd in ("general", "it", "business_ved", "creative") else "general"
        return raw

    @model_validator(mode="after")
    def ensure_currency_defaults(self) -> AppConfig:
        merged = dict(DEFAULT_CURRENCY_RATES)
        for k, val in self.currency_rates.items():
            merged[str(k).upper()] = float(val)
        self.currency_rates = merged
        return self


class RuntimeSettings(BaseModel):
    """Итоговые настройки приложения: AppConfig + секреты из .env + локальные пути."""

    config: AppConfig
    base_dir: Path
    config_path: Path
    db_path: Path
    output_dir: Path
    logs_dir: Path
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    hh_access_token: str = ""
    google_sheets_id: str = ""
    google_credentials_json: str = "google_credentials.json"
    is_legacy_migrated: bool = False


def is_legacy_v1_config(raw: dict[str, Any]) -> bool:
    """Определяет устаревший плоский формат config.yaml из v1."""
    if not raw:
        return False
    if "profiles" in raw or "profile_files" in raw or raw.get("version") == 2:
        return False
    return any(k in raw for k in ("profile", "search", "scoring", "sources"))


def migrate_legacy_config(raw: dict[str, Any]) -> dict[str, Any]:
    """Конвертирует плоский config.yaml из v1 в структуру v2 с одним профилем 'default'."""
    search_raw = dict(raw.get("search") or {})
    if "stop_words" in search_raw and "stop_words_title" not in search_raw:
        search_raw["stop_words_title"] = search_raw.pop("stop_words")
    if "min_salary_rub" in search_raw and "min_salary" not in search_raw:
        search_raw["min_salary"] = search_raw.pop("min_salary_rub")

    scoring_raw = dict(raw.get("scoring") or raw.get("ai") or {})
    max_tg_cards = scoring_raw.pop("max_telegram_cards", 10)
    sources_raw = dict(raw.get("sources") or {})

    profile_dict: dict[str, Any] = {
        "id": "default",
        "name": "Legacy Profile (v1)",
        "enabled": True,
        "language": "ru",
        "bio": str(raw.get("profile") or "").strip(),
        "search": search_raw,
        "scoring": scoring_raw,
        "sources": sources_raw,
    }

    return {
        "version": 2,
        "tz_offset_hours": int(os.getenv("TZ_OFFSET_HOURS", "7")),
        "delivery": {"max_telegram_cards": int(max_tg_cards)},
        "profiles": [profile_dict],
    }


def _apply_env_overrides(cfg: AppConfig) -> None:
    """Применяет переопределения из переменных окружения (.env / GitHub Secrets)."""
    env_tz = os.getenv("TZ_OFFSET_HOURS", "").strip()
    if env_tz:
        try:
            cfg.tz_offset_hours = int(env_tz)
        except ValueError:
            logger.warning("Некорректный TZ_OFFSET_HOURS='%s' — оставлено значение %d", env_tz, cfg.tz_offset_hours)

    # Если в config.yaml явно задан новый упорядоченный список providers — он имеет приоритет над legacy .env
    if cfg.llm.providers:
        return

    env_provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    if env_provider in ("gemini", "openai_compatible"):
        cfg.llm.primary.provider = env_provider  # type: ignore[assignment]
        if env_provider == "openai_compatible" and cfg.llm.primary.api_key_env == "GEMINI_API_KEY":
            cfg.llm.primary.api_key_env = "LLM_API_KEY"
    elif env_provider in ("mistral", "groq", "openrouter", "openai", "deepseek", "ollama", "custom"):
        cfg.llm.primary.provider = "openai_compatible"
        cfg.llm.primary.provider_name = env_provider
        if cfg.llm.primary.api_key_env == "GEMINI_API_KEY":
            cfg.llm.primary.api_key_env = default_api_key_env_for_provider(env_provider)
        if not cfg.llm.primary.base_url:
            cfg.llm.primary.base_url = default_base_url_for_provider(env_provider)

    env_model = os.getenv("LLM_MODEL", "").strip() or os.getenv("GEMINI_MODEL", "").strip()
    if env_model:
        cfg.llm.primary.model = env_model

    env_base_url = os.getenv("LLM_BASE_URL", "").strip()
    if env_base_url:
        cfg.llm.primary.base_url = env_base_url

    fb_provider = os.getenv("LLM_FALLBACK_PROVIDER", "").strip().lower()
    fb_model = os.getenv("LLM_FALLBACK_MODEL", "").strip()
    fb_key = os.getenv("LLM_FALLBACK_API_KEY", "").strip()
    if fb_provider in ("gemini", "openai_compatible") and fb_model and fb_key:
        cfg.llm.fallbacks.append(
            LLMProviderConfig(
                provider=fb_provider,  # type: ignore[arg-type]
                model=fb_model,
                api_key_env="LLM_FALLBACK_API_KEY",
                base_url=os.getenv("LLM_FALLBACK_BASE_URL", "").strip(),
            )
        )


def _load_profile_files(cfg: AppConfig, config_dir: Path) -> None:
    """Подгружает внешние YAML-файлы профилей из cfg.profile_files."""
    loaded_ids = {p.id for p in cfg.profiles}
    for rel_path in cfg.profile_files:
        path = Path(rel_path)
        if not path.is_absolute():
            path = config_dir / path
        if not path.exists():
            raise FileNotFoundError(f"Файл профиля не найден: {path}")
        with path.open("r", encoding="utf-8") as f:
            raw_prof = yaml.safe_load(f) or {}
        if not isinstance(raw_prof, dict):
            raise ValueError(f"Файл профиля {path} должен содержать YAML-объект")
        profile = ProfileConfig.model_validate(raw_prof)
        if profile.id in loaded_ids:
            raise ValueError(f"Дублирующийся ID профиля '{profile.id}' в {path}")
        loaded_ids.add(profile.id)
        cfg.profiles.append(profile)


def load_runtime_settings(
    config_path: Path | None = None,
    base_dir: Path | None = None,
    env_file: Path | None = None,
) -> RuntimeSettings:
    """Загружает .env, config.yaml (v2 или legacy v1) и внешние профили."""
    root = base_dir or resolve_base_dir()
    dotenv_path = env_file or (root / ".env")
    if dotenv_path.exists():
        load_dotenv(dotenv_path, override=False)

    if config_path is not None:
        cfg_file = config_path if config_path.is_absolute() else (root / config_path)
    else:
        default_cfg = root / "config.yaml"
        cfg_file = default_cfg if default_cfg.exists() else (root / "config.example.yaml")

    if not cfg_file.exists():
        raise FileNotFoundError(
            f"Файл конфигурации не найден: {cfg_file}. Скопируйте config.example.yaml в config.yaml."
        )

    with cfg_file.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    if not isinstance(raw, dict):
        raise ValueError(f"Некорректный формат YAML в {cfg_file}")

    legacy_migrated = False
    if is_legacy_v1_config(raw):
        logger.warning(
            "Обнаружен устаревший формат config.yaml (v1) в %s — выполнена автомиграция в v2.",
            cfg_file,
        )
        raw = migrate_legacy_config(raw)
        legacy_migrated = True

    app_cfg = AppConfig.model_validate(raw)
    _load_profile_files(app_cfg, cfg_file.parent)
    _apply_env_overrides(app_cfg)

    if not app_cfg.profiles:
        raise ValueError("В конфигурации не задано ни одного профиля (profiles или profile_files).")

    db_env = os.getenv("JOB_RADAR_DB_PATH", "").strip()
    db_path = Path(db_env) if db_env else (root / "vacancies.db")
    if not db_path.is_absolute():
        db_path = root / db_path

    output_dir = root / "output"
    logs_dir = root / "logs"
    output_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    return RuntimeSettings(
        config=app_cfg,
        base_dir=root,
        config_path=cfg_file,
        db_path=db_path,
        output_dir=output_dir,
        logs_dir=logs_dir,
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        hh_access_token=os.getenv("HH_ACCESS_TOKEN", "").strip(),
        google_sheets_id=os.getenv("GOOGLE_SHEETS_ID", "").strip(),
        google_credentials_json=os.getenv("GOOGLE_CREDENTIALS_JSON", "google_credentials.json").strip(),
        is_legacy_migrated=legacy_migrated,
    )
