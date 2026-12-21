"""Автотесты цепочки LLM-провайдеров, failover в LLMRouter, /api/test-llm и GUI вкладки 1."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest
import requests
import yaml
from pydantic import BaseModel

from job_radar.config_schema import (
    LLM_PROVIDER_CATALOG,
    LLMConfig,
    LLMProviderConfig,
    LLMProviderEntry,
    load_runtime_settings,
)
from job_radar.gui_setup import (
    PROVIDER_MODELS,
    PROVIDER_PRESETS,
    _clean_error_for_ui,
    create_setup_server,
    load_gui_state,
)
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult, short_llm_error_ru
from job_radar.llm.router import DEFAULT_GEMINI_FALLBACKS, LLMRouter, fetch_live_models, pick_best_chat_model


class _PingSchema(BaseModel):
    ok: bool
    source: str = ""


class _MockProvider(BaseLLMProvider):
    def __init__(
        self,
        responses: list[str | Exception],
        *,
        provider_name: str,
        model: str,
        entry_id: str = "",
        max_retries: int = 3,
    ) -> None:
        cfg = LLMProviderConfig(
            provider="gemini" if provider_name == "gemini" else "openai_compatible",
            provider_name=provider_name,
            entry_id=entry_id,
            model=model,
            rpm_limit=0,
            max_retries=max_retries,
        )
        super().__init__(cfg, api_key="test-key")
        self._responses = list(responses)
        self.calls = 0

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls += 1
        item = self._responses.pop(0) if self._responses else RuntimeError("unexpected call")
        if isinstance(item, Exception):
            raise item
        return LLMCallResult(
            raw_text=item,
            model=self.config.model,
            provider=self.config.provider_name or self.config.provider,
            input_tokens=10,
            output_tokens=5,
        )


def test_llm_providers_config_yaml_roundtrip_and_legacy_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Очищаем потенциальные переменные окружения от предыдущих тестов
    for var in (
        "GEMINI_API_KEY",
        "GEMINI_API_KEY_2",
        "GROQ_API_KEY",
        "OPENROUTER_API_KEY",
        "LLM_PROVIDER",
        "LLM_MODEL",
        "LLM_BASE_URL",
        "LLM_API_KEY",
        "LLM_FALLBACK_PROVIDER",
        "LLM_FALLBACK_MODEL",
        "LLM_FALLBACK_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)

    # 1. Новый формат с несколькими LLMProviderEntry (основной + клонированный Gemini + Groq)
    env_path = tmp_path / ".env"
    env_path.write_text(
        "GEMINI_API_KEY=gem_key_1\nGEMINI_API_KEY_2=gem_key_2\nGROQ_API_KEY=groq_key_1\n",
        encoding="utf-8",
    )
    cfg_path = tmp_path / "config.yaml"
    cfg_dict = {
        "version": 2,
        "llm": {
            "providers": [
                {
                    "id": "primary",
                    "provider": "gemini",
                    "model": "gemini-3.5-flash-lite",
                    "api_key_env": "GEMINI_API_KEY",
                    "base_url": "",
                    "enabled": True,
                },
                {
                    "id": "backup_1",
                    "provider": "gemini",
                    "model": "gemini-3.5-flash",
                    "api_key_env": "GEMINI_API_KEY_2",
                    "base_url": "",
                    "enabled": True,
                },
                {
                    "id": "backup_2",
                    "provider": "groq",
                    "model": "llama-3.1-8b-instant",
                    "api_key_env": "GROQ_API_KEY",
                    "base_url": "https://api.groq.com/openai/v1",
                    "enabled": False,
                },
            ]
        },
        "profiles": [{"id": "p1", "name": "Test", "bio": "Python"}],
    }
    cfg_path.write_text(yaml.safe_dump(cfg_dict, allow_unicode=True, sort_keys=False), encoding="utf-8")

    settings = load_runtime_settings(config_path=cfg_path, base_dir=tmp_path, env_file=env_path)
    chain = settings.config.llm.resolved_providers()
    assert len(chain) == 3
    assert [e.id for e in chain] == ["primary", "backup_1", "backup_2"]
    assert chain[0].resolve_api_key() == "gem_key_1"
    assert chain[1].resolve_api_key() == "gem_key_2"
    assert chain[2].enabled is False
    assert chain[2].base_url == "https://api.groq.com/openai/v1"

    # 2. Обратная совместимость со старым форматом primary + fallbacks (без providers)
    legacy_cfg = LLMConfig.model_validate(
        {
            "primary": {
                "provider": "gemini",
                "model": "gemini-3.5-flash-lite",
                "api_key_env": "GEMINI_API_KEY",
            },
            "fallbacks": [
                {
                    "provider": "openai_compatible",
                    "model": "llama-3.1-8b-instant",
                    "api_key_env": "GROQ_API_KEY",
                    "base_url": "https://api.groq.com/openai/v1",
                }
            ],
        }
    )
    assert legacy_cfg.providers == []
    resolved_legacy = legacy_cfg.resolved_providers()
    assert len(resolved_legacy) == 2
    assert resolved_legacy[0].id == "primary" and resolved_legacy[0].provider == "gemini"
    assert resolved_legacy[1].id == "backup_1" and resolved_legacy[1].provider == "groq"

    # 3. Обратная совместимость с плоскими legacy-полями primary_provider / primary_model / fallback_providers
    flat_legacy = LLMConfig.model_validate(
        {
            "primary_provider": "groq",
            "primary_model": "llama-3.1-8b-instant",
            "fallback_providers": ["openrouter"],
        }
    )
    resolved_flat = flat_legacy.resolved_providers()
    assert resolved_flat[0].provider == "groq"
    assert resolved_flat[0].model == "llama-3.1-8b-instant"
    assert resolved_flat[1].provider == "openrouter"
    assert resolved_flat[1].base_url == "https://openrouter.ai/api/v1"


def test_deprecated_gemini_25_models_removed_and_503_priority_preserved() -> None:
    # Для Gemini разрешена строго только модель gemini-3.5-flash-lite
    assert "gemini-2.5-flash" not in DEFAULT_GEMINI_FALLBACKS
    assert "gemini-2.5-flash-lite" not in DEFAULT_GEMINI_FALLBACKS
    assert DEFAULT_GEMINI_FALLBACKS == ("gemini-3.5-flash-lite",)

    gem_catalog_models = LLM_PROVIDER_CATALOG["gemini"]["models"]
    assert gem_catalog_models == ["gemini-3.5-flash-lite"]

    gem_gui_models = PROVIDER_MODELS["Google Gemini (бесплатно)"]
    assert gem_gui_models == ["gemini-3.5-flash-lite"]

    # Устаревшая llama-3.3-70b-versatile удалена из дефолтного пресета Groq
    assert "llama-3.3-70b-versatile" not in LLM_PROVIDER_CATALOG["groq"]["models"]
    assert LLM_PROVIDER_CATALOG["groq"]["default_model"] == "llama-3.1-8b-instant"
    assert PROVIDER_PRESETS["Groq"][2] == "llama-3.1-8b-instant"
    assert "llama-3.3-70b-versatile" not in PROVIDER_MODELS["Groq"]
    assert set(LLM_PROVIDER_CATALOG["groq"]["models"]) >= {
        "llama-3.1-8b-instant",
        "qwen/qwen3-32b",
    }
    assert set(LLM_PROVIDER_CATALOG["openrouter"]["models"]) >= {
        "google/gemini-2.5-flash",
        "meta-llama/llama-3.3-70b-instruct:free",
        "deepseek/deepseek-chat-v3-0324:free",
    }

    # Проверка маппинга сырых словарей ошибок в чистые русские причины без {'error': ...}
    assert short_llm_error_ru("503 UNAVAILABLE. {'error': {'code': 503, 'message': 'high demand'}}") == "сервер перегружен (503)"
    assert short_llm_error_ru("429 RESOURCE_EXHAUSTED {'error': {'message': 'rate limit'}}") == "исчерпан лимит запросов (429)"
    assert short_llm_error_ru("Error code: 404 - {'error': {'message': 'The model does not exist'}}") == "модель недоступна (404)"
    assert short_llm_error_ru("401 API_KEY_INVALID {'error': {'status': 'UNAUTHENTICATED'}}") == "неверный API-ключ или нет доступа"
    assert "{'error'" not in _clean_error_for_ui("503 UNAVAILABLE {'error': {'code': 503}}")

    # Компактная однострочная сводка по каждому провайдеру без сырых словарей и дублирования текста
    p_503 = _MockProvider(
        [
            RuntimeError("503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is experiencing high demand'}}"),
            RuntimeError("503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is experiencing high demand'}}"),
        ],
        provider_name="gemini",
        model="gemini-3.5-flash-lite",
        entry_id="primary",
        max_retries=3,
    )
    p_404 = _MockProvider(
        [RuntimeError("Error code: 404 - {'error': {'message': 'The model llama-3.3-70b-versatile does not exist'}}")],
        provider_name="groq",
        model="llama-3.3-70b-versatile",
        entry_id="backup_1",
        max_retries=3,
    )
    router = LLMRouter(providers=[p_503, p_404], retry_sleep_scale=0.0)
    with pytest.raises(RuntimeError) as exc_info:
        router.complete_structured("sys", "usr", _PingSchema)

    msg = str(exc_info.value)
    assert msg == (
        "Не ответил ни один LLM: gemini (gemini-3.5-flash-lite) — сервер перегружен (503); "
        "groq (llama-3.3-70b-versatile) — модель недоступна (404)."
    )
    assert "{'error'" not in msg
    assert p_503.calls == 1
    assert p_404.calls == 1


def test_fetch_live_models_gemini_openai_and_error_safety(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    class _FakeResp:
        def __init__(self, status_code: int, payload: Any) -> None:
            self.status_code = status_code
            self._payload = payload

        def json(self) -> Any:
            return self._payload

    def _fake_get(url: str, headers: dict[str, str] | None = None, timeout: float = 8.0) -> _FakeResp:
        calls.append((url, dict(headers or {})))
        if "generativelanguage.googleapis.com" in url:
            if "key=bad_key" in url:
                return _FakeResp(401, {"error": {"message": "API_KEY_INVALID"}})
            return _FakeResp(
                200,
                {
                    "models": [
                        {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
                        {"name": "models/imagen-3.0-generate-002", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/veo-2.0-generate-001", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-2.5-flash-tts", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/aqa", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.0-flash", "supportedGenerationMethods": ["generateContent"]},
                    ]
                },
            )
        if "api.groq.com/openai/v1/models" in url:
            return _FakeResp(
                200,
                {
                    "data": [
                        {"id": "whisper-large-v3"},
                        {"id": "playai-tts"},
                        {"id": "llama-guard-3-8b"},
                        {"id": "text-embedding-3-small"},
                        {"id": "omni-moderation-latest"},
                        {"id": "dall-e-3"},
                        {"id": "llama-3.1-8b-instant"},
                        {"id": "qwen/qwen3-32b"},
                        {"id": "meta-llama/llama-4-scout-17b-16e-instruct"},
                        {"id": "llama-3.3-70b-specdec"},
                    ]
                },
            )
        raise requests.ConnectionError("network unreachable")

    monkeypatch.setattr("job_radar.llm.router.requests.get", _fake_get)

    # 1. Gemini: разрешена строго только gemini-3.5-flash-lite
    gem_models = fetch_live_models("gemini", "good_gem_key")
    assert gem_models == ["gemini-3.5-flash-lite"]
    assert "generativelanguage.googleapis.com/v1beta/models?key=good_gem_key" in calls[0][0]

    # 2. Groq (OpenAI-compatible): Bearer-токен, фильтрация не-чат моделей, приоритет 70b > 32b > 8b > instruct
    groq_models = fetch_live_models("groq", "groq_key_123")
    assert groq_models == [
        "llama-3.3-70b-specdec",
        "qwen/qwen3-32b",
        "llama-3.1-8b-instant",
        "meta-llama/llama-4-scout-17b-16e-instruct",
    ]
    assert calls[1][1].get("Authorization") == "Bearer groq_key_123"
    assert pick_best_chat_model(groq_models, exclude={"llama-3.3-70b-specdec"}) == "qwen/qwen3-32b"

    # 3. Ошибки ключа и сети безопасно возвращают []
    assert fetch_live_models("gemini", "bad_key") == []
    assert fetch_live_models("openrouter", "or_key") == []


def test_router_auto_switches_live_models_on_gemini_503_and_groq_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A) Gemini при 503 на единственном ключе не перебирает другие модели Gemini, а мгновенно переходит к резерву Groq
    monkeypatch.setenv("GEMINI_API_KEY", "gem_live_key")
    monkeypatch.setenv("GROQ_API_KEY", "groq_live_key")

    monkeypatch.setattr(
        "job_radar.llm.router.fetch_live_models",
        lambda prov, key, base_url="", timeout=8.0: ["qwen/qwen3-32b", "llama-3.1-8b-instant"],
    )

    gem_calls: list[str] = []

    def _fake_create_gem(cfg: LLMProviderConfig) -> BaseLLMProvider | None:
        prov_name = cfg.provider_name or cfg.provider

        class _GemTrack(_MockProvider):
            def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
                gem_calls.append(f"{prov_name}:{self.config.model}")
                return super().complete_json(system_prompt, user_prompt)

        if prov_name == "gemini":
            return _GemTrack(
                [RuntimeError("503 UNAVAILABLE")],
                provider_name="gemini",
                model=cfg.model,
                entry_id=cfg.entry_id,
                max_retries=2,
            )
        return _GemTrack(
            [json.dumps({"ok": True, "source": "groq_backup_ok"})],
            provider_name=prov_name,
            model=cfg.model,
            entry_id=cfg.entry_id,
            max_retries=1,
        )

    monkeypatch.setattr("job_radar.llm.router.create_provider", _fake_create_gem)
    gem_router = LLMRouter.from_config(
        LLMConfig(
            providers=[
                LLMProviderEntry(id="primary", provider="gemini", model="gemini-3.5-flash-lite", api_key_env="GEMINI_API_KEY"),
                LLMProviderEntry(id="backup_1", provider="groq", model="llama-3.1-8b-instant", api_key_env="GROQ_API_KEY"),
            ]
        )
    )
    gem_router.retry_sleep_scale = 0.0
    parsed_g, res_g = gem_router.complete_structured("sys", "usr", _PingSchema)
    assert parsed_g.source == "groq_backup_ok"
    assert res_g.model == "llama-3.1-8b-instant"
    assert gem_calls == [
        "gemini:gemini-3.5-flash-lite",
        "groq:llama-3.1-8b-instant",
    ]

    # B) Groq: выбранная устаревшая модель вернула 404 -> router вызывает fetch_live_models() и повторяет на qwen/qwen3-32b
    groq_calls: list[str] = []

    def _fake_create_groq(cfg: LLMProviderConfig) -> BaseLLMProvider | None:
        prov_name = cfg.provider_name or cfg.provider

        class _GroqTrack(_MockProvider):
            def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
                groq_calls.append(f"{prov_name}:{self.config.model}")
                return super().complete_json(system_prompt, user_prompt)

        if cfg.model == "llama-3.3-70b-versatile":
            return _GroqTrack(
                [RuntimeError("Error code: 404 - {'error': {'message': 'The model does not exist'}}")],
                provider_name="groq",
                model=cfg.model,
                entry_id=cfg.entry_id,
                max_retries=2,
            )
        return _GroqTrack(
            [json.dumps({"ok": True, "source": f"auto_groq:{cfg.model}"})],
            provider_name="groq",
            model=cfg.model,
            entry_id=cfg.entry_id,
            max_retries=1,
        )

    monkeypatch.setattr("job_radar.llm.router.create_provider", _fake_create_groq)
    groq_router = LLMRouter.from_config(
        LLMConfig(
            providers=[
                LLMProviderEntry(id="primary", provider="groq", model="llama-3.3-70b-versatile", api_key_env="GROQ_API_KEY"),
            ]
        )
    )
    groq_router.retry_sleep_scale = 0.0
    parsed_q, res_q = groq_router.complete_structured("sys", "usr", _PingSchema)
    assert parsed_q.source == "auto_groq:qwen/qwen3-32b"
    assert res_q.model == "qwen/qwen3-32b"
    assert groq_calls == ["groq:llama-3.3-70b-versatile", "groq:qwen/qwen3-32b"]


def test_router_rotates_gemini_comma_keys_then_falls_back_to_mistral_and_groq(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "gem_k1, gem_k2")
    monkeypatch.setenv("MISTRAL_API_KEY", "mistral_k1")
    monkeypatch.setenv("GROQ_API_KEY", "groq_k1")

    call_log: list[str] = []

    class _MultiKeyGemProvider(_MockProvider):
        def __init__(self, cfg: LLMProviderConfig, keys: list[str], responses: list[str | Exception]) -> None:
            super().__init__(responses, provider_name="gemini", model=cfg.model, entry_id=cfg.entry_id, max_retries=3)
            self._keys = keys
            self._idx = 0

        @property
        def key_count(self) -> int:
            return len(self._keys)

        @property
        def current_key_index(self) -> int:
            return self._idx

        def rotate_key(self) -> bool:
            if len(self._keys) <= 1:
                return False
            self._idx = (self._idx + 1) % len(self._keys)
            return True

        def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
            call_log.append(f"gemini:{self._keys[self._idx]}")
            return super().complete_json(system_prompt, user_prompt)

    def _fake_create_provider(cfg: LLMProviderConfig) -> BaseLLMProvider | None:
        prov_name = cfg.provider_name or cfg.provider
        if prov_name == "gemini":
            return _MultiKeyGemProvider(
                cfg,
                ["gem_k1", "gem_k2"],
                [RuntimeError("429 RESOURCE_EXHAUSTED"), json.dumps({"ok": True, "source": "rotated:gem_k2"})],
            )
        return _MockProvider(
            [json.dumps({"ok": True, "source": f"{prov_name}_backup"})],
            provider_name=prov_name,
            model=cfg.model,
            entry_id=cfg.entry_id,
            max_retries=1,
        )

    monkeypatch.setattr("job_radar.llm.router.create_provider", _fake_create_provider)

    llm_cfg = LLMConfig(
        providers=[
            LLMProviderEntry(id="primary", provider="gemini", model="gemini-3.5-flash-lite", api_key_env="GEMINI_API_KEY"),
            LLMProviderEntry(id="backup_1", provider="mistral", model="mistral-medium-latest", api_key_env="MISTRAL_API_KEY"),
            LLMProviderEntry(id="backup_2", provider="groq", model="llama-3.1-8b-instant", api_key_env="GROQ_API_KEY"),
        ]
    )

    router = LLMRouter.from_config(llm_cfg)
    router.retry_sleep_scale = 0.0
    parsed, res = router.complete_structured("sys", "usr", _PingSchema)
    assert parsed.ok is True
    assert parsed.source == "rotated:gem_k2"
    assert res.model == "gemini-3.5-flash-lite"
    assert call_log == ["gemini:gem_k1", "gemini:gem_k2"]

    # Если все ключи Gemini вернули 503 -> мгновенный переход на Mistral без застревания
    call_log.clear()

    def _fake_all_gem_down(cfg: LLMProviderConfig) -> BaseLLMProvider | None:
        prov_name = cfg.provider_name or cfg.provider
        if prov_name == "gemini":
            return _MultiKeyGemProvider(
                cfg,
                ["gem_k1", "gem_k2"],
                [RuntimeError("503 UNAVAILABLE"), RuntimeError("503 UNAVAILABLE")],
            )

        class _TrackOai(_MockProvider):
            def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
                call_log.append(f"{prov_name}:{self.config.model}")
                return super().complete_json(system_prompt, user_prompt)

        return _TrackOai(
            [json.dumps({"ok": True, "source": f"{prov_name}_ok"})],
            provider_name=prov_name,
            model=cfg.model,
            entry_id=cfg.entry_id,
            max_retries=1,
        )

    monkeypatch.setattr("job_radar.llm.router.create_provider", _fake_all_gem_down)
    router2 = LLMRouter.from_config(llm_cfg)
    router2.retry_sleep_scale = 0.0
    parsed2, res2 = router2.complete_structured("sys", "usr", _PingSchema)
    assert parsed2.source == "mistral_ok"
    assert res2.model == "mistral-medium-latest"
    assert call_log == ["gemini:gem_k1", "gemini:gem_k2", "mistral:mistral-medium-latest"]


def test_router_from_config_skips_disabled_and_empty_key_and_fails_over_to_cloned_backup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "key_primary")
    monkeypatch.setenv("GEMINI_API_KEY_2", "key_clone")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "key_or_disabled")

    created_calls: list[tuple[str, str, str, str]] = []

    def _fake_create_provider(cfg: LLMProviderConfig) -> BaseLLMProvider | None:
        api_key = cfg.resolve_api_key()
        created_calls.append((cfg.entry_id, cfg.provider_name or cfg.provider, cfg.model, api_key))
        if cfg.entry_id == "primary":
            return _MockProvider(
                [
                    RuntimeError("503 UNAVAILABLE: high demand"),
                    RuntimeError("503 UNAVAILABLE: high demand"),
                ],
                provider_name="gemini",
                model=cfg.model,
                entry_id="primary",
                max_retries=3,
            )
        if cfg.entry_id == "primary_sibling":
            return _MockProvider(
                [RuntimeError("503 UNAVAILABLE: sibling also busy")],
                provider_name="gemini",
                model=cfg.model,
                entry_id="primary_sibling",
                max_retries=1,
            )
        if cfg.entry_id == "backup_clone":
            return _MockProvider(
                [json.dumps({"ok": True, "source": f"cloned:{api_key}"})],
                provider_name="gemini",
                model=cfg.model,
                entry_id="backup_clone",
                max_retries=2,
            )
        return _MockProvider(
            [json.dumps({"ok": True, "source": cfg.entry_id})],
            provider_name=cfg.provider_name or cfg.provider,
            model=cfg.model,
            entry_id=cfg.entry_id,
            max_retries=1,
        )

    monkeypatch.setattr("job_radar.llm.router.create_provider", _fake_create_provider)

    llm_cfg = LLMConfig(
        providers=[
            LLMProviderEntry(
                id="primary",
                provider="gemini",
                model="gemini-3.5-flash-lite",
                api_key_env="GEMINI_API_KEY",
                enabled=True,
            ),
            # Отключённый провайдер должен быть пропущен
            LLMProviderEntry(
                id="backup_disabled",
                provider="openrouter",
                model="google/gemini-2.5-flash",
                api_key_env="OPENROUTER_API_KEY",
                enabled=False,
            ),
            # Groq с пустым ключом должен быть пропущен
            LLMProviderEntry(
                id="backup_empty_groq",
                provider="groq",
                model="llama-3.1-8b-instant",
                api_key_env="GROQ_API_KEY",
                enabled=True,
            ),
            # Клонированная карточка Gemini со вторым ключом — должна сработать при 503 на primary
            LLMProviderEntry(
                id="backup_clone",
                provider="gemini",
                model="gemini-3.5-flash-lite",
                api_key_env="GEMINI_API_KEY_2",
                enabled=True,
            ),
            # Локальный Ollama без ключа — НЕ должен пропускаться
            LLMProviderEntry(
                id="backup_ollama",
                provider="ollama",
                model="qwen2.5:7b",
                api_key_env="OLLAMA_API_KEY",
                base_url="http://localhost:11434/v1",
                enabled=True,
            ),
        ]
    )

    router = LLMRouter.from_config(llm_cfg)
    router.retry_sleep_scale = 0.0

    # В цепочку попали только primary, backup_clone и backup_ollama (disabled и пустой groq пропущены)
    assert [c[0] for c in created_calls] == ["primary", "backup_clone", "backup_ollama"]
    assert created_calls[0][3] == "key_primary"
    assert created_calls[1][3] == "key_clone"

    parsed, res = router.complete_structured("sys", "usr", _PingSchema)
    assert parsed.ok is True
    assert parsed.source == "cloned:key_clone"
    assert res.provider == "gemini"
    assert res.model == "gemini-3.5-flash-lite"


def test_gui_multi_llm_save_test_endpoint_links_and_js_syntax(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    # 1. Проверяем динамические ссылки в HTML/JS и каталоге для всех провайдеров
    expected_links = {
        "gemini": ("https://aistudio.google.com/apikey", "получить бесплатный ключ Google AI Studio ↗"),
        "groq": ("https://console.groq.com/keys", "получить бесплатный ключ Groq Console ↗"),
        "openrouter": ("https://openrouter.ai/keys", "получить ключ OpenRouter ↗"),
        "openai": ("https://platform.openai.com/api-keys", "получить ключ OpenAI Platform ↗"),
        "deepseek": ("https://platform.deepseek.com/api_keys", "получить ключ DeepSeek Platform ↗"),
    }
    for prov_key, (url, text) in expected_links.items():
        assert LLM_PROVIDER_CATALOG[prov_key]["key_url"] == url
        assert LLM_PROVIDER_CATALOG[prov_key]["key_link_text"] == text

    for local_key in ("ollama", "custom"):
        assert LLM_PROVIDER_CATALOG[local_key]["key_url"] == ""
        assert "Google AI Studio" not in LLM_PROVIDER_CATALOG[local_key]["key_link_text"]
        assert "локальный или кастомный endpoint" in LLM_PROVIDER_CATALOG[local_key]["key_link_text"]

    # Проверяем собранный бандл v3.0: управление провайдерами LLM и проверка соединения без эмодзи
    web_dist = Path(__file__).resolve().parent.parent / "job_radar" / "web_dist"
    js_assets = list((web_dist / "assets").glob("*.js"))
    assert js_assets
    bundle_js = "\n".join(p.read_text(encoding="utf-8") for p in js_assets)
    for marker in (
        "Ключи и Telegram",
        "Проверить ключи",
        "Добавить резерв",
        "auto_switched_model",
        "/api/test-llm",
        "/api/llm-models",
    ):
        assert marker in bundle_js, f"Не найден элемент LLM UI v3.0: {marker}"

    node_bin = shutil.which("node")
    if node_bin:
        for asset in js_assets:
            proc = subprocess.run([node_bin, "--check", str(asset)], capture_output=True, text=True, check=False)
            assert proc.returncode == 0, f"SyntaxError в клиентском JS ({asset.name}):\n{proc.stderr}"

    # 2. HTTP-тест сохранения нескольких карточек (/api/save) и проверки подключения (/api/test-llm)
    test_calls: list[dict[str, Any]] = []

    def _fake_test_llm_connection(
        *,
        provider: str,
        model: str,
        api_key: str = "",
        base_url: str = "",
        timeout_sec: float = 12.0,
    ) -> dict[str, Any]:
        test_calls.append(
            {
                "provider": provider,
                "model": model,
                "api_key": api_key,
                "base_url": base_url,
                "timeout_sec": timeout_sec,
            }
        )
        if api_key == "bad_key":
            return {"ok": False, "latency_ms": 120, "error": "Неверный API-ключ (401)."}
        if model == "dead-groq-model":
            return {"ok": False, "latency_ms": 95, "error": "groq (dead-groq-model) — модель недоступна (404)"}
        return {"ok": True, "latency_ms": 215, "reply": "OK", "provider": provider, "model": model}

    monkeypatch.setattr("job_radar.gui_setup.test_llm_connection", _fake_test_llm_connection)
    monkeypatch.setattr(
        "job_radar.gui_setup.fetch_live_models",
        lambda prov, key, base_url="", timeout=8.0: (
            ["qwen/qwen3-32b", "llama-3.1-8b-instant"]
            if prov == "groq" and key == "groq_secret_1"
            else (["gemini-3.5-flash-lite"] if prov == "gemini" and key else [])
        ),
    )

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        st_resp = requests.get(base + "/api/state", timeout=5)
        assert st_resp.status_code == 200
        st_payload = st_resp.json()
        assert "llm_catalog" in st_payload
        assert st_payload["llm_catalog"]["groq"]["key_url"] == "https://console.groq.com/keys"

        form_state = st_payload["state"]
        form_state["profile_id"] = "multi_llm_prof"
        form_state["llm_providers"] = [
            {
                "id": "primary",
                "provider": "gemini",
                "model": "gemini-3.5-flash-lite",
                "api_key_env": "GEMINI_API_KEY",
                "api_key": "gem_secret_1",
                "base_url": "",
                "enabled": True,
            },
            {
                "id": "backup_1",
                "provider": "gemini",
                "model": "gemini-3.5-flash",
                "api_key_env": "",
                "api_key": "gem_secret_2",
                "base_url": "",
                "enabled": True,
            },
            {
                "id": "backup_2",
                "provider": "groq",
                "model": "llama-3.1-8b-instant",
                "api_key_env": "GROQ_API_KEY",
                "api_key": "groq_secret_1",
                "base_url": "https://api.groq.com/openai/v1",
                "enabled": True,
            },
        ]

        r_save = requests.post(base + "/api/save", json=form_state, timeout=5)
        assert r_save.status_code == 200
        d_save = r_save.json()
        assert d_save["ok"] is True
        assert [p["api_key_env"] for p in d_save["llm_providers"]] == [
            "GEMINI_API_KEY",
            "GEMINI_API_KEY_2",
            "GROQ_API_KEY",
        ]

        # Проверяем сохранённые .env и config.yaml + reload
        env_text = (tmp_path / ".env").read_text(encoding="utf-8")
        assert "GEMINI_API_KEY=gem_secret_1" in env_text
        assert "GEMINI_API_KEY_2=gem_secret_2" in env_text
        assert "GROQ_API_KEY=groq_secret_1" in env_text

        reloaded = load_gui_state(tmp_path)
        assert len(reloaded.llm_providers) == 3
        assert reloaded.llm_providers[1]["api_key_env"] == "GEMINI_API_KEY_2"
        assert reloaded.llm_providers[1]["api_key"] == "gem_secret_2"
        assert reloaded.llm_providers[2]["provider"] == "groq"
        assert reloaded.llm_providers[2]["api_key"] == "groq_secret_1"

        # Проверяем POST /api/test-llm с явным ключом
        r_t1 = requests.post(
            base + "/api/test-llm",
            json={
                "provider": "groq",
                "model": "llama-3.1-8b-instant",
                "api_key": "groq_secret_1",
                "base_url": "https://api.groq.com/openai/v1",
            },
            timeout=5,
        )
        assert r_t1.status_code == 200
        assert r_t1.json()["ok"] is True
        assert r_t1.json()["latency_ms"] == 215
        assert test_calls[-1]["timeout_sec"] == 12.0

        # Проверяем POST /api/test-llm с пустым/маскированным полем и подстановкой ключа по api_key_env из .env
        r_t2 = requests.post(
            base + "/api/test-llm",
            json={
                "provider": "gemini",
                "model": "gemini-3.5-flash",
                "api_key": "••••••",
                "api_key_env": "GEMINI_API_KEY_2",
                "base_url": "",
            },
            timeout=5,
        )
        assert r_t2.status_code == 200
        assert r_t2.json()["ok"] is True
        assert test_calls[-1]["api_key"] == "gem_secret_2"

        # Проверяем ошибку подключения
        r_t3 = requests.post(
            base + "/api/test-llm",
            json={
                "provider": "openai",
                "model": "gpt-4o-mini",
                "api_key": "bad_key",
                "base_url": "https://api.openai.com/v1",
            },
            timeout=5,
        )
        assert r_t3.status_code == 200
        assert r_t3.json()["ok"] is False
        assert "401" in r_t3.json()["error"]

        # Проверяем POST /api/llm-models (с подстановкой сохранённого ключа из .env по api_key_env)
        r_mods = requests.post(
            base + "/api/llm-models",
            json={
                "provider": "groq",
                "api_key": "",
                "api_key_env": "GROQ_API_KEY",
                "base_url": "https://api.groq.com/openai/v1",
            },
            timeout=5,
        )
        assert r_mods.status_code == 200
        d_mods = r_mods.json()
        assert d_mods["ok"] is True
        assert d_mods["models"] == ["qwen/qwen3-32b", "llama-3.1-8b-instant"]

        # Проверяем автоподмену модели в POST /api/test-llm, когда выбранная модель дала 404
        r_auto = requests.post(
            base + "/api/test-llm",
            json={
                "provider": "groq",
                "model": "dead-groq-model",
                "api_key": "groq_secret_1",
                "base_url": "https://api.groq.com/openai/v1",
            },
            timeout=5,
        )
        assert r_auto.status_code == 200
        d_auto = r_auto.json()
        assert d_auto["ok"] is True
        assert d_auto["auto_switched_model"] == "qwen/qwen3-32b"
        assert d_auto["latency_ms"] == 215
        assert d_auto["reply"] == "OK"
    finally:
        srv.shutdown()
        srv.server_close()


def test_router_strict_gemini_flash_lite_mistral_402_provider_kill_and_groq_413_zero_sleep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from job_radar.llm.router import reset_session_dead_keys

    reset_session_dead_keys()

    # 1. Строго gemini-3.5-flash-lite: любая другая модель Gemini нормализуется в gemini-3.5-flash-lite
    entry = LLMProviderEntry(id="primary", provider="gemini", model="gemini-3.5-flash", api_key_env="GEMINI_API_KEY")
    assert entry.model == "gemini-3.5-flash-lite"
    assert entry.to_provider_config().model == "gemini-3.5-flash-lite"

    # 2. Mistral 401/402 отключает ВЕСЬ провайдер с первой же модели (вторая модель Mistral не вызывается!),
    #    а Groq при 413 НЕ спит (0 вызовов time.sleep) и мгновенно переключается на модель с большим контекстом
    #    со сжатым системным и пользовательским промптом!
    sleep_calls: list[float] = []
    monkeypatch.setattr("job_radar.llm.router.time.sleep", lambda s: sleep_calls.append(float(s)))
    monkeypatch.setattr(
        "job_radar.llm.router.fetch_live_models",
        lambda prov, key, base_url="", timeout=8.0: (
            ["llama-3.3-70b-versatile", "allam-2-7b"] if prov == "groq" else []
        ),
    )

    call_trace: list[tuple[str, int, int]] = []

    class _TrackedOAIProvider(BaseLLMProvider):
        def __init__(self, prov_name: str, model: str, api_key: str, base_url: str) -> None:
            cfg = LLMProviderConfig(
                provider="openai_compatible",
                provider_name=prov_name,
                model=model,
                base_url=base_url,
                rpm_limit=0,
                max_retries=3,
            )
            super().__init__(cfg, api_key=api_key)

        def clone_for_model(
            self, model: str, *, temperature: float | None = None, max_retries: int = 1
        ) -> BaseLLMProvider | None:
            return _TrackedOAIProvider(self.config.provider_name, model, self.api_key, self.config.base_url)

        def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
            tag = f"{self.config.provider_name}:{self.config.model}"
            call_trace.append((tag, len(system_prompt), len(user_prompt)))
            if self.config.provider_name == "mistral":
                if self.config.model == "mistral-large-latest":
                    raise RuntimeError("Error code: 402 - You need a subscription to access this API.")
                raise AssertionError("Вторая модель Mistral НЕ должна вызываться после 401/402 первой модели!")
            if self.config.provider_name == "groq":
                if self.config.model == "openai/gpt-oss-120b":
                    raise RuntimeError("Error code: 413 - Request Entity Too Large (TPM limit exceeded)")
                assert len(system_prompt) <= 2300, "Системный промпт должен быть сжат при 413"
                assert len(user_prompt) <= 3600, "Пользовательский промпт должен быть сжат при 413"
                assert "ЭТАЛОННЫЕ ПРИМЕРЫ" not in system_prompt
                assert "КОД_ПРОВЕРКИ_ХВОСТ" in user_prompt
                return LLMCallResult(
                    raw_text=json.dumps({"ok": True, "source": f"{tag}:compacted"}),
                    model=self.config.model,
                    provider=self.config.provider_name,
                )
            raise AssertionError(f"Unexpected provider {tag}")

    p_mis_large = _TrackedOAIProvider("mistral", "mistral-large-latest", "mis_k1", "https://api.mistral.ai/v1")
    p_mis_med = _TrackedOAIProvider("mistral", "mistral-medium-latest", "mis_k2", "https://api.mistral.ai/v1")
    p_groq_120 = _TrackedOAIProvider("groq", "openai/gpt-oss-120b", "groq_k1", "https://api.groq.com/openai/v1")

    router = LLMRouter(
        providers=[p_mis_large, p_mis_med, p_groq_120],
        retry_sleep_scale=1.0,
        allow_create_sibling=True,
    )

    long_sys = (
        "Ты строгий ассистент оценки вакансий.\n" + ("Правило качества оценки. " * 120)
        + "\nЭТАЛОННЫЕ ПРИМЕРЫ:\n" + ("Длинный пример отклика. " * 250)
        + "\nФОРМАТ ОТВЕТА: строго JSON {\"ok\": true, \"source\": \"...\"}."
    )
    long_usr = (
        "ПРОФИЛЬ КАНДИДАТА:\nPython, SQL, автоматизация.\n"
        + "\nКАЛИБРОВКА ПО ПРОШЛЫМ РЕШЕНИЯМ:\n" + ("Старая вакансия и длинный разбор. " * 220)
        + "\nПОЛНОЕ ОПИСАНИЕ ВАКАНСИИ:\nИщем специалиста по данным.\n"
        + ("Подробности задач и условий работы в компании. " * 180)
        + "\nВ конце отклика напишите КОД_ПРОВЕРКИ_ХВОСТ."
    )

    parsed, res = router.complete_structured(long_sys, long_usr, _PingSchema)
    assert parsed.ok is True
    assert parsed.source == "groq:llama-3.3-70b-versatile:compacted"
    assert res.model == "llama-3.3-70b-versatile"
    assert sleep_calls == [], f"При 402 и 413 не должно быть ни одного sleep! Было: {sleep_calls}"
    assert [c[0] for c in call_trace] == [
        "mistral:mistral-large-latest",
        "groq:openai/gpt-oss-120b",
        "groq:llama-3.3-70b-versatile",
    ]

    # Повторный запрос в той же сессии: ОБЕ модели Mistral мгновенно пропускаются без сетевых вызовов!
    call_trace.clear()
    parsed2, _ = router.complete_structured(long_sys, long_usr, _PingSchema)
    assert parsed2.ok is True
    assert [c[0] for c in call_trace] == [
        "groq:openai/gpt-oss-120b",
        "groq:llama-3.3-70b-versatile",
    ]
    assert sleep_calls == []
    reset_session_dead_keys()
