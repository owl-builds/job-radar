"""Автотесты слоя фактического заземления (Candidate Fact-Sheet Grounding)."""

from __future__ import annotations

import base64
import json
import threading
import time
from pathlib import Path
from typing import Any

import requests
import yaml

from job_radar.config_schema import CandidateFactSheet, LLMProviderConfig, ProfileConfig, ScoringConfig
from job_radar.gui_setup import _HTML_PAGE, create_setup_server, load_gui_state
from job_radar.llm.auditor import DeepAuditResponse, audit_vacancy
from job_radar.llm.copilot import _ground_candidate_facts, analyze_resume_with_advice
from job_radar.llm.prompts import PromptBuilder
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.llm.scorer import EnrichResponse, TwoPhaseScorer, clean_ats_gaps
from job_radar.sources.base import Vacancy


class _CaptureStubProvider(BaseLLMProvider):
    def __init__(self, responses: list[str]) -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model="stub-grounding", rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test")
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls.append((system_prompt, user_prompt))
        return LLMCallResult(raw_text=self._responses.pop(0), model="stub-grounding", provider="openai_compatible")


def test_profile_config_legacy_yaml_without_facts_and_roundtrip() -> None:
    legacy_yaml = """
id: legacy_track
name: Legacy Automation
enabled: true
language: ru
bio: "~3 года в ИТ-инфраструктуре и автоматизации отчётности."
search:
  queries:
    - Python автоматизация
"""
    loaded_legacy = ProfileConfig.model_validate(yaml.safe_load(legacy_yaml))
    assert isinstance(loaded_legacy.facts, CandidateFactSheet)
    assert not loaded_legacy.facts.is_populated()
    assert loaded_legacy.facts.confirmed_skills == []

    # Проверка facts: null в YAML
    null_facts_raw = yaml.safe_load(legacy_yaml)
    null_facts_raw["facts"] = None
    loaded_null = ProfileConfig.model_validate(null_facts_raw)
    assert not loaded_null.facts.is_populated()

    # Полный round-trip сериализации и загрузки с CandidateFactSheet
    rich = ProfileConfig(
        id="automation_track",
        name="Python Automation",
        bio="Автоматизация отчётности, парсинг и интеграции LLM.",
        facts=CandidateFactSheet(
            confirmed_skills=["Python", "Selenium", "Git", "Linux", "Pandas", "REST API", "PowerShell"],
            confirmed_domains=["автоматизация отчётности", "веб-парсинг", "ИТ-инфраструктура/Linux"],
            experience_breakdown=[
                "~3 года: ИТ-инфраструктура, поддержка и автоматизация отчётности",
                "проектная практика: Python-скрипты, парсеры, локальные LLM",
            ],
            not_claimed_domains=[
                "коммерческий веб-бэкенд (Django/FastAPI/Flask)",
                "продакшн SQL-БД",
                "DevOps/Kubernetes",
            ],
            projects_brief=[
                "Скрипты автоматизации отчётов на Python и Pandas",
                "Парсеры сайтов на Selenium с экспортом в таблицы",
            ],
        ),
    )
    dumped = yaml.safe_dump(rich.model_dump(mode="json"), allow_unicode=True, sort_keys=False)
    restored = ProfileConfig.model_validate(yaml.safe_load(dumped))
    assert restored.facts.is_populated()
    assert restored.facts.confirmed_skills == rich.facts.confirmed_skills
    assert restored.facts.experience_breakdown == rich.facts.experience_breakdown
    assert restored.facts.not_claimed_domains == rich.facts.not_claimed_domains
    assert restored.facts.projects_brief == rich.facts.projects_brief


def test_ground_candidate_facts_strips_hallucinations_overlaps_and_adds_backend_boundary() -> None:
    resume_text = (
        "Инженер по автоматизации и ИТ-инфраструктуре. Формат работы: удалённо.\n"
        "Стаж: ~3 года в ИТ-инфраструктуре (Linux, PowerShell, администрирование) и автоматизации отчётности.\n"
        "Проектная практика на Python: Selenium, Pandas, OpenPyXL, SQLite, REST API, Git, интеграция локальных LLM."
    )
    raw_facts = CandidateFactSheet(
        confirmed_skills=[
            "Python",
            "Selenium",
            "Git",
            "Linux",
            "Pandas",
            "REST API",
            "PowerShell",
            "SQLite",
            "Django",       # галлюцинация
            "Kubernetes",   # галлюцинация
            "LangChain",    # галлюцинация
        ],
        confirmed_domains=[
            "автоматизация отчётности",
            "веб-парсинг",
            "микросервисы в Kubernetes",  # галлюцинация
        ],
        experience_breakdown=[
            "~3 года: ИТ-инфраструктура и автоматизация отчётности",
            "проектная практика: Python-скрипты, парсеры и локальные LLM",
        ],
        not_claimed_domains=[
            "Selenium",                              # пересечение с confirmed_skills -> удалить
            "Git",                                   # пересечение с confirmed_skills -> удалить
            "веб-парсинг",                           # пересечение с confirmed_domains -> удалить
            "продакшн SQL-БД (PostgreSQL/MySQL/SQLite)",  # SQLite подтверждён -> вырезать из скобок
            "DevOps/Kubernetes",                     # не подтверждён -> сохранить
        ],
        projects_brief=[
            "Автоматизация отчётности на Python и Pandas",
            "Кластер на Kubernetes и FastAPI",      # галлюцинация -> удалить
        ],
    )

    cleaned = _ground_candidate_facts(raw_facts, resume_text)

    # Выдуманные технологии вырезаны, реальные сохранены без потерь
    for expected in ("Python", "Selenium", "Git", "Linux", "Pandas", "REST API", "PowerShell", "SQLite"):
        assert expected in cleaned.confirmed_skills
    for hallucinated in ("Django", "Kubernetes", "LangChain"):
        assert hallucinated not in cleaned.confirmed_skills

    # Выдуманные домены/проекты вырезаны
    assert all("kubernetes" not in d.lower() for d in cleaned.confirmed_domains)
    assert all("kubernetes" not in p.lower() for p in cleaned.projects_brief)

    # Пересечения удалены из not_claimed_domains
    nc_joined = " | ".join(cleaned.not_claimed_domains).lower()
    assert "selenium" not in nc_joined
    assert "git" not in nc_joined
    assert "веб-парсинг" not in nc_joined
    assert "sqlite" not in nc_joined
    assert "postgresql/mysql" in nc_joined
    assert "devops/kubernetes" in nc_joined

    # Автоматически добавлена граница про коммерческий веб-бэкенд на Python-фреймворках
    assert any("django" in item.lower() and "fastapi" in item.lower() for item in cleaned.not_claimed_domains)

    # Если в резюме реально есть FastAPI — граница веб-бэкенда НЕ добавляется и вырезается
    backend_resume = "Python Backend разработчик (3 года): FastAPI, SQLAlchemy, PostgreSQL, Docker, Git."
    backend_facts = _ground_candidate_facts(
        CandidateFactSheet(
            confirmed_skills=["Python", "FastAPI", "SQLAlchemy", "PostgreSQL", "Docker", "Git"],
            not_claimed_domains=["коммерческий веб-бэкенд (Django/FastAPI/Flask)", "iOS разработка"],
        ),
        backend_resume,
    )
    assert not any("бэкенд" in item.lower() for item in backend_facts.not_claimed_domains)
    assert "iOS разработка" in backend_facts.not_claimed_domains


def test_prompts_and_auditor_include_facts_block_and_chain_of_grounding() -> None:
    facts = CandidateFactSheet(
        confirmed_skills=["Python", "Selenium", "Git", "Linux", "Pandas"],
        confirmed_domains=["автоматизация отчётности", "веб-парсинг"],
        experience_breakdown=["~3 года: ИТ-инфраструктура и автоматизация отчётности"],
        not_claimed_domains=["коммерческий веб-бэкенд (Django/FastAPI/Flask)", "продакшн SQL-БД"],
        projects_brief=["Скрипты парсинга данных на Selenium и Pandas"],
    )
    profile = ProfileConfig(
        id="auto_p",
        name="Automation Engineer",
        bio="Инженер автоматизации на Python.",
        facts=facts,
    )
    vac = Vacancy(
        source="hh",
        external_id="101",
        title="Специалист по автоматизации (Python)",
        company="TechCorp",
        url="https://hh.ru/vacancy/101",
        description="Нужен Python, Selenium, asyncio, BeautifulSoup, Git.",
    )

    pb = PromptBuilder(profile)

    # Фаза 1: блок паспорта фактов в user_prompt и правила в system_prompt
    p1_sys = pb.build_batch_scoring_system_prompt()
    p1_usr = pb.build_batch_scoring_user_prompt([("0", vac)])
    assert "not_claimed_domains" in p1_sys
    assert "ПРОВЕРЕННЫЙ ПАСПОРТ ФАКТОВ КАНДИДАТА" in p1_usr
    assert "Selenium" in p1_usr
    assert "коммерческий веб-бэкенд (Django/FastAPI/Flask)" in p1_usr

    # Фаза 2: grounded_facts_used строго перед cover_letter, плюс правила ats_gaps
    p2_sys = pb.build_enrich_system_prompt()
    p2_usr = pb.build_enrich_user_prompt(vac, "Автоматизация", "Python, Selenium", "asyncio")
    assert "ПРОВЕРЕННЫЙ ПАСПОРТ ФАКТОВ КАНДИДАТА" in p2_usr
    assert "not_claimed_domains" in p2_usr
    idx_facts_p2 = p2_sys.index('"grounded_facts_used"')
    idx_letter_p2 = p2_sys.index('"cover_letter"')
    assert idx_facts_p2 < idx_letter_p2
    assert "confirmed_skills" in p2_sys
    assert "В вакансии требуют, но нет в профиле" in p2_sys

    # Порядок полей в Pydantic-моделях
    enrich_fields = list(EnrichResponse.model_fields.keys())
    assert enrich_fields.index("grounded_facts_used") < enrich_fields.index("cover_letter")
    audit_fields = list(DeepAuditResponse.model_fields.keys())
    assert audit_fields.index("grounded_facts_used") < audit_fields.index("honest_cover_letter")

    # Мягкий fallback для старого профиля без facts
    legacy_prof = ProfileConfig(id="old", name="Old", bio="Обычное описание кандидата.")
    legacy_usr = PromptBuilder(legacy_prof).build_enrich_user_prompt(vac, "S", "P", "C")
    assert "Обычное описание кандидата." in legacy_usr
    assert "ПРОВЕРЕННЫЙ ПАСПОРТ ФАКТОВ КАНДИДАТА" not in legacy_usr

    # Auditor: передаёт паспорт фактов в user_prompt и требует grounded_facts_used до honest_cover_letter
    stub_audit = json.dumps(
        {
            "verdict": "clean",
            "verdict_label": "Надёжная",
            "reality_check": "Адекватная роль автоматизации.",
            "red_flags": [],
            "honest_fit": ["Есть Python и Selenium; asyncio потребуется дотянуть."],
            "questions_for_hr": ["Какой объём парсинга в день?"],
            "grounded_facts_used": [
                "~3 года: ИТ-инфраструктура и автоматизация отчётности",
                "Скрипты парсинга данных на Selenium и Pandas",
            ],
            "honest_cover_letter": "Заинтересовали задачи парсинга. Около 3 лет работаю в ИТ, пишу скрипты сбора данных на Python, Selenium и Pandas.",
        },
        ensure_ascii=False,
    )
    prov = _CaptureStubProvider([stub_audit])
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    res = audit_vacancy(
        {
            "title": vac.title,
            "company": vac.company,
            "description": vac.description * 20,
            "source": "hh",
            "url": vac.url,
        },
        profile,
        router,
    )
    assert len(prov.calls) == 1
    audit_sys, audit_usr = prov.calls[0]
    assert audit_sys.index('"grounded_facts_used"') < audit_sys.index('"honest_cover_letter"')
    assert "ПРОВЕРЕННЫЙ ПАСПОРТ ФАКТОВ КАНДИДАТА" in audit_usr
    assert "коммерческий веб-бэкенд (Django/FastAPI/Flask)" in audit_usr
    assert len(res["grounded_facts_used"]) == 2


def test_clean_ats_gaps_removes_confirmed_skills_and_keeps_real_gaps() -> None:
    confirmed = ["Python", "Selenium", "Git", "Linux", "Pandas", "REST API"]

    # 1. Формат с префиксом и двоеточием: вырезает Selenium, Git, Linux и оставляет asyncio, BeautifulSoup
    raw1 = "В вакансии требуют, но нет в профиле (уточнить/подготовить к собесу): Selenium, asyncio, Git, BeautifulSoup, Linux"
    cleaned1 = clean_ats_gaps(raw1, confirmed)
    assert "asyncio" in cleaned1
    assert "BeautifulSoup" in cleaned1
    for present in ("selenium", "git", "linux"):
        assert present not in cleaned1.lower()

    # 2. Совет без двоеточия с алиасами и разным регистром
    raw2 = "Добавить в резюме SELENIUM WebDriver, гит, Linux; подготовить к собесу asyncio и BeautifulSoup"
    cleaned2 = clean_ats_gaps(raw2, confirmed)
    assert "asyncio" in cleaned2
    assert "BeautifulSoup" in cleaned2
    assert "selenium" not in cleaned2.lower()
    assert "гит" not in cleaned2.lower()
    assert "linux" not in cleaned2.lower()

    # 3. Все навыки уже подтверждены -> пустая строка
    raw3 = "Добавить в резюме: Selenium, Git и Linux"
    assert clean_ats_gaps(raw3, confirmed) == ""

    # 4. Пустой confirmed_skills -> исходная строка сохраняется (обратная совместимость)
    assert clean_ats_gaps("Добавить Docker", []) == "Добавить Docker"

    # 5. Интеграция с TwoPhaseScorer (Фаза 2 автоматически чистит ats_gaps)
    batch_json = json.dumps(
        {"items": [{"item_id": "0", "score": 82, "summary": "Парсинг", "pros": "Python", "cons": "asyncio", "red_flags": ""}]}
    )
    enrich_json = json.dumps(
        {
            "verdict": "clean",
            "verdict_label": "Надёжная",
            "reality_check": "Адекватная вакансия по парсингу.",
            "red_flags": [],
            "honest_fit": ["Python и Selenium подтверждены"],
            "questions_for_hr": ["Какой объём парсинга?"],
            "grounded_facts_used": ["Python", "Selenium"],
            "cover_letter": "Пишу парсеры на Python и Selenium.",
            "ats_gaps": "В вакансии требуют, но нет в профиле (уточнить/подготовить к собесу): Selenium, Git, asyncio, Linux, BeautifulSoup",
        },
        ensure_ascii=False,
    )
    prov = _CaptureStubProvider([batch_json, enrich_json])
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    profile = ProfileConfig(
        id="p_ats",
        name="Auto",
        bio="Python automation",
        facts=CandidateFactSheet(confirmed_skills=confirmed),
        scoring=ScoringConfig(min_score=60, batch_size=5),
    )
    vac = Vacancy(source="hh", external_id="1", title="Python Parser", company="X", url="https://hh.ru/1", description="Python")
    outcomes = TwoPhaseScorer(router=router, profile=profile).score_vacancies([vac])
    assert len(outcomes) == 1
    assert outcomes[0].score == 82
    assert outcomes[0].audit_verdict == "clean"
    assert "asyncio" in outcomes[0].ats_gaps
    assert "BeautifulSoup" in outcomes[0].ats_gaps
    assert "Selenium" not in outcomes[0].ats_gaps
    assert "Git" not in outcomes[0].ats_gaps
    assert "Linux" not in outcomes[0].ats_gaps


def test_gui_saves_facts_via_api_and_removes_duplicate_recheck_button(tmp_path: Path, monkeypatch: Any) -> None:
    # 1. Проверяем HTML/JS: блок паспорта фактов на вкладке 2 и всегда доступную кнопку глубокой проверки работодателя
    assert 'id="factsDetails"' in _HTML_PAGE
    assert "Паспорт фактов для AI (автозаполняется из резюме)" in _HTML_PAGE
    assert "🔍 Глубокая проверка работодателя и вакансии" in _HTML_PAGE
    assert 'auditBtn.textContent = savedAudit ? "🔍 Перепроверить"' not in _HTML_PAGE

    # 2. Поднимаем локальный сервер и проверяем сохранение facts через /api/save и /api/state
    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        facts_payload = {
            "confirmed_skills": ["Python", "Selenium", "Git", "Linux"],
            "confirmed_domains": ["веб-парсинг", "автоматизация отчётности"],
            "experience_breakdown": ["~3 года: ИТ-инфраструктура и автоматизация"],
            "not_claimed_domains": ["коммерческий веб-бэкенд (Django/FastAPI/Flask)"],
            "projects_brief": ["Парсер каталогов на Selenium"],
        }
        save_body = {
            "provider_label": "Google Gemini (бесплатно)",
            "api_key": "test-key",
            "model": "gemini-3.5-flash-lite",
            "profile_id": "grounded_track",
            "profile_name": "Python Automation",
            "language": "ru",
            "bio": "Автоматизация отчётности и парсинг.",
            "queries": ["Python автоматизация"],
            "facts": facts_payload,
        }
        r_save = requests.post(f"{base_url}/api/save", json=save_body, timeout=5)
        assert r_save.status_code == 200
        assert r_save.json()["ok"] is True

        # Проверяем на диске и через GET /api/state
        loaded_state = load_gui_state(tmp_path)
        assert loaded_state.facts["confirmed_skills"] == facts_payload["confirmed_skills"]
        assert loaded_state.facts["not_claimed_domains"] == facts_payload["not_claimed_domains"]

        r_state = requests.get(f"{base_url}/api/state", timeout=5)
        assert r_state.status_code == 200
        api_facts = r_state.json()["state"]["facts"]
        assert api_facts["confirmed_skills"] == facts_payload["confirmed_skills"]
        assert api_facts["experience_breakdown"] == facts_payload["experience_breakdown"]

        # 3. Проверяем автосохранение очищенных facts через /api/ai-setup/start
        stub_ai_json = json.dumps(
            {
                "id": "grounded_track",
                "name": "Python / Automation",
                "language": "ru",
                "bio": "~3 года в ИТ-инфраструктуре, автоматизация на Python (Selenium, Pandas, Git).",
                "facts": {
                    "confirmed_skills": ["Python", "Selenium", "Pandas", "Git", "Django"],
                    "confirmed_domains": ["веб-парсинг", "автоматизация отчётности"],
                    "experience_breakdown": ["~3 года: ИТ-инфраструктура и автоматизация отчётности"],
                    "not_claimed_domains": ["Selenium", "продакшн SQL-БД"],
                    "projects_brief": ["Парсеры на Selenium и Pandas"],
                },
                "queries": ["Python автоматизация"],
                "fulltext_queries": ["Selenium", "Pandas"],
                "tg_keywords": ["python", "парсинг"],
                "stop_words_title": ["senior"],
                "remote_only": True,
                "resume_rewrites": [],
                "improved_resume_md": "",
                "resume_advice": ["Добавить ссылки на проекты"],
                "suggested_edits": [],
            },
            ensure_ascii=False,
        )
        fake_router = LLMRouter(providers=[_CaptureStubProvider([stub_ai_json])], retry_sleep_scale=0.0)
        monkeypatch.setattr("job_radar.gui_setup.LLMRouter.from_config", lambda _cfg: fake_router)
        monkeypatch.setattr(
            "job_radar.gui_setup.discover_channels_for_profile",
            lambda _prof, **_kw: {"channels": ["job_python"], "verified": [], "rejected_count": 0},
        )

        resume_sample = (
            "Специалист по ИТ-инфраструктуре и автоматизации отчётности (~3 года).\n"
            "Стек: Python, Selenium, Pandas, Git, Linux. Удалённая работа."
        ).encode()
        r_start = requests.post(
            f"{base_url}/api/ai-setup/start",
            json={
                "form": save_body,
                "filename": "resume.txt",
                "content_b64": base64.b64encode(resume_sample).decode("ascii"),
                "verify_channels": False,
            },
            timeout=5,
        )
        assert r_start.status_code == 200
        task_id = r_start.json()["task_id"]

        deadline = time.monotonic() + 10.0
        task_data: dict[str, Any] = {}
        while time.monotonic() < deadline:
            r_st = requests.get(f"{base_url}/api/ai-setup/status?task_id={task_id}", timeout=5)
            task_data = r_st.json()
            if task_data.get("status") in ("done", "error"):
                break
            time.sleep(0.05)

        assert task_data.get("status") == "done", task_data
        res_facts = task_data["result"]["profile"]["facts"]
        assert "Selenium" in res_facts["confirmed_skills"]
        assert "Django" not in res_facts["confirmed_skills"]
        assert "Selenium" not in res_facts["not_claimed_domains"]
        assert any("django" in x.lower() for x in res_facts["not_claimed_domains"])

        # Убеждаемся, что обновлённый паспорт фактов сохранился в YAML на диске
        persisted = load_gui_state(tmp_path)
        assert persisted.facts["confirmed_skills"] == res_facts["confirmed_skills"]
        assert persisted.facts["not_claimed_domains"] == res_facts["not_claimed_domains"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_analyze_resume_with_advice_populates_and_grounds_facts() -> None:
    resume_src = (
        "Инженер автоматизации (~3 года в ИТ-инфраструктуре и поддержке).\n"
        "Проекты на Python: парсеры на Selenium, отчёты на Pandas, работа с Git, Linux, REST API, PowerShell."
    )
    stub_json = json.dumps(
        {
            "id": "auto_eng",
            "name": "Python Automation",
            "language": "ru",
            "bio": "~3 года в ИТ-инфраструктуре; проектная автоматизация на Python (Selenium, Pandas, REST API).",
            "facts": {
                "confirmed_skills": ["Python", "Selenium", "Pandas", "Git", "Linux", "REST API", "PowerShell", "FastAPI"],
                "confirmed_domains": ["веб-парсинг", "автоматизация отчётности"],
                "experience_breakdown": [
                    "~3 года: ИТ-инфраструктура и поддержка",
                    "проектная практика: Python-скрипты и парсеры",
                ],
                "not_claimed_domains": ["Git", "продакшн SQL-БД"],
                "projects_brief": ["Парсеры на Selenium и автоматизация отчётов на Pandas"],
            },
            "must_have": ["Python"],
            "nice_to_have": ["Linux"],
            "deal_breakers": ["звонки"],
            "custom_instructions": "Без звонков",
            "queries": ["Python автоматизация"],
            "fulltext_queries": ["Selenium", "Pandas"],
            "tg_keywords": ["python", "парсинг"],
            "stop_words_title": ["senior"],
            "remote_only": True,
            "resume_rewrites": [
                {
                    "section": "О себе",
                    "why": "Структурирует опыт",
                    "ready_text": "~3 года в ИТ-инфраструктуре, проекты на Python, Selenium и Pandas.",
                    "target_form_field": "about",
                }
            ],
            "improved_resume_md": "# Python Automation\n\n## О себе\n~3 года в ИТ-инфраструктуре, Python, Selenium, Pandas.\n",
            "resume_advice": ["Добавить ссылки на проекты"],
            "suggested_edits": [{"field": "min_score", "label": "Мин. балл AI", "mode": "replace", "value": "65", "reason": "Точнее"}],
        },
        ensure_ascii=False,
    )
    prov = _CaptureStubProvider([stub_json])
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    res = analyze_resume_with_advice(router, resume_src, language="ru", custom_instructions="Без звонков")

    assert "FastAPI" not in res.profile.facts.confirmed_skills
    for skill in ("Python", "Selenium", "Pandas", "Git", "Linux", "REST API", "PowerShell"):
        assert skill in res.profile.facts.confirmed_skills
    assert "Git" not in res.profile.facts.not_claimed_domains
    assert any("django" in x.lower() for x in res.profile.facts.not_claimed_domains)
    assert "facts:" in res.yaml_text
    assert "not_claimed_domains:" in res.yaml_text


def test_gui_strict_precheck_setting_and_flagged_filter_api(tmp_path: Path) -> None:
    from job_radar.db import VacancyDB

    # 1. Проверяем HTML/JS: чекбокс strict_precheck, кнопку фильтра отсеянных, блок проверки работодателя и защиту от дубля письма
    assert 'id="strict_precheck"' in _HTML_PAGE
    assert "Пропускать только надёжные вакансии (авто-предпроверка)" in _HTML_PAGE
    assert 'id="flaggedFilterBtn"' in _HTML_PAGE
    assert "⚠️ Сомнительные" in _HTML_PAGE
    assert "renderDeepAuditBlock" in _HTML_PAGE
    assert "normalizeLetterCompare" in _HTML_PAGE

    # 2. Обратная совместимость старого YAML без strict_precheck -> True по умолчанию
    legacy_prof = ProfileConfig.model_validate({"id": "old", "name": "Old", "scoring": {"min_score": 65}})
    assert legacy_prof.scoring.strict_precheck is True

    # 3. Проверяем сохранение strict_precheck и фильтрацию /api/vacancies по audit_verdict
    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        save_body = {
            "provider_label": "Google Gemini (бесплатно)",
            "api_key": "test-key",
            "model": "gemini-3.5-flash-lite",
            "profile_id": "precheck_track",
            "profile_name": "Precheck Track",
            "language": "ru",
            "bio": "Python automation.",
            "queries": ["Python"],
            "min_score": 60,
            "strict_precheck": False,
        }
        r_save = requests.post(f"{base_url}/api/save", json=save_body, timeout=5)
        assert r_save.status_code == 200 and r_save.json()["ok"] is True

        r_st1 = requests.get(f"{base_url}/api/state", timeout=5)
        assert r_st1.status_code == 200
        assert r_st1.json()["state"]["strict_precheck"] is False
        assert load_gui_state(tmp_path).strict_precheck is False

        # Включаем strict_precheck обратно в True
        save_body["strict_precheck"] = True
        r_save2 = requests.post(f"{base_url}/api/save", json=save_body, timeout=5)
        assert r_save2.status_code == 200
        assert requests.get(f"{base_url}/api/state", timeout=5).json()["state"]["strict_precheck"] is True

        # Записываем в SQLite 3 вакансии: clean (85), suspicious (59), high_risk (30)
        db = VacancyDB(tmp_path / "vacancies.db")
        db.upsert_vacancy(
            {
                "profile_id": "precheck_track",
                "source": "hh",
                "external_id": "c1",
                "title": "Clean Python Role",
                "company": "ProductCo",
                "url": "https://hh.ru/vacancy/c1",
                "status": "scored",
                "score": 85,
                "cover_letter": "Честное письмо",
                "deep_audit_json": json.dumps(
                    {"verdict": "clean", "verdict_label": "Надёжная", "honest_cover_letter": "Честное письмо"},
                    ensure_ascii=False,
                ),
            }
        )
        db.upsert_vacancy(
            {
                "profile_id": "precheck_track",
                "source": "hh",
                "external_id": "s1",
                "title": "Agency Role",
                "company": "WebStudio",
                "url": "https://hh.ru/vacancy/s1",
                "status": "scored",
                "score": 59,
                "deep_audit_json": json.dumps(
                    {"verdict": "suspicious", "verdict_label": "Есть сомнения", "red_flags": ["Веб-студия"]},
                    ensure_ascii=False,
                ),
            }
        )
        db.upsert_vacancy(
            {
                "profile_id": "precheck_track",
                "source": "hh",
                "external_id": "r1",
                "title": "Scam Role",
                "company": "Shadow",
                "url": "https://hh.ru/vacancy/r1",
                "status": "scored",
                "score": 30,
                "deep_audit_json": json.dumps(
                    {"verdict": "high_risk", "verdict_label": "Высокий риск", "red_flags": ["Серый найм"]},
                    ensure_ascii=False,
                ),
            }
        )

        # Основная выдача (подходящие + прошедшие предпроверку) показывает только clean
        r_main = requests.get(f"{base_url}/api/vacancies?mode=db&min_score=matching&audit_verdict=passed", timeout=5)
        assert r_main.status_code == 200
        d_main = r_main.json()
        assert len(d_main["items"]) == 1
        assert d_main["items"][0]["external_id"] == "c1"
        assert d_main["items"][0]["audit_verdict"] == "clean"
        assert d_main["suspicious_count"] == 1
        assert d_main["high_risk_count"] == 1
        assert d_main["flagged_count"] == 2
        assert d_main["matching_count"] == 1

        # Кнопка «⚠️ Сомнительные и риск (N)» (audit_verdict=flagged) возвращает обе отсеянные карточки
        r_flag = requests.get(f"{base_url}/api/vacancies?mode=db&min_score=0&audit_verdict=flagged", timeout=5)
        assert r_flag.status_code == 200
        d_flag = r_flag.json()
        assert len(d_flag["items"]) == 2
        assert {x["audit_verdict"] for x in d_flag["items"]} == {"suspicious", "high_risk"}
    finally:
        srv.shutdown()
        srv.server_close()
