"""Автотесты точности AI-разбора (рубрикатор, пробелы, условия отклика, ЗП) и скоростного UX (GUI + Telegram)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from job_radar.config_schema import (
    CandidateFactSheet,
    FilterConfig,
    LLMProviderConfig,
    ProfileConfig,
    ScoringConfig,
)
from job_radar.db import VacancyDB
from job_radar.exporters.telegram_notifier import TELEGRAM_MAX_LEN, format_vacancy_card
from job_radar.gui_setup import _HTML_PAGE, create_setup_server, sort_vacancy_items
from job_radar.llm.auditor import PrecheckEnrichResponse, build_compat_ats_gaps, clean_gap_list
from job_radar.llm.prompts import PromptBuilder
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.llm.scorer import TwoPhaseScorer, compute_calibrated_score
from job_radar.normalization import parse_salary_range
from job_radar.sources.base import SourceContext, Vacancy
from job_radar.sources.hh import HHSource


class _StubProvider(BaseLLMProvider):
    def __init__(self, responses: list[str], name: str = "stub-precision") -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model=name, rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test")
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls.append((system_prompt, user_prompt))
        return LLMCallResult(
            raw_text=self._responses.pop(0),
            model=self.config.model,
            provider="openai_compatible",
            input_tokens=120,
            output_tokens=80,
        )


def test_score_breakdown_calibration_and_must_have_gaps_ceiling() -> None:
    # 1. Идеальное совпадение без обязательных пробелов -> 90+ допустимо
    assert (
        compute_calibrated_score(
            75,
            {"stack_tasks": 24, "experience_level": 23, "conditions_fit": 25, "company_clarity": 23},
            must_have_gaps=[],
        )
        == 95
    )

    # 2. 1-2 обязательных пробела -> потолок строго <= 88
    assert (
        compute_calibrated_score(
            96,
            {"stack_tasks": 24, "experience_level": 23, "conditions_fit": 25, "company_clarity": 24},
            must_have_gaps=["Docker"],
        )
        == 88
    )
    assert (
        compute_calibrated_score(
            95,
            {"stack_tasks": 23, "experience_level": 22, "conditions_fit": 24, "company_clarity": 23},
            must_have_gaps=["Docker", "PostgreSQL"],
        )
        == 88
    )

    # 3. 3+ обязательных пробела -> потолок строго <= 78
    assert (
        compute_calibrated_score(
            94,
            {"stack_tasks": 22, "experience_level": 21, "conditions_fit": 24, "company_clarity": 23},
            must_have_gaps=["Docker", "PostgreSQL", "Kafka"],
        )
        == 78
    )

    # 4. Если сумма осей уже ниже потолка — сохраняем точную сумму
    assert (
        compute_calibrated_score(
            90,
            {"stack_tasks": 18, "experience_level": 17, "conditions_fit": 22, "company_clarity": 19},
            must_have_gaps=["Docker"],
        )
        == 76
    )

    # 5. Интеграция с TwoPhaseScorer: извлечение tldr/application_requirements/gaps, очистка от confirmed_skills и потолок <= 88
    confirmed = ["Python", "Selenium", "Git", "Linux", "Pandas"]
    vac = Vacancy(
        source="hh",
        external_id="p2_cal",
        title="Python Automation Engineer",
        company="ProductTech",
        url="https://hh.ru/vacancy/p2_cal",
        description="Нужен Python, Selenium, Docker. В отклике перечислите 2-3 проекта и AI-инструменты.",
        hydrated=True,
    )
    phase1 = json.dumps(
        {
            "items": [
                {
                    "item_id": "0",
                    "score": 95,
                    "summary": "Автоматизация внутренних процессов на Python",
                    "pros": "Python, Selenium",
                    "cons": "Нужен Docker",
                    "red_flags": "",
                }
            ]
        },
        ensure_ascii=False,
    )
    phase2 = json.dumps(
        {
            "verdict": "clean",
            "verdict_label": "Надёжная",
            "tldr": "Автоматизация отчётов и парсинга на Python; удалённо, без звонков.",
            "application_requirements": [
                "Перечислить 2–3 реальных проекта",
                "Указать используемые AI-инструменты",
            ],
            "must_have_gaps": ["Selenium", "Docker", "Git"],
            "nice_to_have_gaps": ["Linux", "Kubernetes", "Docker"],
            "score_breakdown": {
                "stack_tasks": 24,
                "experience_level": 23,
                "conditions_fit": 25,
                "company_clarity": 24,
            },
            "reality_check": "Понятная продуктовая команда и прозрачный стек.",
            "red_flags": [],
            "honest_fit": ["Python и Selenium подтверждены", "Docker потребуется дотянуть"],
            "questions_for_hr": ["Какой формат оформления (ГПХ/самозанятость или ТК)?"],
            "ats_gaps": "",
            "grounded_facts_used": ["Python", "Selenium", "Парсер каталогов"],
            "cover_letter": "Реализовал 2 проекта на Python и Selenium; использую локальные LLM-инструменты.",
        },
        ensure_ascii=False,
    )
    prov = _StubProvider([phase1, phase2])
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    profile = ProfileConfig(
        id="auto",
        name="Python Auto",
        bio="Автоматизация на Python",
        facts=CandidateFactSheet(confirmed_skills=confirmed),
        scoring=ScoringConfig(min_score=60, batch_size=5),
    )

    outcomes = TwoPhaseScorer(router=router, profile=profile).score_vacancies([vac])
    assert len(outcomes) == 1
    out = outcomes[0]
    # После очистки Selenium и Git из must_have_gaps остался 1 реальный пробел (Docker) -> потолок 88 (вместо 96)
    assert out.score == 88
    assert out.audit_verdict == "clean"
    assert out.ats_gaps == "Обязательно: Docker | Плюсом: Kubernetes"

    audit = json.loads(out.deep_audit_json)
    assert audit["tldr"] == "Автоматизация отчётов и парсинга на Python; удалённо, без звонков."
    assert audit["application_requirements"] == [
        "Перечислить 2–3 реальных проекта",
        "Указать используемые AI-инструменты",
    ]
    assert audit["must_have_gaps"] == ["Docker"]
    assert audit["nice_to_have_gaps"] == ["Kubernetes"]
    assert audit["score_breakdown"] == {
        "stack_tasks": 24,
        "experience_level": 23,
        "conditions_fit": 25,
        "company_clarity": 24,
    }
    assert audit["manual_recheck"] is False


def test_clean_gap_list_and_compat_ats_gaps_strip_confirmed_skills() -> None:
    confirmed = ["Python", "Selenium", "Git", "Linux", "Pandas", "REST API", "SQLite"]
    cleaned_must = clean_gap_list(
        [
            "Python 3",
            "SELENIUM WebDriver",
            "Docker",
            "Git / Linux",
            "Selenium / asyncio",
            "PostgreSQL",
            "docker",
        ],
        confirmed,
    )
    assert cleaned_must == ["Docker", "asyncio", "PostgreSQL"]

    cleaned_nice = clean_gap_list(["SQLite3", "Kubernetes", "RESTful API", "FastAPI"], confirmed)
    assert cleaned_nice == ["Kubernetes", "FastAPI"]

    compat = build_compat_ats_gaps(
        ["Selenium", "Docker"],
        ["Docker", "Linux", "Kubernetes"],
        fallback_ats_gaps="Старый фоллбек",
        confirmed_skills=confirmed,
    )
    assert compat == "Обязательно: Docker | Плюсом: Kubernetes"

    # Обратная совместимость PrecheckEnrichResponse со старым минимальным JSON
    legacy = PrecheckEnrichResponse.model_validate({"verdict": "clean", "cover_letter": "Привет"})
    assert legacy.tldr == ""
    assert legacy.application_requirements == []
    assert legacy.must_have_gaps == []
    assert legacy.nice_to_have_gaps == []
    assert legacy.score_breakdown == {}


def test_prompts_enforce_application_requirements_fact_isolation_and_smart_hr_questions() -> None:
    profile = ProfileConfig(
        id="p1",
        name="Python Automation",
        bio="Автоматизация на Python",
        facts=CandidateFactSheet(
            confirmed_skills=["Python", "Selenium", "Pandas"],
            confirmed_domains=["автоматизация отчётности"],
            experience_breakdown=["~3 года: ИТ-инфраструктура и автоматизация"],
            projects_brief=["Парсер прайсов на Selenium", "Бот уведомлений на Python"],
        ),
        custom_instructions="Без звонков, продаж и 1С",
    )
    pb = PromptBuilder(profile)

    # Фаза 1: изоляция фактов в pros и запрет переноса формулировок профиля на компанию
    p1_sys = pb.build_batch_scoring_system_prompt()
    assert "confirmed_skills" in p1_sys
    assert "Cursor" in p1_sys and "Claude" in p1_sys
    assert "локальные AI" in p1_sys

    # Фаза 2: полная схема + выполнение application_requirements + запрет глупых вопросов + изоляция фактов
    p2_sys = pb.build_precheck_enrich_system_prompt()
    for field_token in (
        '"tldr"',
        '"application_requirements"',
        '"must_have_gaps"',
        '"nice_to_have_gaps"',
        '"score_breakdown"',
        '"stack_tasks"',
        '"experience_level"',
        '"conditions_fit"',
        '"company_clarity"',
    ):
        assert field_token in p2_sys

    assert p2_sys.index('"grounded_facts_used"') < p2_sys.index('"cover_letter"')
    assert "Обязательное выполнение application_requirements в письме" in p2_sys
    assert "ОБЯЗАН выполнить КАЖДОЕ условие из application_requirements" in p2_sys
    assert "Запрет «глупых» вопросов в questions_for_hr" in p2_sys
    assert "ТОЛЬКО того, чего НЕТ в тексте вакансии" in p2_sys
    assert "Прямой ЗАПРЕТ переспрашивать то, что уже явно написано" in p2_sys
    assert "локальные AI" in p2_sys
    assert "Cursor" in p2_sys and "Claude" in p2_sys


def test_salary_net_and_gross_parsing_in_normalization_and_hh_source() -> None:
    rates = {"RUB": 1.0}
    p_net = parse_salary_range("150 000 - 200 000 ₽ на руки", rates=rates)
    assert p_net.is_gross is False
    assert p_net.display == "150 000–200 000 RUB на руки"

    p_gross = parse_salary_range(raw_from=180000, raw_to=220000, currency_hint="RUR", gross_hint=True, rates=rates)
    assert p_gross.is_gross is True
    assert p_gross.display == "180 000–220 000 RUB до вычета"

    p_unknown = parse_salary_range(raw_from=120000, currency_hint="RUB", gross_hint=None, rates=rates)
    assert p_unknown.is_gross is None
    assert p_unknown.display == "от 120 000 RUB"

    # Проверка HHSource._collect_via_api и hydrate с gross=False ("на руки")
    class _FakeHttp:
        def __init__(self, payloads: list[dict[str, Any]]) -> None:
            self._payloads = list(payloads)

        def get(self, url: str, params: Any = None, headers: Any = None, browser: bool = False) -> Any:
            data = self._payloads.pop(0)
            return type(
                "Resp",
                (),
                {
                    "status_code": 200,
                    "ok": True,
                    "json": lambda self: data,
                    "raise_for_status": lambda self: None,
                    "text": "",
                },
            )()

    api_list_payload = {
        "items": [
            {
                "id": "555",
                "name": "Python Automation",
                "employer": {"name": "NetPayCo"},
                "alternate_url": "https://hh.ru/vacancy/555",
                "area": {"name": "Москва"},
                "schedule": {"name": "Удаленная работа"},
                "salary": {"from": 160000, "to": 210000, "currency": "RUR", "gross": False},
                "snippet": {"requirement": "Python", "responsibility": "Скрипты"},
                "published_at": "2026-05-20T10:00:00+0300",
            }
        ]
    }
    profile = ProfileConfig(
        id="hh_test",
        name="HH",
        bio="Python",
        search=FilterConfig(queries=["Python"]),
    )
    ctx = SourceContext(profile=profile, client=_FakeHttp([api_list_payload]), hh_access_token="tok", currency_rates=rates)  # type: ignore[arg-type]
    hh = HHSource()
    items, errors = hh._collect_via_api(ctx)  # type: ignore[misc]
    assert errors == []
    assert len(items) == 1
    assert items[0].salary == "160 000–210 000 RUB на руки"

    # Проверка hydrate: если в первичной карточке не было пометки gross/net, hydrate дозаполнит "до вычета"
    hydrate_payload = {
        "description": "<p>Автоматизация процессов на Python</p>",
        "key_skills": [{"name": "Python"}],
        "salary": {"from": 180000, "to": 220000, "currency": "RUR", "gross": True},
    }
    vac_no_gross = Vacancy(
        source="hh",
        external_id="556",
        title="Python Dev",
        company="GrossCo",
        url="https://hh.ru/vacancy/556",
        salary="180 000–220 000 RUB",
        hydrated=False,
    )
    ctx_h = SourceContext(profile=profile, client=_FakeHttp([hydrate_payload]), hh_access_token="tok", currency_rates=rates)  # type: ignore[arg-type]
    hydrated = hh.hydrate(vac_no_gross, ctx_h)
    assert hydrated.salary == "180 000–220 000 RUB до вычета"


def test_telegram_card_compact_format_with_requirements_gaps_and_pre_block() -> None:
    vac: dict[str, Any] = {
        "title": "Python AI Automation Engineer",
        "company": "ProductLab",
        "source": "hh",
        "salary": "160 000–200 000 RUB на руки",
        "location": "Удалённо",
        "score": 86,
        "summary": "Длинная старая выжимка, которую должен заменить короткий tldr",
        "cover_letter": "Привет! Сделал 2 парсера на Python и Selenium, использую LLM-пайплайны.",
        "url": "https://hh.ru/vacancy/999",
        "deep_audit_json": json.dumps(
            {
                "verdict": "clean",
                "verdict_label": "Надёжная",
                "tldr": "Скрипты автоматизации и AI-интеграции на Python; полная удалёнка без звонков.",
                "application_requirements": [
                    "Указать 2–3 проекта в отклике",
                    "Начать со слова «Автоматизация»",
                ],
                "must_have_gaps": ["Docker", "PostgreSQL"],
                "nice_to_have_gaps": ["Kubernetes"],
            },
            ensure_ascii=False,
        ),
    }
    card = format_vacancy_card(1, vac)
    assert len(card) <= TELEGRAM_MAX_LEN
    assert "🟢 86/100" in card
    assert "✅ Надёжная" in card
    assert "160 000–200 000 RUB на руки" in card
    assert "Скрипты автоматизации и AI-интеграции на Python" in card
    assert "⚡ <b>Условие отклика:</b>" in card
    assert "Указать 2–3 проекта в отклике" in card
    assert "🎯 <b>Пробелы (обязательно):</b> Docker, PostgreSQL" in card
    assert "<pre><code>Привет! Сделал 2 парсера" in card
    assert "</code></pre>" in card
    assert card.count("<pre>") == card.count("</pre>")
    assert card.count("<code>") == card.count("</code>")
    assert 'href="https://hh.ru/vacancy/999"' in card


def test_gui_fast_scan_ui_sorting_api_and_node_js_syntax(tmp_path: Path) -> None:
    # 1. Проверяем наличие элементов Split-View UX и строгое сохранение raw-строки JS
    for expected in (
        'id="vacanciesList"',
        'id="vacancyDetailPane"',
        'id="vacSortSelect"',
        "🔥 Срочные (свежие + балл)",
        "🎯 По баллу",
        "🕒 Сначала новые",
        "📋 Чек-лист отклика",
        "Будет плюсом:",
        "⚡ Копировать письмо и открыть ↗",
        "✅ Отметить «Откликнулся»",
        "🔍 Глубокая проверка работодателя и вакансии",
        "manual_recheck",
    ):
        assert expected in _HTML_PAGE, f"Не найден обязательный элемент UX в _HTML_PAGE: {expected}"

    # 2. Проверка синтаксиса всего <script> через node --check (если node установлен)
    match = re.search(r"<script>([\s\S]*?)</script>", _HTML_PAGE)
    assert match is not None
    node_bin = shutil.which("node")
    assert node_bin is not None, "node должен быть доступен для проверки JS через node --check"
    js_file = tmp_path / "gui_fast_scan_check.js"
    js_file.write_text(match.group(1), encoding="utf-8")
    proc = subprocess.run([node_bin, "--check", str(js_file)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Ошибка синтаксиса JS (node --check): {proc.stderr}"

    # 3. Проверка логики сортировки sort_vacancy_items (urgent vs score vs newest)
    now = datetime(2026, 5, 20, 12, 0, tzinfo=timezone.utc)
    v_fresh_good = {
        "id": 1,
        "title": "Fresh Good",
        "score": 84,
        "published_at": (now - timedelta(hours=1)).isoformat(),
    }
    v_old_top = {
        "id": 2,
        "title": "Old Top",
        "score": 91,
        "published_at": (now - timedelta(days=6)).isoformat(),
    }
    v_newest_mid = {
        "id": 3,
        "title": "Newest Mid",
        "score": 72,
        "published_at": (now - timedelta(minutes=15)).isoformat(),
    }
    sample = [v_old_top, v_newest_mid, v_fresh_good]

    by_urgent = [x["title"] for x in sort_vacancy_items(sample, "urgent", now=now)]
    assert by_urgent[0] == "Fresh Good"  # свежая 84 + бонус свежести выше 6-дневной 91

    by_score = [x["title"] for x in sort_vacancy_items(sample, "score", now=now)]
    assert by_score == ["Old Top", "Fresh Good", "Newest Mid"]

    by_newest = [x["title"] for x in sort_vacancy_items(sample, "newest", now=now)]
    assert by_newest == ["Newest Mid", "Fresh Good", "Old Top"]

    # 4. Проверка параметра ?sort= на локальном HTTP-сервере /api/vacancies
    db = VacancyDB(tmp_path / "vacancies.db")
    for idx, item in enumerate(sample, start=1):
        db.upsert_vacancy(
            {
                "profile_id": "default",
                "source": "hh",
                "external_id": f"s{idx}",
                "title": item["title"],
                "company": f"Comp{idx}",
                "url": f"https://hh.ru/vacancy/s{idx}",
                "published_at": item["published_at"],
                "status": "scored",
                "score": item["score"],
                "deep_audit_json": json.dumps({"verdict": "clean"}, ensure_ascii=False),
            }
        )

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        r_score = requests.get(f"{base_url}/api/vacancies?mode=db&min_score=0&sort=score", timeout=5)
        assert r_score.status_code == 200
        assert [x["title"] for x in r_score.json()["items"]] == ["Old Top", "Fresh Good", "Newest Mid"]

        r_newest = requests.get(f"{base_url}/api/vacancies?mode=db&min_score=0&sort=newest", timeout=5)
        assert r_newest.status_code == 200
        assert [x["title"] for x in r_newest.json()["items"]] == ["Newest Mid", "Fresh Good", "Old Top"]
    finally:
        srv.shutdown()
        srv.server_close()
