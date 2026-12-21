"""Мульти-LLM роутер с живой загрузкой моделей, автопереключением внутри провайдера и чистой сводкой ошибок."""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import TypeVar

import requests
from pydantic import BaseModel

from job_radar.config_schema import (
    LLMConfig,
    LLMProviderConfig,
    default_base_url_for_provider,
    infer_provider_kind,
)
from job_radar.llm.providers import (
    BaseLLMProvider,
    LLMCallResult,
    create_provider,
    extract_json_text,
    format_provider_short_name,
    parse_api_keys,
    short_llm_error_ru,
)

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


@dataclass
class RouterUsageStats:
    calls: int = 0
    errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


# Для провайдера Gemini разрешена строго только модель gemini-3.5-flash-lite (с ротацией по всем ключам GEMINI_API_KEY)
ALLOWED_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_FALLBACKS = (ALLOWED_GEMINI_MODEL,)

_GEMINI_EXCLUDED_TOKENS = ("embedding", "imagen", "veo", "tts", "aqa")
_OPENAI_EXCLUDED_TOKENS = (
    "whisper",
    "tts",
    "guard",
    "embed",
    "moderation",
    "dall-e",
    "audio",
    "voxtral",
    "pixtral",
    "ocr",
    "fim",
    "orpheus",
    "saba",
    "vision",
    "allam",
)


def _gemini_model_sort_key(model_id: str) -> tuple[int, int, int, int, int, str]:
    """Сортирует модели Gemini: актуальные flash-lite/flash новейших версий первыми."""
    low = model_id.lower()
    is_flash = "flash" in low
    is_lite = "lite" in low
    is_preview_or_exp = any(tok in low for tok in ("exp", "preview", "experimental"))
    ver_m = re.search(r"gemini-(\d+)(?:\.(\d+))?", low)
    major = int(ver_m.group(1)) if ver_m else 0
    minor = int(ver_m.group(2) or 0) if ver_m else 0

    # 0 = flash/flash-lite, 1 = остальные gemini, 2 = прочие
    tier = 0 if is_flash else (1 if "gemini" in low else 2)
    # Внутри одного major.minor flash-lite чуть выше flash, стабильные выше exp/preview
    return (tier, -major, -minor, 1 if is_preview_or_exp else 0, 0 if is_lite else 1, low)


def _openai_chat_sort_key(model_id: str) -> tuple[int, int, str]:
    """Сортирует OpenAI-compatible чат-модели с приоритетом 70b/large/medium > 32b/27b/20b/small > 8b > instruct/chat."""
    low = model_id.lower()
    if "70b" in low or "120b" in low or "mistral-large" in low or "mistral-medium" in low:
        tier = 0
    elif "32b" in low or "27b" in low or "20b" in low or "mistral-small" in low or "open-mistral-nemo" in low:
        tier = 1
    elif "8b" in low:
        tier = 2
    elif "instruct" in low:
        tier = 3
    elif "chat" in low or "flash" in low or "mini" in low or "latest" in low:
        tier = 4
    else:
        tier = 5
    # Модели с explicit free / instant / versatile / latest / qwen внутри одного тира идут чуть выше
    bonus = (
        0
        if any(tok in low for tok in ("instant", "versatile", "instruct", "chat", "free", "latest", "qwen"))
        else 1
    )
    return (tier, bonus, low)


def pick_best_chat_model(models: list[str], *, exclude: set[str] | None = None) -> str | None:
    """Выбирает лучшую доступную чат-модель из списка (приоритет 70b / 32b / 8b / instruct / chat)."""
    excluded = {m.strip().lower() for m in (exclude or set()) if m and m.strip()}
    candidates = [m.strip() for m in models if m and m.strip() and m.strip().lower() not in excluded]
    if not candidates:
        return None
    candidates.sort(key=_openai_chat_sort_key)
    return candidates[0]


def fetch_live_models(
    provider: str,
    api_key: str,
    base_url: str = "",
    timeout: float = 8.0,
) -> list[str]:
    """Запрашивает живой список доступных чат-моделей напрямую с API провайдера.

    При любой ошибке сети или неверном ключе безопасно возвращает [].
    """
    kind = infer_provider_kind(provider, base_url)
    clean_key = (api_key or "").strip()

    try:
        if kind == "gemini":
            if not clean_key:
                return []
            url = f"https://generativelanguage.googleapis.com/v1beta/models?key={clean_key}"
            resp = requests.get(url, timeout=timeout)
            if resp.status_code != 200:
                return []
            payload = resp.json()
            raw_models = payload.get("models") if isinstance(payload, dict) else None
            if not isinstance(raw_models, list):
                return []

            seen: set[str] = set()
            result: list[str] = []
            for item in raw_models:
                if not isinstance(item, dict):
                    continue
                methods = item.get("supportedGenerationMethods")
                if isinstance(methods, list) and "generateContent" not in methods:
                    continue
                raw_name = str(item.get("name") or "").strip()
                model_id = raw_name.removeprefix("models/").strip()
                if not model_id:
                    continue
                low = model_id.lower()
                if any(tok in low for tok in _GEMINI_EXCLUDED_TOKENS):
                    continue
                if model_id not in seen:
                    seen.add(model_id)
                    result.append(model_id)

            if not result:
                return []
            return [ALLOWED_GEMINI_MODEL]

        # OpenAI-compatible провайдеры: groq, openrouter, openai, deepseek, ollama, custom
        resolved_url = (base_url or "").strip() or default_base_url_for_provider(kind)
        if not resolved_url:
            return []
        if kind not in ("ollama", "custom") and not clean_key:
            return []

        endpoint = resolved_url.rstrip("/")
        if not endpoint.endswith("/models"):
            endpoint = f"{endpoint}/models"

        headers: dict[str, str] = {}
        if clean_key:
            headers["Authorization"] = f"Bearer {clean_key}"

        resp = requests.get(endpoint, headers=headers, timeout=timeout)
        if resp.status_code != 200:
            return []
        payload = resp.json()
        raw_items = None
        if isinstance(payload, dict):
            raw_items = payload.get("data") if isinstance(payload.get("data"), list) else payload.get("models")
        elif isinstance(payload, list):
            raw_items = payload
        if not isinstance(raw_items, list):
            return []

        seen_oai: set[str] = set()
        models_oai: list[str] = []
        for item in raw_items:
            if isinstance(item, str):
                mid = item.strip()
            elif isinstance(item, dict):
                mid = str(item.get("id") or item.get("name") or "").strip()
            else:
                continue
            if not mid:
                continue
            low = mid.lower()
            if any(tok in low for tok in _OPENAI_EXCLUDED_TOKENS):
                continue
            if mid not in seen_oai:
                seen_oai.add(mid)
                models_oai.append(mid)

        models_oai.sort(key=_openai_chat_sort_key)
        return models_oai
    except Exception as exc:
        logger.debug("fetch_live_models(%s) завершился ошибкой: %s", kind, short_llm_error_ru(exc))
        return []


def _gemini_sibling_model(model: str) -> str | None:
    """Для Gemini разрешена строго только gemini-3.5-flash-lite — соседние модели отключены."""
    return None


def is_payload_too_large_error(exc: Exception | str) -> bool:
    """Определяет HTTP 413 / превышение лимита входного контекста или размера одного запроса."""
    raw = str(exc or "").strip()
    low = raw.lower()
    return (
        "413" in raw
        or "payload too large" in low
        or "request entity too large" in low
        or "request too large" in low
        or "reduce the length of the messages" in low
        or "context_length_exceeded" in low
        or "maximum context length" in low
    )


def compact_prompts_for_payload_limit(system_prompt: str, user_prompt: str) -> tuple[str, str]:
    """Компактно сжимает длинные системный и пользовательский промпты при HTTP 413 (отсекает few-shot хвосты)."""
    sys_text = (system_prompt or "").strip()
    for marker in (
        "ЭТАЛОННЫЕ ПРИМЕРЫ",
        "ПРИМЕРЫ ХОРОШИХ",
        "ПРИМЕРЫ ОТКЛИКОВ",
        "FEW-SHOT",
        "КАЛИБРОВОЧНЫЕ ПРИМЕРЫ",
    ):
        if marker in sys_text:
            head, tail = sys_text.split(marker, 1)
            json_tail = ""
            for j_mark in ("ФОРМАТ ОТВЕТА", "ВЕРНИ СТРОГО JSON", "JSON-СХЕМА"):
                if j_mark in tail:
                    json_tail = f"\n\n{j_mark}{tail.split(j_mark, 1)[1]}"
                    break
            sys_text = f"{head.rstrip()}{json_tail}".strip()
            break

    if len(sys_text) > 2200:
        sys_text = f"{sys_text[:1450]}\n\n...[правила сокращены]...\n\n{sys_text[-650:]}"

    usr_text = (user_prompt or "").strip()
    for fs_marker in (
        "КАЛИБРОВКА ПО ПРОШЛЫМ РЕШЕНИЯМ",
        "ЭТАЛОННЫЕ ПИСЬМА КАНДИДАТА",
        "ПРЕЦЕДЕНТЫ ОЦЕНКИ",
    ):
        if fs_marker in usr_text:
            before_fs, after_fs = usr_text.split(fs_marker, 1)
            preserved_tail = ""
            for vac_marker in (
                "ПОЛНОЕ ОПИСАНИЕ ВАКАНСИИ",
                "СПИСОК ВАКАНСИЙ",
                "ВАКАНСИЯ:",
                "ОПИСАНИЕ ВАКАНСИИ",
            ):
                if vac_marker in after_fs:
                    preserved_tail = f"\n\n{vac_marker}{after_fs.split(vac_marker, 1)[1]}"
                    break
            usr_text = f"{before_fs.rstrip()}{preserved_tail}".strip()

    desc_marker = "ПОЛНОЕ ОПИСАНИЕ ВАКАНСИИ"
    if desc_marker in usr_text and len(usr_text) > 3400:
        head_part, desc_part = usr_text.split(desc_marker, 1)
        if len(desc_part) > 1500:
            desc_compact = f"{desc_part[:850]}\n\n...[описание сжато]...\n\n{desc_part[-600:]}"
        else:
            desc_compact = desc_part
        usr_text = f"{head_part[:1800]}\n\n{desc_marker}{desc_compact}"
    elif len(usr_text) > 3400:
        usr_text = f"{usr_text[:1900]}\n\n...[контекст сжат для лимита модели]...\n\n{usr_text[-1300:]}"

    return sys_text, usr_text


def _classify_error(exc: Exception) -> tuple[bool, bool, bool, bool, int]:
    """Классифицирует ошибку LLM и возвращает (is_overloaded, is_rate_limit, is_auth, is_not_found, priority)."""
    err_str = str(exc)
    low = err_str.lower()
    upper = err_str.upper()

    is_timeout = "timed out" in low or "timeout" in low or "deadline" in low
    is_overloaded = (
        is_timeout
        or "503" in err_str
        or "UNAVAILABLE" in upper
        or "overloaded" in low
        or "high demand" in low
        or "502" in err_str
        or "504" in err_str
    )
    is_rate_limit = (
        "429" in err_str
        or "413" in err_str
        or "request too large" in low
        or "RESOURCE_EXHAUSTED" in upper
        or "rate limit" in low
        or "quota" in low
    )
    is_auth = (
        "401" in err_str
        or "402" in err_str
        or "403" in err_str
        or "API_KEY_INVALID" in upper
        or "invalid api key" in low
        or "unauthorized" in low
        or "authentication" in low
        or "payment required" in low
        or "need a subscription" in low
    )
    is_not_found = (
        "404" in err_str
        or "NOT_FOUND" in upper
        or "does not exist" in low
        or "no longer available" in low
        or "model_not_found" in low
        or "model not found" in low
    )

    # Приоритет для выбора главной ошибки внутри одного провайдера: 503/429 > 401/403 > прочие > 404
    if is_overloaded or is_rate_limit:
        priority = 4
    elif is_auth:
        priority = 3
    elif is_not_found:
        priority = 1
    else:
        priority = 2
    return is_overloaded, is_rate_limit, is_auth, is_not_found, priority


# Потокобезопасный реестр мёртвых API-ключей (401 / 402) в рамках текущей сессии/запуска
_DEAD_KEYS_LOCK = threading.Lock()
_SESSION_DEAD_KEYS: dict[tuple[str, str, str], dict[str, str]] = {}


def _dead_key_scope(kind: str, base_url: str = "", scope_id: str = "") -> str:
    clean_url = (base_url or "").strip().rstrip("/").lower()
    if clean_url:
        return clean_url
    if kind == "custom" and scope_id:
        return scope_id.strip().lower()
    return kind


def classify_dead_key_error(exc: Exception | str) -> tuple[bool, str]:
    """Определяет фатально нерабочий ключ/подписку (401 или 402), который нужно пропустить до конца сессии."""
    raw = str(exc or "").strip()
    low = raw.lower()
    upper = raw.upper()

    if (
        "402" in raw
        or "payment required" in low
        or "need a subscription" in low
        or "insufficient_balance" in low
        or "insufficient balance" in low
        or "billing_no_api_budget" in low
    ):
        return True, "402"
    if (
        "401" in raw
        or "API_KEY_INVALID" in upper
        or "invalid api key" in low
        or "invalid_api_key" in low
        or "unauthorized" in low
        or "authentication" in low
    ):
        return True, "401"
    return False, ""


def mark_dead_api_key(
    provider: str,
    api_key: str,
    exc: Exception | str,
    *,
    base_url: str = "",
    scope_id: str = "",
    model: str = "",
    mark_whole_provider: bool = True,
    target_store: dict[tuple[str, str, str], dict[str, str]] | None = None,
) -> dict[str, str] | None:
    """Помечает API-ключ и (при необходимости) весь провайдер мёртвым (401/402) до конца сессии."""
    clean_key = (api_key or "").strip()
    is_dead, code = classify_dead_key_error(exc)
    if not is_dead:
        return None
    if not clean_key and not mark_whole_provider:
        return None
    kind = infer_provider_kind(provider, base_url)
    scope = _dead_key_scope(kind, base_url, scope_id)
    prov_bucket = scope if kind == "custom" else ""
    reason = short_llm_error_ru(exc)
    info = {
        "code": code,
        "reason": reason,
        "provider": kind,
        "model": (model or "").strip(),
    }
    store = target_store if target_store is not None else _SESSION_DEAD_KEYS
    with _DEAD_KEYS_LOCK:
        if clean_key:
            store[(kind, scope, clean_key)] = info
        if mark_whole_provider:
            store[("__provider__", kind, prov_bucket)] = info
    return info


def clear_dead_api_key(
    provider: str,
    api_key: str,
    *,
    base_url: str = "",
    scope_id: str = "",
    target_store: dict[tuple[str, str, str], dict[str, str]] | None = None,
) -> None:
    """Снимает пометку мёртвого ключа и провайдера (например, после успешной проверки обновлённого ключа)."""
    clean_key = (api_key or "").strip()
    kind = infer_provider_kind(provider, base_url)
    scope = _dead_key_scope(kind, base_url, scope_id)
    prov_bucket = scope if kind == "custom" else ""
    store = target_store if target_store is not None else _SESSION_DEAD_KEYS
    with _DEAD_KEYS_LOCK:
        store.pop(("__provider__", kind, prov_bucket), None)
        if clean_key:
            for k in parse_api_keys(clean_key) or [clean_key]:
                store.pop((kind, scope, k), None)
                store.pop((kind, kind, k), None)


def get_dead_api_key_info(
    provider: str,
    api_key: str,
    *,
    base_url: str = "",
    scope_id: str = "",
    target_store: dict[tuple[str, str, str], dict[str, str]] | None = None,
) -> dict[str, str] | None:
    """Возвращает информацию о мёртвом провайдере/ключе (401/402), если весь провайдер или все его ключи мертвы."""
    kind = infer_provider_kind(provider, base_url)
    scope = _dead_key_scope(kind, base_url, scope_id)
    prov_bucket = scope if kind == "custom" else ""
    store = target_store if target_store is not None else _SESSION_DEAD_KEYS
    clean_key = (api_key or "").strip()
    with _DEAD_KEYS_LOCK:
        prov_dead = store.get(("__provider__", kind, prov_bucket))
        if prov_dead is not None:
            return dict(prov_dead)
        if not clean_key:
            return None
        keys = parse_api_keys(clean_key) if kind == "gemini" else [clean_key]
        if not keys:
            return None
        infos = [store.get((kind, scope, k)) or store.get((kind, kind, k)) for k in keys]
    if all(x is not None for x in infos):
        return dict(infos[0])  # type: ignore[arg-type]
    return None


def reset_session_dead_keys() -> None:
    """Очищает глобальный реестр мёртвых ключей текущей сессии."""
    with _DEAD_KEYS_LOCK:
        _SESSION_DEAD_KEYS.clear()


class LLMRouter:
    """Управляет цепочкой LLM-провайдеров [primary, *backups], автоподбором живых моделей и Pydantic-валидацией."""

    def __init__(
        self,
        providers: list[BaseLLMProvider],
        retry_sleep_scale: float = 1.0,
        *,
        allow_create_sibling: bool = False,
        shared_usage: RouterUsageStats | None = None,
        shared_dead_keys: dict[tuple[str, str, str], dict[str, str]] | None = None,
    ) -> None:
        self.providers = providers
        self.retry_sleep_scale = retry_sleep_scale
        self._allow_create_sibling = allow_create_sibling
        self._live_models_cache: dict[tuple[str, str, str], list[str]] = {}
        self._phase2_router: LLMRouter | None = None
        self.usage = shared_usage if shared_usage is not None else RouterUsageStats()
        self._dead_keys: dict[tuple[str, str, str], dict[str, str]] = (
            shared_dead_keys if shared_dead_keys is not None else {}
        )

    @classmethod
    def from_config(cls, config: LLMConfig) -> LLMRouter:
        entries = config.resolved_providers()
        configs: list[LLMProviderConfig] = []

        for entry in entries:
            if not entry.enabled:
                logger.info("LLM %s (%s:%s) отключён — пропускаем.", entry.id, entry.provider, entry.model)
                continue
            api_key = entry.resolve_api_key()
            if entry.requires_api_key() and not api_key:
                logger.info(
                    "LLM %s (%s:%s): пустой API-ключ (%s) — пропускаем.",
                    entry.id,
                    entry.provider,
                    entry.model,
                    entry.api_key_env,
                )
                continue
            if entry.provider == "custom" and not api_key and not (entry.base_url or "").strip():
                logger.info("LLM %s (custom): пустые Base URL и ключ — пропускаем.", entry.id)
                continue
            configs.append(entry.to_provider_config())

        providers: list[BaseLLMProvider] = []
        for p_cfg in configs:
            try:
                prov = create_provider(p_cfg)
                if prov is not None:
                    providers.append(prov)
            except Exception as exc:
                logger.warning("Не удалось инициализировать LLM-провайдер %s:%s: %s", p_cfg.provider, p_cfg.model, exc)
        return cls(providers=providers, allow_create_sibling=True, shared_dead_keys=_SESSION_DEAD_KEYS)

    @property
    def is_available(self) -> bool:
        return bool(self.providers)

    def for_phase2(self) -> LLMRouter:
        """Возвращает роутер для Фазы 2 и генерации писем.

        Для провайдера Gemini во всех маршрутах разрешена строго только модель `gemini-3.5-flash-lite`
        с ротацией по всем ключам `GEMINI_API_KEY` (без переключения на другие модели Gemini).
        """
        return self

    def _get_cached_live_models(self, prov_kind: str, api_key: str, base_url: str = "") -> list[str]:
        cache_key = (prov_kind, (base_url or "").strip(), (api_key or "").strip())
        if cache_key not in self._live_models_cache:
            self._live_models_cache[cache_key] = fetch_live_models(
                prov_kind,
                api_key,
                base_url=base_url,
                timeout=8.0,
            )
        return list(self._live_models_cache[cache_key])

    def _spawn_alt_model_provider(
        self,
        base_prov: BaseLLMProvider,
        target_model: str,
        *,
        entry_suffix: str,
    ) -> BaseLLMProvider | None:
        cloned = base_prov.clone_for_model(target_model)
        if cloned is not None:
            return cloned

        if not self._allow_create_sibling:
            return None

        alt_cfg = base_prov.config.model_copy(
            update={
                "model": target_model,
                "max_retries": 1,
                "entry_id": f"{base_prov.config.entry_id or 'primary'}_{entry_suffix}",
            }
        )
        try:
            return create_provider(alt_cfg)
        except Exception as exc:
            logger.warning("Не удалось создать резервную модель %s: %s", target_model, short_llm_error_ru(exc))
            return None

    def _collect_gemini_fallback_models(self, prov: BaseLLMProvider) -> list[str]:
        """Для Gemini разрешена строго только gemini-3.5-flash-lite — перебор других моделей отключён."""
        return []

    def _call_single_attempt(
        self,
        prov: BaseLLMProvider,
        system_prompt: str,
        user_prompt: str,
        schema_cls: type[T],
    ) -> tuple[T, LLMCallResult]:
        res = prov.complete_json(system_prompt, user_prompt)
        self.usage.calls += 1
        self.usage.input_tokens += res.input_tokens
        self.usage.output_tokens += res.output_tokens
        json_text = extract_json_text(res.raw_text)
        parsed = schema_cls.model_validate_json(json_text)
        return parsed, res

    @staticmethod
    def _record_provider_error(
        outcomes: list[dict[str, object]],
        prov: BaseLLMProvider,
        exc: Exception,
        priority: int,
    ) -> None:
        prov_kind = (prov.config.provider_name or prov.config.provider).strip()
        short_name = format_provider_short_name(prov_kind, prov.config.model)
        prov_key = id(prov)
        for item in outcomes:
            if item["prov_key"] == prov_key:
                if priority > int(item["priority"]):  # type: ignore[arg-type]
                    item["priority"] = priority
                    item["exc"] = exc
                return
        outcomes.append(
            {
                "prov_key": prov_key,
                "short_name": short_name,
                "entry_id": prov.config.entry_id or "",
                "priority": priority,
                "exc": exc,
            }
        )

    @staticmethod
    def _format_failure_summary(outcomes: list[dict[str, object]]) -> str:
        """Формирует компактную человекочитаемую сводку по всем проверенным провайдерам без сырого JSON."""
        name_totals: dict[str, int] = {}
        for item in outcomes:
            nm = str(item["short_name"])
            name_totals[nm] = name_totals.get(nm, 0) + 1

        seen_counts: dict[str, int] = {}
        parts: list[str] = []
        for item in outcomes:
            nm = str(item["short_name"])
            seen_counts[nm] = seen_counts.get(nm, 0) + 1
            display = f"{nm} #{seen_counts[nm]}" if name_totals[nm] > 1 else nm
            reason = short_llm_error_ru(item["exc"])  # type: ignore[arg-type]
            parts.append(f"{display} — {reason}")

        return f"Не ответил ни один LLM: {'; '.join(parts)}."

    def complete_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema_cls: type[T],
    ) -> tuple[T, LLMCallResult]:
        """Отправляет запрос по цепочке провайдеров до первого валидного Pydantic-ответа."""
        if not self.providers:
            raise RuntimeError("Нет ни одного настроенного LLM-провайдера (проверьте API-ключи в .env).")

        provider_outcomes: list[dict[str, object]] = []

        for idx, prov in enumerate(self.providers):
            has_next = idx + 1 < len(self.providers)
            raw_prov_name = (prov.config.provider_name or prov.config.provider).strip()
            prov_kind = infer_provider_kind(raw_prov_name, prov.config.base_url)
            is_gemini = prov_kind == "gemini"
            key_count = max(1, int(getattr(prov, "key_count", 1) or 1)) if is_gemini else 1

            prov_scope_id = prov.config.entry_id or prov.label
            # Мгновенный пропуск провайдера, если провайдер или его ключ(и) уже вернули 401/402 в этой сессии
            dead_info = get_dead_api_key_info(
                prov_kind,
                prov.api_key,
                base_url=prov.config.base_url,
                scope_id=prov_scope_id,
                target_store=self._dead_keys,
            )
            if dead_info is not None:
                already_logged_prov = any(
                    infer_provider_kind(str(it.get("prov_kind") or ""), "") == prov_kind
                    and classify_dead_key_error(str(it.get("exc") or ""))[0]
                    for it in provider_outcomes
                )
                if not already_logged_prov:
                    dead_exc = RuntimeError(f"{dead_info['code']} {dead_info['reason']}")
                    self._record_provider_error(provider_outcomes, prov, dead_exc, 3)
                    provider_outcomes[-1]["prov_kind"] = prov_kind
                logger.debug(
                    "LLM %s пропущен без запроса (провайдер/ключ помечен мёртвым %s: %s).",
                    prov.label,
                    dead_info["code"],
                    dead_info["reason"],
                )
                continue

            # Если у Gemini пул из нескольких ключей и текущий индекс указывает на мёртвый ключ — перекручиваем на живой
            if is_gemini and key_count > 1:
                for _ in range(key_count):
                    cur_k = getattr(prov, "current_api_key", prov.api_key)
                    if get_dead_api_key_info("gemini", cur_k, target_store=self._dead_keys) is None:
                        break
                    if not getattr(prov, "rotate_key", lambda: False)():
                        break

            key_cap = int(getattr(prov, "_max_key_attempts_cap", 0) or 0)
            if is_gemini and key_count > 1:
                max_attempts = min(key_count, key_cap) if key_cap > 0 else key_count
            else:
                max_attempts = max(1, prov.config.max_retries)
            has_fallback_option = has_next or is_gemini
            last_was_overloaded_or_rl = False
            last_was_not_found = False
            last_was_payload_too_large = False
            provider_marked_dead = False

            for attempt in range(1, max_attempts + 1):
                cur_key_idx = int(getattr(prov, "current_key_index", 0) or 0)
                active_key = str(getattr(prov, "current_api_key", prov.api_key) or "").strip()
                try:
                    return self._call_single_attempt(prov, system_prompt, user_prompt, schema_cls)
                except Exception as exc:
                    self.usage.errors += 1
                    is_too_large = is_payload_too_large_error(exc)
                    is_overloaded, is_rate_limit, is_auth, is_not_found, priority = _classify_error(exc)
                    self._record_provider_error(provider_outcomes, prov, exc, priority)
                    provider_outcomes[-1]["prov_kind"] = prov_kind
                    short_reason = short_llm_error_ru(exc)

                    if is_too_large:
                        last_was_payload_too_large = True
                        logger.warning(
                            "LLM %s: %s — мгновенное сжатие промпта и переключение модели (0с ожидания).",
                            prov.label,
                            short_reason,
                        )
                        break

                    last_was_overloaded_or_rl = is_overloaded or is_rate_limit
                    last_was_not_found = is_not_found

                    is_dead_err, dead_code = classify_dead_key_error(exc)
                    whole_prov = (not (is_gemini and key_count > 1)) or dead_code == "402"
                    marked = mark_dead_api_key(
                        prov_kind,
                        active_key,
                        exc,
                        base_url=prov.config.base_url,
                        scope_id=prov_scope_id,
                        model=prov.config.model,
                        mark_whole_provider=whole_prov,
                        target_store=self._dead_keys,
                    )
                    if marked is not None:
                        if whole_prov:
                            provider_marked_dead = True
                        logger.warning(
                            "LLM %s вернул %s (%s) — %s до конца сессии.",
                            prov.label,
                            marked["code"],
                            short_reason,
                            "весь провайдер отключён" if whole_prov else "ключ помечен нерабочим",
                        )

                    # Ротация нескольких ключей Gemini при 429, 503, 403, 401 или таймауте
                    if is_gemini and key_count > 1 and not provider_marked_dead and (is_overloaded or is_rate_limit or is_auth):
                        rotated_alive = False
                        for _ in range(key_count - 1):
                            if not getattr(prov, "rotate_key", lambda: False)():
                                break
                            cand_k = getattr(prov, "current_api_key", prov.api_key)
                            if get_dead_api_key_info("gemini", cand_k, target_store=self._dead_keys) is None:
                                rotated_alive = True
                                break
                        if attempt < key_count and rotated_alive:
                            logger.warning(
                                "LLM %s (key #%d/%d): %s — переключаемся на следующий ключ.",
                                prov.label,
                                cur_key_idx + 1,
                                key_count,
                                short_reason,
                            )
                            continue
                        if is_dead_err:
                            mark_dead_api_key(
                                "gemini",
                                active_key,
                                exc,
                                model=prov.config.model,
                                mark_whole_provider=True,
                                target_store=self._dead_keys,
                            )
                            provider_marked_dead = True
                        logger.warning(
                            "LLM %s (key #%d/%d): %s — все ключи Gemini отказали, переход на резерв.",
                            prov.label,
                            cur_key_idx + 1,
                            key_count,
                            short_reason,
                        )
                        break

                    if is_auth or is_not_found or provider_marked_dead:
                        logger.warning("LLM %s: %s — переход на резерв.", prov.label, short_reason)
                        break

                    # При временной перегрузке (503/таймаут) или лимите (429) и наличии резерва —
                    # не застреваем на ретраях, а быстро переключаемся дальше по цепочке
                    if (is_overloaded or is_rate_limit) and has_fallback_option:
                        logger.warning("LLM %s: %s — переключение на резерв.", prov.label, short_reason)
                        break

                    if attempt < max_attempts:
                        base_wait = 12.0 if is_rate_limit else (3.0 if is_overloaded else float(attempt * 2.5))
                        wait = base_wait * self.retry_sleep_scale
                        logger.warning(
                            "LLM %s ошибка (попытка %d/%d): %s. Пауза %.1fс...",
                            prov.label,
                            attempt,
                            max_attempts,
                            short_reason,
                            wait,
                        )
                        if wait > 0:
                            time.sleep(wait)

            # 1) Мгновенная обработка HTTP 413 (0с без sleep): сжатие промпта + переключение на модель с большим окном/TPM
            if last_was_payload_too_large and not provider_marked_dead:
                compact_sys, compact_usr = compact_prompts_for_payload_limit(system_prompt, user_prompt)
                was_compacted = (len(compact_sys) + len(compact_usr)) < (len(system_prompt) + len(user_prompt))
                tried_alt = False
                if not is_gemini:
                    can_try_oai_413 = self._allow_create_sibling or (prov.clone_for_model("probe") is not None)
                    if can_try_oai_413:
                        live_models = self._get_cached_live_models(
                            prov_kind,
                            prov.api_key,
                            prov.config.base_url,
                        )
                        best_413_model = pick_best_chat_model(live_models, exclude={prov.config.model})
                        if (
                            best_413_model is None
                            and prov_kind == "groq"
                            and (prov.config.model or "").strip().lower() != "llama-3.3-70b-versatile"
                        ):
                            best_413_model = "llama-3.3-70b-versatile"
                        if best_413_model:
                            alt_413 = self._spawn_alt_model_provider(prov, best_413_model, entry_suffix="413_fallback")
                            if alt_413 is not None:
                                tried_alt = True
                                logger.info(
                                    "LLM 413 fallback (%s): переключение с %s на %s со сжатым промптом (%d -> %d симв.).",
                                    prov_kind,
                                    prov.config.model or "<empty>",
                                    best_413_model,
                                    len(system_prompt) + len(user_prompt),
                                    len(compact_sys) + len(compact_usr),
                                )
                                try:
                                    return self._call_single_attempt(alt_413, compact_sys, compact_usr, schema_cls)
                                except Exception as alt_413_exc:
                                    self.usage.errors += 1
                                    _, _, _, alt_is_404, alt_prio = _classify_error(alt_413_exc)
                                    mark_dead_api_key(
                                        prov_kind,
                                        alt_413.api_key,
                                        alt_413_exc,
                                        base_url=alt_413.config.base_url,
                                        scope_id=prov_scope_id,
                                        model=alt_413.config.model,
                                        mark_whole_provider=True,
                                        target_store=self._dead_keys,
                                    )
                                    self._record_provider_error(provider_outcomes, alt_413, alt_413_exc, alt_prio)
                                    if alt_is_404 and was_compacted:
                                        tried_alt = False
                if not tried_alt and was_compacted:
                    logger.info(
                        "LLM 413 fallback (%s): повтор на %s со сжатым промптом (%d -> %d симв.).",
                        prov_kind,
                        prov.label,
                        len(system_prompt) + len(user_prompt),
                        len(compact_sys) + len(compact_usr),
                    )
                    try:
                        return self._call_single_attempt(prov, compact_sys, compact_usr, schema_cls)
                    except Exception as comp_exc:
                        self.usage.errors += 1
                        _, _, _, _, comp_prio = _classify_error(comp_exc)
                        self._record_provider_error(provider_outcomes, prov, comp_exc, comp_prio)

            # 2) Автоподбор живой модели внутри OpenAI-compatible провайдера (Mistral/Groq/OpenRouter/etc.)
            #    при 404, 429, 503/таймауте (но НЕ при 401/402 и НЕ после обработки 413)
            elif (
                not is_gemini
                and not provider_marked_dead
                and (last_was_not_found or last_was_overloaded_or_rl or not (prov.config.model or "").strip())
            ):
                can_try_oai_live = self._allow_create_sibling or (prov.clone_for_model("probe") is not None)
                if can_try_oai_live:
                    live_models = self._get_cached_live_models(
                        prov_kind,
                        prov.api_key,
                        prov.config.base_url,
                    )
                    best_model = pick_best_chat_model(live_models, exclude={prov.config.model})
                    if best_model:
                        alt_prov = self._spawn_alt_model_provider(prov, best_model, entry_suffix="live_auto")
                        if alt_prov is not None:
                            logger.info(
                                "LLM fallback (%s): модель %s недоступна/перегружена, пробуем живую модель %s.",
                                prov_kind,
                                prov.config.model or "<empty>",
                                best_model,
                            )
                            try:
                                return self._call_single_attempt(alt_prov, system_prompt, user_prompt, schema_cls)
                            except Exception as alt_exc:
                                self.usage.errors += 1
                                mark_dead_api_key(
                                    prov_kind,
                                    alt_prov.api_key,
                                    alt_exc,
                                    base_url=alt_prov.config.base_url,
                                    scope_id=prov_scope_id,
                                    model=alt_prov.config.model,
                                    mark_whole_provider=True,
                                    target_store=self._dead_keys,
                                )
                                _, _, _, _, alt_prio = _classify_error(alt_exc)
                                self._record_provider_error(provider_outcomes, alt_prov, alt_exc, alt_prio)
                                logger.warning(
                                    "LLM %s: %s — переход к следующему провайдеру.",
                                    alt_prov.label,
                                    short_llm_error_ru(alt_exc),
                                )

            if has_next:
                logger.info(
                    "LLM fallback: переключение с %s на %s.",
                    prov.label,
                    self.providers[idx + 1].label,
                )

        raise RuntimeError(self._format_failure_summary(provider_outcomes))
