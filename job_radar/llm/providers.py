"""Провайдеры LLM: Google Gemini и OpenAI-совместимые API (OpenRouter, DeepSeek, Groq, Ollama)."""

from __future__ import annotations

import logging
import re
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from job_radar.config_schema import LLMProviderConfig

logger = logging.getLogger(__name__)


@dataclass
class LLMCallResult:
    raw_text: str
    model: str
    provider: str
    input_tokens: int = 0
    output_tokens: int = 0


def extract_json_text(raw: str) -> str:
    """Аккуратно извлекает JSON-объект или массив из ответа LLM (снимает markdown-обёртки)."""
    text = (raw or "").strip()
    if not text:
        return ""
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    if text.startswith(("{", "[")):
        return text
    # Ищем первый '{' и последний '}'
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


class BaseLLMProvider(ABC):
    """Абстрактный провайдер LLM с встроенным RPM rate-limiter'ом."""

    def __init__(self, config: LLMProviderConfig, api_key: str) -> None:
        self.config = config
        self.api_key = api_key
        self._lock = threading.Lock()
        self._last_call_ts = 0.0

    @property
    def label(self) -> str:
        return f"{self.config.provider}:{self.config.model}"

    def _wait_rate_limit(self) -> None:
        rpm = self.config.rpm_limit
        if rpm <= 0:
            return
        min_interval = 60.0 / rpm
        sleep_for = 0.0
        with self._lock:
            now = time.monotonic()
            if self._last_call_ts > 0:
                target = self._last_call_ts + min_interval
                if target > now:
                    sleep_for = target - now
                    self._last_call_ts = target
                else:
                    self._last_call_ts = now
            else:
                self._last_call_ts = now
        if sleep_for > 0:
            time.sleep(sleep_for)

    @abstractmethod
    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        """Выполняет запрос к LLM в JSON-режиме и возвращает сырой текст + статистику токенов."""


class GeminiProvider(BaseLLMProvider):
    """Провайдер Google Gemini через официальный SDK google-genai."""

    def __init__(self, config: LLMProviderConfig, api_key: str) -> None:
        super().__init__(config, api_key)
        from google import genai

        self._client = genai.Client(api_key=api_key)

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        from google.genai import types

        self._wait_rate_limit()
        response = self._client.models.generate_content(
            model=self.config.model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=self.config.temperature,
                response_mime_type="application/json",
            ),
        )
        raw = (response.text or "").strip()
        usage = getattr(response, "usage_metadata", None)
        in_tok = int(getattr(usage, "prompt_token_count", 0) or 0) if usage else 0
        out_tok = int(getattr(usage, "candidates_token_count", 0) or 0) if usage else 0
        return LLMCallResult(
            raw_text=raw,
            model=self.config.model,
            provider="gemini",
            input_tokens=in_tok,
            output_tokens=out_tok,
        )


class OpenAICompatibleProvider(BaseLLMProvider):
    """Провайдер для OpenAI, OpenRouter, DeepSeek, Groq, Ollama, Together и любых OpenAI-совместимых API."""

    def __init__(self, config: LLMProviderConfig, api_key: str) -> None:
        super().__init__(config, api_key)
        from openai import OpenAI

        kwargs: dict[str, Any] = {
            "api_key": api_key or "local-no-key",
            "timeout": float(config.timeout_sec),
        }
        if config.base_url:
            kwargs["base_url"] = config.base_url
        self._client = OpenAI(**kwargs)

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self._wait_rate_limit()
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        try:
            resp = self._client.chat.completions.create(
                model=self.config.model,
                messages=messages,
                temperature=self.config.temperature,
                response_format={"type": "json_object"},
            )
        except Exception as exc:
            # Некоторые локальные модели (Ollama) не поддерживают response_format=json_object
            if "response_format" in str(exc).lower():
                resp = self._client.chat.completions.create(
                    model=self.config.model,
                    messages=messages,
                    temperature=self.config.temperature,
                )
            else:
                raise

        content = ""
        if resp.choices:
            content = str(resp.choices[0].message.content or "").strip()
        usage = getattr(resp, "usage", None)
        in_tok = int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
        out_tok = int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0
        return LLMCallResult(
            raw_text=content,
            model=self.config.model,
            provider="openai_compatible",
            input_tokens=in_tok,
            output_tokens=out_tok,
        )


def create_provider(config: LLMProviderConfig) -> BaseLLMProvider | None:
    """Создаёт экземпляр провайдера, если задан API-ключ или используется локальный endpoint."""
    api_key = config.resolve_api_key()
    is_local = any(h in (config.base_url or "").lower() for h in ("localhost", "127.0.0.1", "ollama"))
    if not api_key and not is_local:
        return None
    if config.provider == "gemini":
        return GeminiProvider(config, api_key)
    if config.provider == "openai_compatible":
        return OpenAICompatibleProvider(config, api_key)
    raise ValueError(f"Неизвестный LLM-провайдер: {config.provider}")
