"""Валидация конфигурации (Pydantic v2), загрузка .env и автомиграция legacy config.yaml (v1)."""

from __future__ import annotations

import logging
import os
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


class LLMProviderConfig(BaseModel):
    provider: Literal["gemini", "openai_compatible"] = "gemini"
    model: str = "gemini-3.5-flash-lite"
    api_key_env: str = "GEMINI_API_KEY"
    base_url: str = ""
    rpm_limit: float = Field(default=15.0, ge=0.0)
    timeout_sec: int = Field(default=45, ge=5, le=300)
    temperature: float = Field(default=0.25, ge=0.0, le=1.5)
    max_retries: int = Field(default=3, ge=1, le=10)

    def resolve_api_key(self) -> str:
        """Извлекает API-ключ из окружения с учётом запасных переменных."""
        if self.api_key_env:
            val = os.getenv(self.api_key_env, "").strip()
            if val:
                return val
        if self.provider == "gemini":
            return os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("LLM_API_KEY", "").strip()
        return os.getenv("LLM_API_KEY", "").strip() or os.getenv("OPENAI_API_KEY", "").strip()


class LLMConfig(BaseModel):
    primary: LLMProviderConfig = Field(default_factory=LLMProviderConfig)
    fallbacks: list[LLMProviderConfig] = Field(default_factory=list)


class HttpConfig(BaseModel):
    user_agent: str = "UniversalJobRadar/2.0"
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
    max_ai_retries: int = Field(default=3, ge=1, le=10)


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
            "superjob": True,
            "rabota": True,
            "remotive": False,
            "remoteok": False,
        }
    )
    telegram_channels: list[str] = Field(default_factory=list)
    telegram_job_markers: list[str] = Field(default_factory=list)
    telegram_max_per_channel: int = Field(default=8, ge=1, le=50)
    geekjob_pages: int = Field(default=3, ge=1, le=10)
    getmatch_pages: int = Field(default=3, ge=1, le=10)

    @field_validator("telegram_channels", mode="before")
    @classmethod
    def clean_channels(cls, v: Any) -> list[str]:
        if not v:
            return []
        return [str(ch).strip().lstrip("@") for ch in v if str(ch).strip()]


class ProfileConfig(BaseModel):
    id: str = "default"
    name: str = "Default Profile"
    enabled: bool = True
    language: Literal["ru", "en"] = "ru"
    bio: str = ""
    must_have: list[str] = Field(default_factory=list)
    nice_to_have: list[str] = Field(default_factory=list)
    deal_breakers: list[str] = Field(default_factory=list)
    letter_style: str = "Живой, конкретный, без канцелярита и штампов, 3–4 предложения от первого лица."
    letter_constraints: list[str] = Field(default_factory=list)
    search: FilterConfig = Field(default_factory=FilterConfig)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    sources: SourcesConfig = Field(default_factory=SourcesConfig)
    telegram_chat_id_override: str = ""

    @field_validator("id")
    @classmethod
    def clean_id(cls, v: str) -> str:
        cleaned = "".join(c if (c.isalnum() or c in "_-") else "_" for c in str(v).strip())
        if not cleaned:
            raise ValueError("Идентификатор профиля (id) не может быть пустым")
        return cleaned.lower()


class AppConfig(BaseModel):
    version: int = 2
    tz_offset_hours: int = Field(default=3, ge=-12, le=14)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    http: HttpConfig = Field(default_factory=HttpConfig)
    delivery: DeliveryConfig = Field(default_factory=DeliveryConfig)
    currency_rates: dict[str, float] = Field(default_factory=lambda: dict(DEFAULT_CURRENCY_RATES))
    profile_files: list[str] = Field(default_factory=list)
    profiles: list[ProfileConfig] = Field(default_factory=list)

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

    env_provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    if env_provider in ("gemini", "openai_compatible"):
        cfg.llm.primary.provider = env_provider  # type: ignore[assignment]
        if env_provider == "openai_compatible" and cfg.llm.primary.api_key_env == "GEMINI_API_KEY":
            cfg.llm.primary.api_key_env = "LLM_API_KEY"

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
