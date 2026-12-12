"""Тесты интерактивного Telegram-бота, Self-Learning промптов и AI Career Copilot."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from job_radar.bot import InteractiveTelegramBot
from job_radar.config_schema import (
    AppConfig,
    LLMProviderConfig,
    ProfileConfig,
    RuntimeSettings,
)
from job_radar.db import VacancyDB
from job_radar.llm.copilot import (
    extract_resume_bytes,
    generate_interview_prep,
    generate_profile_from_resume,
    rewrite_cover_letter,
)
from job_radar.llm.prompts import PromptBuilder
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter


class _StubProvider(BaseLLMProvider):
    def __init__(self, responses: list[str]) -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model="stub", rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test")
        self._responses = list(responses)

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        return LLMCallResult(raw_text=self._responses.pop(0), model="stub", provider="openai_compatible")


def _make_settings(tmp_path: Path) -> RuntimeSettings:
    prof = ProfileConfig(id="default", name="Python AI", bio="Python developer, LLM pipelines")
    cfg = AppConfig(profiles=[prof])
    return RuntimeSettings(
        config=cfg,
        base_dir=tmp_path,
        config_path=tmp_path / "config.yaml",
        db_path=tmp_path / "vacancies.db",
        output_dir=tmp_path / "output",
        logs_dir=tmp_path / "logs",
        telegram_bot_token="fake-token",
        telegram_chat_id="100500",
    )


def test_self_learning_feedback_injected_into_prompt() -> None:
    prof = ProfileConfig(id="p1", name="Test", bio="Python dev")
    fb = {
        "liked": [{"title": "AI Bot Engineer", "company": "GoodCo", "salary": "200k", "summary": "Telegram bots"}],
        "disliked": [{"title": "SAP Consultant", "company": "OldCorp", "user_notes": "не мой стек", "summary": "ERP"}],
    }
    pb = PromptBuilder(prof, feedback_examples=fb)
    block = pb._format_profile_block()
    assert "AI Bot Engineer" in block
    assert "SAP Consultant" in block
    assert "не мой стек" in block


def test_copilot_rewrite_prep_and_resume_import() -> None:
    prof = ProfileConfig(id="p1", name="Python AI", bio="Python developer")
    vac = {"title": "LLM Engineer", "company": "Acme", "salary": "250k", "pros": "Python", "cons": "K8s", "description": "FastAPI + LLM"}

    router = LLMRouter(
        providers=[
            _StubProvider(
                [
                    json.dumps({"cover_letter": "Короткий новый черновик!"}),
                    json.dumps(
                        {
                            "technical_questions": ["Как устроен RAG?"],
                            "talking_points": ["Опыт с FastAPI"],
                            "questions_to_employer": ["Какой размер команды?"],
                            "risk_mitigation": "Компенсирую Docker Compose и быстрым погружением.",
                        }
                    ),
                    json.dumps(
                        {
                            "id": "backend_python",
                            "name": "Backend Python",
                            "language": "ru",
                            "bio": "Опыт 4 года в Python",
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
                    ),
                ]
            )
        ],
        retry_sleep_scale=0.0,
    )

    assert rewrite_cover_letter(router, prof, vac) == "Короткий новый черновик!"
    prep = generate_interview_prep(router, prof, vac)
    assert "Как устроен RAG?" in prep
    assert "Опыт с FastAPI" in prep

    resume_txt = extract_resume_bytes(
        "cv.md",
        "Иван Иванов. Python разработчик, опыт 4 года, FastAPI, PostgreSQL, Docker, AI боты.".encode(),
    )
    new_prof, yaml_out = generate_profile_from_resume(router, resume_txt)
    assert new_prof.id == "backend_python"
    assert new_prof.search.min_salary == 180000
    assert "python_ai" not in yaml_out and "backend_python" in yaml_out


def test_bot_handles_commands_callbacks_and_blocks_unauthorized(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    db = VacancyDB(settings.db_path)
    vid = db.upsert_vacancy(
        {
            "profile_id": "default",
            "source": "hh",
            "external_id": "777",
            "title": "AI Automation Dev",
            "company": "ООО ТестЛаб",
            "url": "https://hh.ru/vacancy/777",
            "status": "scored",
            "score": 88,
            "summary": "Python + AI",
            "cover_letter": "Старое письмо",
        }
    )

    router = LLMRouter(
        providers=[_StubProvider([json.dumps({"cover_letter": "Новое крутое письмо!"})])],
        retry_sleep_scale=0.0,
    )
    bot = InteractiveTelegramBot(settings, db=db, router=router)

    sent_messages: list[tuple[str, dict[str, Any]]] = []

    def _fake_api(method: str, payload: dict[str, Any], timeout: int = 20) -> dict[str, Any]:
        sent_messages.append((method, payload))
        return {"ok": True}

    bot._api = _fake_api  # type: ignore[method-assign]

    # 1. Неавторизованный пользователь игнорируется
    bot.handle_update({"message": {"chat": {"id": 999999}, "text": "/stats"}})
    assert sent_messages == []

    # 2. Команда /pause и /stats от владельца
    bot.handle_update({"message": {"chat": {"id": 100500}, "text": "/pause"}})
    assert db.get_bot_state("paused") == "1"
    bot.handle_update({"message": {"chat": {"id": 100500}, "text": "/stats"}})
    assert any("Статистика AI Job Radar" in m[1].get("text", "") for m in sent_messages)

    # 3. Кнопка "Сохранить" обновляет этап и фидбек +1
    bot.handle_update(
        {
            "callback_query": {
                "id": "cb1",
                "data": f"stage:saved:{vid}",
                "message": {"chat": {"id": 100500}, "message_id": 10},
            }
        }
    )
    row = db.get_vacancy_by_id(vid)
    assert row is not None and row["user_stage"] == "saved" and row["user_feedback"] == 1

    # 4. Кнопка "Переписать письмо" вызывает LLM и сохраняет в БД
    bot.handle_update(
        {
            "callback_query": {
                "id": "cb2",
                "data": f"rewrite:{vid}",
                "message": {"chat": {"id": 100500}, "message_id": 10},
            }
        }
    )
    row = db.get_vacancy_by_id(vid)
    assert row is not None and row["cover_letter"] == "Новое крутое письмо!"

    # 5. Кнопка "Блок компании" добавляет в blocked_companies и скрывает вакансию
    bot.handle_update(
        {
            "callback_query": {
                "id": "cb3",
                "data": f"ban:{vid}",
                "message": {"chat": {"id": 100500}, "message_id": 10},
            }
        }
    )
    blocked = db.get_blocked_companies("default")
    assert len(blocked) == 1 and blocked[0]["company_norm"] == "тестлаб"
    row = db.get_vacancy_by_id(vid)
    assert row is not None and row["user_stage"] == "hidden"
