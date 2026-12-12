"""Мульти-LLM роутер с автоматическим fallback между провайдерами, retry и учётом токенов."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TypeVar

from pydantic import BaseModel

from job_radar.config_schema import LLMConfig
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult, create_provider, extract_json_text

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


@dataclass
class RouterUsageStats:
    calls: int = 0
    errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


DEFAULT_GEMINI_FALLBACKS = (
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
)


class LLMRouter:
    """Управляет цепочкой LLM-провайдеров [primary, *fallbacks] и валидирует JSON через Pydantic."""

    def __init__(self, providers: list[BaseLLMProvider], retry_sleep_scale: float = 1.0) -> None:
        self.providers = providers
        self.retry_sleep_scale = retry_sleep_scale
        self.usage = RouterUsageStats()

    @classmethod
    def from_config(cls, config: LLMConfig) -> LLMRouter:
        configs = [config.primary, *config.fallbacks]
        # Если основной провайдер — Gemini и явные fallbacks не заданы, добавляем бесплатную цепочку моделей Gemini
        if config.primary.provider == "gemini" and not config.fallbacks:
            for fb_model in DEFAULT_GEMINI_FALLBACKS:
                if fb_model != config.primary.model:
                    configs.append(config.primary.model_copy(update={"model": fb_model, "max_retries": 2}))

        providers: list[BaseLLMProvider] = []
        for p_cfg in configs:
            try:
                prov = create_provider(p_cfg)
                if prov is not None:
                    providers.append(prov)
            except Exception as exc:
                logger.warning("Не удалось инициализировать LLM-провайдер %s:%s: %s", p_cfg.provider, p_cfg.model, exc)
        return cls(providers=providers)

    @property
    def is_available(self) -> bool:
        return bool(self.providers)

    def complete_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema_cls: type[T],
    ) -> tuple[T, LLMCallResult]:
        """Отправляет запрос по цепочке провайдеров до первого валидного Pydantic-ответа."""
        if not self.providers:
            raise RuntimeError("Нет ни одного настроенного LLM-провайдера (проверьте API-ключи в .env).")

        last_err: Exception | None = None
        for idx, prov in enumerate(self.providers):
            max_attempts = max(1, prov.config.max_retries)
            for attempt in range(1, max_attempts + 1):
                try:
                    res = prov.complete_json(system_prompt, user_prompt)
                    self.usage.calls += 1
                    self.usage.input_tokens += res.input_tokens
                    self.usage.output_tokens += res.output_tokens

                    json_text = extract_json_text(res.raw_text)
                    parsed = schema_cls.model_validate_json(json_text)
                    return parsed, res
                except Exception as exc:
                    last_err = exc
                    self.usage.errors += 1
                    err_str = str(exc)
                    is_rate_limit = "429" in err_str or "RESOURCE_EXHAUSTED" in err_str or "rate limit" in err_str.lower()
                    is_auth = "401" in err_str or "403" in err_str or "API_KEY_INVALID" in err_str
                    is_not_found = "404" in err_str or "NOT_FOUND" in err_str or "no longer available" in err_str.lower()

                    if is_auth or is_not_found:
                        reason = "модель недоступна (404)" if is_not_found else "ошибка доступа/ключа"
                        logger.warning("LLM %s: %s, мгновенный переход на fallback.", prov.label, reason)
                        break

                    # Если есть резервный провайдер и пойман 429 на последней/первой попытке — не ждём долго
                    has_next = idx + 1 < len(self.providers)
                    if is_rate_limit and has_next and attempt >= 2:
                        logger.warning("LLM %s: лимит 429 — переключаемся на резервный провайдер.", prov.label)
                        break

                    if attempt < max_attempts:
                        base_wait = 15.0 if is_rate_limit else float(attempt * 2.5)
                        wait = base_wait * self.retry_sleep_scale
                        logger.warning(
                            "LLM %s ошибка (попытка %d/%d): %s. Пауза %.1fс...",
                            prov.label,
                            attempt,
                            max_attempts,
                            "429 rate limit" if is_rate_limit else err_str[:180],
                            wait,
                        )
                        if wait > 0:
                            time.sleep(wait)

            if idx + 1 < len(self.providers):
                logger.info(
                    "LLM fallback: переключение с %s на %s.",
                    prov.label,
                    self.providers[idx + 1].label,
                )

        raise RuntimeError(f"Все LLM-провайдеры завершились ошибкой. Последняя ошибка: {last_err}")
