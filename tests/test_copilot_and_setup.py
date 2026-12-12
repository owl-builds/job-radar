"""Тесты AI Copilot (импорт резюме) и интерактивного мастера подключения --setup."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from job_radar.config_schema import LLMProviderConfig, load_runtime_settings
from job_radar.llm.copilot import extract_resume_bytes, generate_profile_from_resume
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.setup_wizard import DEFAULT_GEMINI_MODEL, run_setup_wizard


class _StubProvider(BaseLLMProvider):
    def __init__(self, responses: list[str]) -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model="stub", rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test")
        self._responses = list(responses)

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        return LLMCallResult(raw_text=self._responses.pop(0), model="stub", provider="openai_compatible")


def test_resume_import_generates_valid_profile() -> None:
    router = LLMRouter(
        providers=[
            _StubProvider(
                [
                    json.dumps(
                        {
                            "id": "backend_python",
                            "name": "Backend Python",
                            "language": "ru",
                            "bio": "Опыт 4 года в Python и автоматизации",
                            "must_have": ["Python", "FastAPI"],
                            "nice_to_have": ["Docker"],
                            "deal_breakers": ["Java"],
                            "queries": ["Python разработчик"],
                            "tg_keywords": ["python", "fastapi"],
                            "stop_words_title": ["java"],
                            "min_salary": 180000,
                            "salary_currency": "RUB",
                            "remote_only": True,
                        }
                    )
                ]
            )
        ],
        retry_sleep_scale=0.0,
    )

    resume_txt = extract_resume_bytes(
        "cv.md",
        "Иван Иванов. Python разработчик, опыт 4 года, FastAPI, PostgreSQL, Docker, AI боты.".encode(),
    )
    prof, yaml_out = generate_profile_from_resume(router, resume_txt)
    assert prof.id == "backend_python"
    assert prof.search.min_salary == 180000
    assert "backend_python" in yaml_out


def test_setup_wizard_auto_detects_model_chat_id_and_tz(tmp_path: Path, monkeypatch: Any) -> None:
    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    # Мокаем Telegram API: getMe + getUpdates автоматически отдают chat_id = 777888
    def _fake_tg_get(token: str, method: str, timeout: int = 10) -> dict[str, Any]:
        if method == "getMe":
            return {"ok": True, "result": {"username": "my_radar_bot"}}
        return {
            "ok": True,
            "result": [
                {"update_id": 1, "message": {"chat": {"id": 777888, "username": "alice"}, "text": "/start"}}
            ],
        }

    sent_welcome = {"called": False}

    def _fake_post(url: str, json: dict[str, Any], timeout: int = 10) -> Any:
        sent_welcome["called"] = True
        return type("Resp", (), {"ok": True})()

    monkeypatch.setattr("job_radar.setup_wizard._tg_get", _fake_tg_get)
    monkeypatch.setattr("job_radar.setup_wizard.requests.post", _fake_post)

    answers = iter(
        [
            "1",                              # Gemini (модель НЕ спрашивается — ставится сама!)
            "AIza_fake_key_12345",            # GEMINI_API_KEY
            "123:fake_bot_token",             # TELEGRAM_BOT_TOKEN (Chat ID и TZ определяются сами!)
            "",                               # без файла резюме (вручную)
            "AI / Python Developer",          # роль
            "Python, боты и AI-пайплайны",    # bio
            "Python разработчик, AI инженер", # queries
            "Cursor, Claude",                 # fulltext
            "n",                              # не только удалёнка
            "Алматы, Астана",                 # allowed_office_cities
            "120000",                         # min_salary
        ]
    )

    rc = run_setup_wizard(tmp_path, input_fn=lambda _prompt: next(answers))
    assert rc == 0
    assert sent_welcome["called"] is True

    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert f"GEMINI_MODEL={DEFAULT_GEMINI_MODEL}" in env_text
    assert "TELEGRAM_CHAT_ID=777888" in env_text

    settings = load_runtime_settings(config_path=tmp_path / "config.yaml", base_dir=tmp_path)
    prof = settings.config.profiles[0]
    assert prof.name == "AI / Python Developer"
    assert prof.search.fulltext_queries == ["Cursor", "Claude"]
    assert prof.search.allowed_office_cities == ["Алматы", "Астана"]
    assert prof.search.min_salary == 120000
