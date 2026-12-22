"""Провайдеры LLM: Google Gemini и OpenAI-совместимые API (OpenRouter, DeepSeek, Groq, Ollama)."""

from __future__ import annotations

import logging
import re
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from job_radar.config_schema import (
    LLMProviderConfig,
    default_base_url_for_provider,
    default_model_for_provider,
    infer_provider_kind,
)

logger = logging.getLogger(__name__)


@dataclass
class LLMCallResult:
    raw_text: str
    model: str
    provider: str
    input_tokens: int = 0
    output_tokens: int = 0


def extract_json_text(raw: str) -> str:
    """Аккуратно извлекает JSON-объект или массив из ответа LLM (снимает <think> и markdown-обёртки)."""
    text = (raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"<(?:think|thought|reasoning)\b[^>]*>[\s\S]*?</(?:think|thought|reasoning)>", "", text, flags=re.IGNORECASE).strip()
    if "</think>" in text.lower():
        text = re.split(r"</think>", text, flags=re.IGNORECASE)[-1].strip()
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


ALLOWED_GEMINI_MODEL = "gemini-3.5-flash-lite"


def _is_gemini_endpoint(provider_or_name: str, base_url: str = "") -> bool:
    """Возвращает True, если провайдер или URL относится напрямую к Google Gemini API."""
    url_low = (base_url or "").strip().lower()
    if "generativelanguage.googleapis.com" in url_low:
        return True
    return infer_provider_kind(provider_or_name, base_url) == "gemini"


class BaseLLMProvider(ABC):
    """Абстрактный провайдер LLM с встроенным RPM rate-limiter'ом."""

    def __init__(self, config: LLMProviderConfig, api_key: str) -> None:
        self.config = config
        self.api_key = api_key
        self._max_key_attempts_cap: int = 0
        self._lock = threading.Lock()
        self._last_call_ts = 0.0

    @property
    def label(self) -> str:
        name = self.config.provider_name or self.config.provider
        return f"{name}:{self.config.model}"

    @property
    def current_api_key(self) -> str:
        return (self.api_key or "").strip()

    def reset_rate_limit_window(self) -> None:
        """Сбрасывает таймер RPM-лимитера для мгновенного 413-fallback без ожидания."""
        with self._lock:
            self._last_call_ts = 0.0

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

    def clone_for_model(self, model: str) -> BaseLLMProvider | None:
        """Создаёт провайдер для соседней модели на том же ключе (переопределяется в GeminiProvider)."""
        return None


def parse_api_keys(raw_key: str) -> list[str]:
    """Разбирает строку с одним или несколькими API-ключами (через запятую или перенос строки)."""
    if not raw_key:
        return []
    parts = re.split(r"[,\r\n]+", raw_key)
    seen: set[str] = set()
    keys: list[str] = []
    for part in parts:
        cleaned = part.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            keys.append(cleaned)
    return keys


class GeminiProvider(BaseLLMProvider):
    """Провайдер Google Gemini через официальный SDK google-genai с ротацией ключей."""

    def __init__(self, config: LLMProviderConfig, api_key: str) -> None:
        if config.model != ALLOWED_GEMINI_MODEL:
            config = config.model_copy(update={"model": ALLOWED_GEMINI_MODEL})
        super().__init__(config, api_key)
        from google.genai import types

        timeout_sec = max(1.0, min(float(config.timeout_sec or 45.0), 60.0))
        self._http_opts = types.HttpOptions(
            timeout=int(timeout_sec * 1000),
            retry_options=types.HttpRetryOptions(attempts=1),
        )
        self._keys: list[str] = parse_api_keys(api_key)
        if not self._keys and (api_key or "").strip():
            self._keys = [api_key.strip()]
        self._key_idx: int = 0
        self._clients: dict[int, Any] = {}

    @property
    def key_count(self) -> int:
        return len(self._keys)

    @property
    def current_key_index(self) -> int:
        return self._key_idx

    @property
    def current_api_key(self) -> str:
        if self._keys and 0 <= self._key_idx < len(self._keys):
            return self._keys[self._key_idx]
        return (self.api_key or "").strip()

    def rotate_key(self) -> bool:
        """Переключает на следующий ключ по кругу. Возвращает False, если ключ один."""
        with self._lock:
            if len(self._keys) <= 1:
                return False
            self._key_idx = (self._key_idx + 1) % len(self._keys)
            return True

    def _get_client(self, idx: int) -> Any:
        with self._lock:
            if idx not in self._clients:
                from google import genai

                key = self._keys[idx] if idx < len(self._keys) else self.api_key
                self._clients[idx] = genai.Client(api_key=key, http_options=self._http_opts)
            return self._clients[idx]

    def clone_for_model(
        self,
        model: str,
        *,
        temperature: float | None = None,
        max_retries: int = 1,
        timeout_sec: int | None = None,
    ) -> BaseLLMProvider | None:
        from google.genai import types

        updates: dict[str, Any] = {
            "model": ALLOWED_GEMINI_MODEL,
            "max_retries": max_retries,
            "entry_id": f"{self.config.entry_id or 'primary'}_sibling",
        }
        if temperature is not None:
            updates["temperature"] = temperature
        if timeout_sec is not None:
            updates["timeout_sec"] = timeout_sec
        new_cfg = self.config.model_copy(update=updates)
        clone = GeminiProvider.__new__(GeminiProvider)
        BaseLLMProvider.__init__(clone, new_cfg, self.api_key)
        if timeout_sec is not None:
            clone._http_opts = types.HttpOptions(
                timeout=int(max(5.0, float(timeout_sec)) * 1000),
                retry_options=types.HttpRetryOptions(attempts=1),
            )
            clone._clients = {}
        else:
            clone._http_opts = self._http_opts
            clone._clients = self._clients
        clone._keys = self._keys
        clone._key_idx = self._key_idx
        return clone

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        from google.genai import types

        self._wait_rate_limit()
        client = self._get_client(self._key_idx)
        response = client.models.generate_content(
            model=ALLOWED_GEMINI_MODEL,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=self.config.temperature,
                response_mime_type="application/json",
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            ),
        )
        raw = (response.text or "").strip()
        usage = getattr(response, "usage_metadata", None)
        in_tok = int(getattr(usage, "prompt_token_count", 0) or 0) if usage else 0
        out_tok = int(getattr(usage, "candidates_token_count", 0) or 0) if usage else 0
        return LLMCallResult(
            raw_text=raw,
            model=ALLOWED_GEMINI_MODEL,
            provider="gemini",
            input_tokens=in_tok,
            output_tokens=out_tok,
        )


class OpenAICompatibleProvider(BaseLLMProvider):
    """Провайдер для OpenAI, OpenRouter, DeepSeek, Groq, Ollama, Together и любых OpenAI-совместимых API."""

    def __init__(self, config: LLMProviderConfig, api_key: str) -> None:
        if _is_gemini_endpoint(config.provider_name or config.provider, config.base_url):
            if config.model != ALLOWED_GEMINI_MODEL:
                config = config.model_copy(update={"model": ALLOWED_GEMINI_MODEL})
        super().__init__(config, api_key)
        from openai import OpenAI

        timeout_sec = max(1.0, min(float(config.timeout_sec or 45.0), 60.0))
        kwargs: dict[str, Any] = {
            "api_key": api_key or "local-no-key",
            "timeout": timeout_sec,
            "max_retries": 0,
        }
        if config.base_url:
            kwargs["base_url"] = config.base_url
        self._client = OpenAI(**kwargs)

    def clone_for_model(
        self,
        model: str,
        *,
        temperature: float | None = None,
        max_retries: int = 1,
    ) -> BaseLLMProvider | None:
        effective_model = (
            ALLOWED_GEMINI_MODEL
            if _is_gemini_endpoint(self.config.provider_name or self.config.provider, self.config.base_url)
            else model
        )
        updates: dict[str, Any] = {
            "model": effective_model,
            "max_retries": max_retries,
            "entry_id": f"{self.config.entry_id or 'primary'}_auto_model",
        }
        if temperature is not None:
            updates["temperature"] = temperature
        new_cfg = self.config.model_copy(update=updates)
        clone = OpenAICompatibleProvider.__new__(OpenAICompatibleProvider)
        BaseLLMProvider.__init__(clone, new_cfg, self.api_key)
        clone._client = self._client
        return clone

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self._wait_rate_limit()
        effective_model = (
            ALLOWED_GEMINI_MODEL
            if _is_gemini_endpoint(self.config.provider_name or self.config.provider, self.config.base_url)
            else self.config.model
        )
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        out_budget = 1200 if (len(system_prompt) + len(user_prompt)) <= 6800 else 2048
        try:
            resp = self._client.chat.completions.create(
                model=effective_model,
                messages=messages,
                temperature=self.config.temperature,
                max_tokens=out_budget,
                response_format={"type": "json_object"},
            )
        except Exception as exc:
            err_low = str(exc).lower()
            if "response_format" in err_low:
                resp = self._client.chat.completions.create(
                    model=effective_model,
                    messages=messages,
                    temperature=self.config.temperature,
                    max_tokens=out_budget,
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
            model=effective_model,
            provider=self.config.provider_name or "openai_compatible",
            input_tokens=in_tok,
            output_tokens=out_tok,
        )


def format_provider_short_name(provider: str = "", model: str = "") -> str:
    """Форматирует компактное отображаемое имя провайдера и модели: например gemini (gemini-3.5-flash-lite)."""
    prov = (provider or "").strip()
    mod = (model or "").strip()
    if prov and mod:
        return f"{prov} ({mod})"
    return mod or prov


def short_llm_error_ru(exc: Exception | str) -> str:
    """Возвращает краткую человекочитаемую причину сбоя LLM без сырых словарей/JSON."""
    raw = str(exc or "").strip()
    low = raw.lower()
    upper = raw.upper()

    if (
        "503" in raw
        or "UNAVAILABLE" in upper
        or "high demand" in low
        or "overloaded" in low
        or "502" in raw
        or "504" in raw
    ):
        return "сервер перегружен (503)"
    if "429" in raw or "RESOURCE_EXHAUSTED" in upper or "rate limit" in low or "quota" in low:
        return "исчерпан лимит запросов (429)"
    if (
        "404" in raw
        or "NOT_FOUND" in upper
        or "does not exist" in low
        or "no longer available" in low
        or "model_not_found" in low
        or "model not found" in low
    ):
        return "модель недоступна (404)"
    if "413" in raw or "request too large" in low:
        return "превышен лимит размера запроса (413)"
    if "402" in raw or "payment required" in low or "need a subscription" in low:
        return "требуется подписка/баланс API (402)"
    if (
        "401" in raw
        or "403" in raw
        or "API_KEY_INVALID" in upper
        or "invalid api key" in low
        or "unauthorized" in low
        or "authentication" in low
    ):
        return "неверный API-ключ или нет доступа"
    if "timed out" in low or "timeout" in low:
        return "превышен таймаут ожидания"
    if (
        "connection" in low
        or "connect" in low
        or "name or service not known" in low
        or "getaddrinfo" in low
    ):
        return "нет соединения с сервером"
    if "500" in raw or "internal server error" in low or "500 internal" in low:
        return "внутренняя ошибка сервера (500)"

    # Извлекаем человекочитаемое поле message из сырых dict/JSON, если оно там есть, и вырезаем сырой JSON
    msg_match = re.search(r"""['"]message['"]\s*:\s*['"]([^'"]+)['"]""", raw)
    cleaned = msg_match.group(1).strip() if msg_match else re.sub(r"\{[\s\S]*\}", "", raw).strip(" .:-")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:140] if cleaned else "ошибка ответа от LLM"


def format_llm_error_ru(exc: Exception | str, *, provider: str = "", model: str = "") -> str:
    """Форматирует компактное сообщение об ошибке конкретного провайдера на русском без сырого JSON."""
    reason = short_llm_error_ru(exc)
    short_name = format_provider_short_name(provider, model)
    return f"{short_name} — {reason}" if short_name else reason


def create_provider(config: LLMProviderConfig) -> BaseLLMProvider | None:
    """Создаёт экземпляр провайдера, если задан API-ключ или используется локальный/кастомный endpoint."""
    api_key = config.resolve_api_key()
    base_url = (config.base_url or "").strip()
    is_local = any(h in base_url.lower() for h in ("localhost", "127.0.0.1", "ollama"))
    if config.provider == "gemini":
        if not api_key:
            return None
        return GeminiProvider(config, api_key)
    if config.provider == "openai_compatible":
        if not api_key:
            if config.provider_name == "ollama" or is_local:
                pass
            elif config.allow_empty_key and base_url:
                pass
            else:
                return None
        return OpenAICompatibleProvider(config, api_key)
    raise ValueError(f"Неизвестный LLM-провайдер: {config.provider}")


def test_llm_connection(
    *,
    provider: str,
    model: str,
    api_key: str = "",
    base_url: str = "",
    timeout_sec: float = 12.0,
) -> dict[str, Any]:
    """Выполняет короткую проверку подключения к указанной модели ('Ответь одним словом: OK')."""
    kind = "gemini" if _is_gemini_endpoint(provider, base_url) else infer_provider_kind(provider, base_url)
    clean_model = (
        ALLOWED_GEMINI_MODEL
        if kind == "gemini"
        else ((model or "").strip() or default_model_for_provider(kind))
    )
    raw_keys = parse_api_keys(api_key) if kind == "gemini" else []
    clean_key = raw_keys[0] if raw_keys else (api_key or "").strip()
    clean_url = "" if kind == "gemini" else ((base_url or "").strip() or default_base_url_for_provider(kind))

    if not clean_model:
        return {"ok": False, "latency_ms": 0, "error": "Не указано имя модели."}

    if kind not in ("ollama", "custom") and not clean_key:
        return {
            "ok": False,
            "latency_ms": 0,
            "error": f"Не указан API-ключ для провайдера {kind}.",
        }

    if kind == "custom" and not clean_url:
        return {
            "ok": False,
            "latency_ms": 0,
            "error": "Для кастомного OpenAI-compatible провайдера укажи Base URL.",
        }

    prompt = "Ответь одним словом: OK"
    started = time.perf_counter()
    try:
        if kind == "gemini":
            from google import genai
            from google.genai import types

            keys_to_try = raw_keys if raw_keys else [clean_key]
            last_gem_exc: Exception | None = None
            reply = ""
            for k_cand in keys_to_try:
                try:
                    try:
                        client = genai.Client(
                            api_key=k_cand,
                            http_options=types.HttpOptions(timeout=int(timeout_sec * 1000)),
                        )
                    except Exception:
                        client = genai.Client(api_key=k_cand)

                    resp = client.models.generate_content(
                        model=ALLOWED_GEMINI_MODEL,
                        contents=prompt,
                        config=types.GenerateContentConfig(temperature=0.0, max_output_tokens=16),
                    )
                    reply = (getattr(resp, "text", None) or "").strip()
                    last_gem_exc = None
                    break
                except Exception as g_exc:
                    last_gem_exc = g_exc
                    if "402" in str(g_exc) or "payment required" in str(g_exc).lower():
                        break
            if last_gem_exc is not None:
                raise last_gem_exc
        else:
            from openai import OpenAI

            kwargs: dict[str, Any] = {
                "api_key": clean_key or "local-no-key",
                "timeout": float(timeout_sec),
                "max_retries": 0,
            }
            if clean_url:
                kwargs["base_url"] = clean_url
            client = OpenAI(**kwargs)
            resp = client.chat.completions.create(
                model=clean_model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=16,
            )
            reply = ""
            if getattr(resp, "choices", None):
                reply = str(resp.choices[0].message.content or "").strip()

        latency_ms = max(1, int(round((time.perf_counter() - started) * 1000)))
        return {
            "ok": True,
            "latency_ms": latency_ms,
            "reply": reply[:120] or "OK",
            "provider": kind,
            "model": clean_model,
        }
    except Exception as exc:
        latency_ms = max(1, int(round((time.perf_counter() - started) * 1000)))
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "error": format_llm_error_ru(exc, provider=kind, model=clean_model),
            "provider": kind,
            "model": clean_model,
        }
