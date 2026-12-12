"""Интеграционные тесты Web Dashboard API (FastAPI TestClient)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from job_radar.config_schema import AppConfig, LLMProviderConfig, ProfileConfig, RuntimeSettings
from job_radar.db import VacancyDB
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.web.app import create_app


class _WebStubProvider(BaseLLMProvider):
    def __init__(self, responses: list[str]) -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model="web-stub", rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test")
        self._responses = list(responses)

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        return LLMCallResult(raw_text=self._responses.pop(0), model="web-stub", provider="openai_compatible")


def _build_test_client(tmp_path: Path, llm_responses: list[str] | None = None) -> tuple[TestClient, VacancyDB, int]:
    prof = ProfileConfig(id="default", name="Python AI", bio="Python developer")
    settings = RuntimeSettings(
        config=AppConfig(profiles=[prof]),
        base_dir=tmp_path,
        config_path=tmp_path / "config.yaml",
        db_path=tmp_path / "web.db",
        output_dir=tmp_path / "output",
        logs_dir=tmp_path / "logs",
    )
    db = VacancyDB(settings.db_path)
    vid = db.upsert_vacancy(
        {
            "profile_id": "default",
            "source": "hh",
            "external_id": "101",
            "title": "Python AI Engineer",
            "company": "ООО Инновации",
            "salary": "от 200 000 RUB",
            "salary_min_norm": 200000,
            "salary_max_norm": 260000,
            "url": "https://hh.ru/vacancy/101",
            "status": "scored",
            "score": 89,
            "summary": "AI пайплайны",
            "pros": "Python, LLM",
            "cons": "Нужен Kubernetes и Kafka",
            "ats_gaps": "Добавить Kubernetes, Docker",
            "cover_letter": "Привет!",
        }
    )
    router = LLMRouter(providers=[_WebStubProvider(llm_responses or [])], retry_sleep_scale=0.0) if llm_responses else LLMRouter(providers=[])
    app = create_app(settings, db=db, router=router)
    return TestClient(app), db, vid


def test_web_dashboard_feed_crm_analytics_and_blacklist(tmp_path: Path) -> None:
    client, db, vid = _build_test_client(tmp_path)

    # HTML главная страница отдаётся
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "Universal AI Job Radar" in r_home.text

    # Мета и список вакансий
    meta = client.get("/api/meta").json()
    assert meta["profiles"][0]["id"] == "default"

    lst = client.get("/api/vacancies?min_score=80").json()
    assert lst["count"] == 1
    assert lst["items"][0]["id"] == vid

    # Обновление CRM-этапа, заметки и даты follow-up
    patched = client.patch(
        f"/api/vacancies/{vid}",
        json={"user_stage": "interview", "user_notes": "Созвон с CTO в пятницу", "follow_up_at": "2026-05-22"},
    )
    assert patched.status_code == 200
    assert patched.json()["user_stage"] == "interview"
    assert patched.json()["user_feedback"] == 1

    # Аналитика видит этап, зарплату и skill-gap
    analytics = client.get("/api/analytics").json()
    assert analytics["stages"]["interview"] == 1
    assert analytics["median_salary_rub"] == 260000
    gap_skills = [g["skill"] for g in analytics["top_skill_gaps"]]
    assert "kubernetes" in gap_skills

    # Блокировка и разблокировка компании
    blk = client.post(f"/api/vacancies/{vid}/block-company")
    assert blk.status_code == 200
    bl_list = client.get("/api/blacklist").json()["items"]
    assert len(bl_list) == 1 and bl_list[0]["company_norm"] == "инновации"

    unblk = client.delete("/api/blacklist/default/инновации")
    assert unblk.status_code == 200 and unblk.json()["removed"] is True


def test_web_ai_copilot_endpoints_and_resume_import(tmp_path: Path) -> None:
    responses = [
        json.dumps({"cover_letter": "Обновлённое письмо из Web UI"}),
        json.dumps(
            {
                "technical_questions": ["Объясните asyncio event loop"],
                "talking_points": ["Опыт построения LLM-роутера"],
                "questions_to_employer": ["Какие метрики качества AI?"],
                "risk_mitigation": "Закрываю практикой.",
            }
        ),
        json.dumps(
            {
                "id": "ml_track",
                "name": "ML / AI Track",
                "language": "ru",
                "bio": "ML инженер",
                "must_have": ["Python", "PyTorch"],
                "nice_to_have": ["FastAPI"],
                "deal_breakers": ["PHP"],
                "queries": ["ML инженер"],
                "tg_keywords": ["ml", "python"],
                "stop_words_title": ["php"],
                "min_salary": 220000,
                "salary_currency": "RUB",
                "remote_only": True,
            }
        ),
    ]
    client, _, vid = _build_test_client(tmp_path, llm_responses=responses)

    rw = client.post(f"/api/vacancies/{vid}/rewrite", json={"style_hint": "короче"})
    assert rw.status_code == 200
    assert rw.json()["cover_letter"] == "Обновлённое письмо из Web UI"

    pr = client.post(f"/api/vacancies/{vid}/prep")
    assert pr.status_code == 200
    assert "asyncio event loop" in pr.json()["interview_prep"]
    assert pr.json()["cached"] is False

    # Повторный вызов возвращает кэш из БД без нового LLM-запроса
    pr_cached = client.post(f"/api/vacancies/{vid}/prep")
    assert pr_cached.status_code == 200 and pr_cached.json()["cached"] is True

    # Импорт резюме с сохранением в profiles/*.local.yaml
    imp = client.post(
        "/api/profiles/import-resume",
        data={
            "raw_text": "Резюме ML инженера: Python, PyTorch, NLP, LLM, 5 лет опыта, удалёнка, от 220 000 руб.",
            "language": "ru",
            "save_local": "true",
        },
    )
    assert imp.status_code == 200
    body = imp.json()
    assert body["profile_id"] == "ml_track"
    assert (tmp_path / "profiles" / "ml_track.local.yaml").exists()
