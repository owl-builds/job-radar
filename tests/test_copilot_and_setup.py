"""Тесты AI Copilot (импорт резюме) и интерактивного мастера подключения --setup."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import requests

from job_radar.config_schema import LLMProviderConfig, load_runtime_settings
from job_radar.gui_setup import GuiFormState, create_setup_server, load_gui_state, save_gui_state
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
            "3",                              # режим 3: заполнить вручную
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


def test_gui_state_save_and_reload_roundtrip(tmp_path: Path) -> None:
    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    st = GuiFormState(
        provider_label="Google Gemini (бесплатно)",
        api_key="AQ_test_key_999",
        model=DEFAULT_GEMINI_MODEL,
        telegram_bot_token="111:bot_tok",
        telegram_chat_id="555444",
        tz_offset_hours=5,
        profile_id="artem_track",
        profile_name="IT / AI Automation",
        bio="Системный администратор и AI-автоматизатор.",
        queries=["Python разработчик", "Системный администратор"],
        fulltext_queries=["Cursor", "n8n"],
        stop_words_title=["1с", "java "],
        remote_only=False,
        allowed_office_cities=["Усть-Каменогорск", "Алматы"],
        min_salary=100000,
        min_score=62,
    )

    env_p, cfg_p, prof_p = save_gui_state(tmp_path, st)
    assert env_p.exists() and cfg_p.exists() and prof_p.exists()

    reloaded = load_gui_state(tmp_path)
    assert reloaded.api_key == "AQ_test_key_999"
    assert reloaded.model == DEFAULT_GEMINI_MODEL
    assert reloaded.telegram_chat_id == "555444"
    assert reloaded.profile_id == "artem_track"
    assert reloaded.allowed_office_cities == ["Усть-Каменогорск", "Алматы"]
    assert reloaded.min_salary == 100000
    assert reloaded.min_score == 62


def test_gui_http_server_get_and_save(tmp_path: Path) -> None:
    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        r_html = requests.get(base + "/", timeout=5)
        assert r_html.status_code == 200
        assert "Universal AI Job Radar" in r_html.text

        r_state = requests.get(base + "/api/state", timeout=5)
        assert r_state.status_code == 200
        st = r_state.json()["state"]
        st["api_key"] = "AQ_http_test"
        st["profile_id"] = "gui_test"
        st["queries"] = "Python разработчик, n8n"

        r_save = requests.post(base + "/api/save", json=st, timeout=5)
        assert r_save.status_code == 200 and r_save.json()["ok"] is True
        assert (tmp_path / ".env").exists()
        assert (tmp_path / "profiles" / "gui_test.local.yaml").exists()
    finally:
        srv.shutdown()
        srv.server_close()
