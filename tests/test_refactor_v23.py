"""Автотесты рефакторинга v2.3: границы стоп-слов, мультипрофильность, очередь оценки,
починка Getmatch / удаление SuperJob, честные письма с чек-листами, автодогенерация и единый Telegram-отчёт."""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from pathlib import Path
from typing import Any

import requests

from job_radar.config_schema import (
    AppConfig,
    FilterConfig,
    LLMProviderConfig,
    ProfileConfig,
    RuntimeSettings,
    ScoringConfig,
    SourcesConfig,
)
from job_radar.db import SCHEMA_VERSION, VacancyDB
from job_radar.exporters.telegram_notifier import (
    TELEGRAM_MAX_LEN,
    TelegramNotifier,
    build_unified_report_messages,
)
from job_radar.gui_setup import create_setup_server
from job_radar.llm.auditor import detect_explicit_apply_checklist
from job_radar.llm.copilot import analyze_resume_with_advice
from job_radar.llm.prompts import PromptBuilder
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.llm.scorer import TwoPhaseScorer
from job_radar.normalization import compile_keyword_patterns, has_stop_word
from job_radar.pipeline import run_pipeline
from job_radar.sources.base import SourceFetchResult, Vacancy
from job_radar.sources.getmatch import parse_getmatch_offers
from job_radar.sources.registry import ensure_builtin_sources_loaded, get_source, list_registered_sources


class _MockLLM(BaseLLMProvider):
    def __init__(self, responses: list[str], model: str = "mock-v23") -> None:
        super().__init__(LLMProviderConfig(provider="openai_compatible", model=model, rpm_limit=0, max_retries=1), "k")
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls.append((system_prompt, user_prompt))
        return LLMCallResult(raw_text=self._responses.pop(0), model=self.config.model, provider="mock", input_tokens=50, output_tokens=50)


def test_stop_words_whole_word_boundaries_cyrillic_and_latin() -> None:
    # Короткие латинские и кириллические стоп-слова не режут подстроки (callback, leader, javascript, 1call)
    stops = ["call", "lead", "1с", "java", "c++", "колл-центр"]

    assert not has_stop_word("Python Developer (webhook & callback handler)", stops)
    assert not has_stop_word("Industry leader in AI automation", stops)
    assert not has_stop_word("JavaScript / TypeScript Engineer", stops)
    assert not has_stop_word("1call API integration specialist", stops)
    assert not has_stop_word("Objective-ObjC++ bridge", stops)

    # Целые слова и дефисные конструкции отсекаются чётко
    assert has_stop_word("Оператор call-центра", stops)
    assert has_stop_word("Cold call specialist", stops)
    assert has_stop_word("Team Lead Python", stops)
    assert has_stop_word("Lead Backend Engineer", stops)
    assert has_stop_word("Разработчик 1С:Предприятие", stops)
    assert has_stop_word("Программист 1C (удалённо)", stops)
    assert has_stop_word("Java Developer", stops)
    assert has_stop_word("Разработчик C++20 / Linux", stops)
    assert has_stop_word("Менеджер в колл центр", stops)


def test_real_db_copy_non_destructive_migration_preserves_all_vacancies_and_statuses(tmp_path: Path) -> None:
    real_db = Path(__file__).resolve().parent.parent / "vacancies.db"
    if not real_db.exists():
        return

    copied_db = tmp_path / "vacancies_copy.db"
    src_conn = sqlite3.connect(real_db)
    dst_conn = sqlite3.connect(copied_db)
    src_conn.backup(dst_conn)
    dst_conn.close()
    src_conn.close()

    with sqlite3.connect(copied_db) as conn:
        before_total = int(conn.execute("SELECT COUNT(*) FROM vacancies").fetchone()[0])
        before_visible = int(
            conn.execute("SELECT COUNT(*) FROM vacancies WHERE status NOT IN ('skipped', 'pending')").fetchone()[0]
        )
        before_statuses = dict(
            conn.execute("SELECT user_status, COUNT(*) FROM vacancies GROUP BY user_status").fetchall()
        )
        before_notes = int(
            conn.execute("SELECT COUNT(*) FROM vacancies WHERE user_notes != '' OR dialog_log != ''").fetchone()[0]
        )

    migrated_db = VacancyDB(copied_db)
    with sqlite3.connect(copied_db) as conn:
        ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
        cols = {row[1] for row in conn.execute("PRAGMA table_info(vacancies)").fetchall()}
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        after_total = int(conn.execute("SELECT COUNT(*) FROM vacancies").fetchone()[0])
        after_statuses = dict(
            conn.execute("SELECT user_status, COUNT(*) FROM vacancies GROUP BY user_status").fetchall()
        )
        after_notes = int(
            conn.execute("SELECT COUNT(*) FROM vacancies WHERE user_notes != '' OR dialog_log != ''").fetchone()[0]
        )

    assert ver == SCHEMA_VERSION == 12
    assert "has_apply_checklist" in cols
    assert "apply_checklist_json" in cols
    assert "letter_warnings_json" in cols
    assert "original_cover_letter" in cols
    assert "cover_letter_model" in cols
    assert "has_test" in cols
    assert "profiles" in tables
    assert "learning_rules" in tables
    assert "letter_examples" in tables
    assert after_total == before_total
    assert after_statuses == before_statuses
    assert after_notes == before_notes
    assert migrated_db.list_vacancies()["total"] == before_visible


def test_getmatch_v2_parser_and_superjob_removed() -> None:
    # 1. Новый JSON-формат Getmatch (location_items, skills_objects, company dict, salary_description с \u200d)
    offers = [
        {
            "id": 37700,
            "is_active": True,
            "position": "Python Automation & LLM Engineer",
            "skills_objects": [{"name": "Python"}, {"name": "Selenium"}, {"name": "LLM"}],
            "location_items": [{"label": "Россия", "format": "remote", "exclude": False}],
            "company": {"name": "DataFlow AI"},
            "url": "/vacancies/37700-python-automation",
            "salary_display_from": None,
            "salary_display_to": None,
            "salary_currency": None,
            "salary_taxes": "net",
            "salary_description": "от 180 000 ₽/\u200dмес на руки",
            "offer_description": "<p>Пишем парсеры и AI-инструменты. Кодовое слово: РАДАР.</p>",
            "published_at": "2026-12-19T08:00:00",
        },
        {
            "id": 37701,
            "is_active": True,
            "position": "Python Office Only",
            "skills_objects": [{"name": "Python"}],
            "location_items": [{"label": "Лимасол", "format": "office", "exclude": False}],
            "company": {"name": "OfficeCorp"},
            "offer_description": "<p>Строго офис.</p>",
        },
    ]
    compiled = compile_keyword_patterns(["python", "llm"])
    parsed = parse_getmatch_offers(
        offers,
        compiled_keywords=compiled,
        remote_only=True,
        max_items=10,
        currency_rates={"RUB": 1.0},
    )
    assert len(parsed) == 1
    assert parsed[0].company == "DataFlow AI"
    assert "Удалённо" in parsed[0].location
    assert parsed[0].salary_min_norm == 180000
    assert "на руки" in parsed[0].salary

    # 2. SuperJob полностью удалён из реестра, дефолтов и тихо отбрасывается из старых YAML
    ensure_builtin_sources_loaded()
    assert "superjob" not in SourcesConfig().enabled
    assert "superjob" not in list_registered_sources()
    assert get_source("superjob") is None
    legacy_sources = SourcesConfig.model_validate({"enabled": {"hh": True, "superjob": True}})
    assert legacy_sources.enabled == {"hh": True}


def test_unified_telegram_report_single_message_and_4096_chunking() -> None:
    # 1. Короткий список -> ровно 1 сообщение с типом запуска, профилем и статистикой
    short_vacs = [
        {
            "title": "Python AI Engineer",
            "company": "Acme Lab",
            "salary": "от 160 000 RUB на руки",
            "location": "Удалённо",
            "score": 88,
            "has_apply_checklist": True,
            "url": "https://hh.ru/vacancy/101",
        },
        {
            "title": "Разработчик парсеров",
            "company": "DataBot",
            "salary": "140 000 RUB",
            "location": "Удалённо",
            "score": 76,
            "has_apply_checklist": False,
            "url": "https://hh.ru/vacancy/102",
        },
    ]
    msgs_single = build_unified_report_messages(
        vacancies=short_vacs,
        profile_names=["Python / Автоматизация"],
        total_collected=45,
        total_scored=18,
        total_matched=2,
        run_mode="scheduled",
        run_time_str="09:30",
    )
    assert len(msgs_single) == 1
    assert "Отклик · новые вакансии (2)" in msgs_single[0]
    assert "09:30 · авто" in msgs_single[0]
    assert "Собрано 45 → оценено 18 · Python / Автоматизация" in msgs_single[0]
    assert "📋 чек-лист" in msgs_single[0]
    assert "140к ₽" in msgs_single[0]
    assert "Открыть ↗" not in msgs_single[0]
    assert "Часть " not in msgs_single[0]

    # 2. Большой список (>4096 символов) -> аккуратно разбивается на 1/N..N/N без обрыва карточек и тегов
    many_vacs = [
        {
            "title": f"Инженер автоматизации Python и LLM систем #{i} <test>",
            "company": f"Технологическая Компания Альфа-{i} & Партнёры",
            "salary": "150 000–210 000 RUB на руки",
            "location": "Удалённо (РФ / СНГ)",
            "score": 82,
            "has_apply_checklist": (i % 2 == 0),
            "url": f"https://hh.ru/vacancy/{10000 + i}",
        }
        for i in range(1, 36)
    ]
    msgs_multi = build_unified_report_messages(
        vacancies=many_vacs,
        profile_names=["Python / Автоматизация", "AI / LLM"],
        total_collected=120,
        total_scored=60,
        total_matched=35,
        run_mode="manual",
        run_time_str="14:15",
    )
    assert len(msgs_multi) >= 2
    total_parts = len(msgs_multi)
    for idx, m in enumerate(msgs_multi, start=1):
        assert len(m) <= TELEGRAM_MAX_LEN
        assert f"{idx}/{total_parts}" in m
        assert m.count("<b>") == m.count("</b>")
        assert m.count("<a ") == m.count("</a>")
        assert "<test>" not in m  # экранировано

    joined_all = "\n".join(msgs_multi)
    for i in range(1, 36):
        assert f"https://hh.ru/vacancy/{10000 + i}" in joined_all


def test_guaranteed_scoring_queue_cover_letter_backfill_and_checklist_badge(
    tmp_path: Path, monkeypatch: Any
) -> None:
    output_dir = tmp_path / "output"
    logs_dir = tmp_path / "logs"
    output_dir.mkdir()
    logs_dir.mkdir()

    # 5 свежих вакансий при лимите max_ai_per_run=2 -> 2 оцениваются сейчас, 3 уходят в pending очередь БД!
    distinct_pairs = [
        ("Python Parser Developer", "AlphaData"),
        ("AI Automation Engineer", "BetaCloud"),
        ("Backend Scripter Python", "GammaRetail"),
        ("Инженер автоматизации отчётов", "DeltaMed"),
        ("Разработчик Telegram-утилит", "EpsilonLogistics"),
    ]
    raw_vacs = [
        Vacancy(
            source="hh",
            external_id=f"q{i}",
            title=title,
            company=company,
            url=f"https://hh.ru/vacancy/q{i}",
            description=(
                f"Разработка Python скриптов #{i} ({company}). Начните сопроводительное письмо со слова АВТОМАТИКА "
                "и пришлите ссылку на GitHub."
            ),
            hydrated=True,
        )
        for i, (title, company) in enumerate(distinct_pairs, start=1)
    ]

    def _p1_pair() -> str:
        return json.dumps(
            {
                "items": [
                    {"item_id": "0", "score": 84, "summary": "Скрипты Python", "pros": "Python", "cons": "—", "red_flags": ""},
                    {"item_id": "1", "score": 81, "summary": "Парсеры Python", "pros": "Python", "cons": "—", "red_flags": ""},
                ]
            },
            ensure_ascii=False,
        )

    def _p2_with_checklist(n: int) -> str:
        return json.dumps(
            {
                "verdict": "clean",
                "verdict_label": "Надёжная",
                "tldr": "Удалённая автоматизация на Python.",
                "has_apply_checklist": True,
                "application_requirements": [
                    "Начать письмо со слова АВТОМАТИКА",
                    "Прислать ссылку на GitHub",
                ],
                "must_have_gaps": [],
                "nice_to_have_gaps": [],
                "score_breakdown": {"stack_tasks": 22, "experience_level": 21, "conditions_fit": 23, "company_clarity": 20},
                "reality_check": "Понятные задачи внутри команды.",
                "red_flags": [],
                "honest_fit": ["Python подтверждён"],
                "questions_for_hr": ["Какой объём парсинга?"],
                "ats_gaps": "",
                "grounded_facts_used": ["Python", "RouteBot"],
                "cover_letter": f"АВТОМАТИКА. Делал парсер RouteBot на Python. GitHub: https://github.com/demo #{n}",
            },
            ensure_ascii=False,
        )

    # Запуск 1: оцениваем 2 вакансии из 5, 3 сохраняются в pending. Также имитируем деградировавший источник (проверяем, что в TG нет спама!)
    prov1 = _MockLLM([_p1_pair(), _p2_with_checklist(1), _p2_with_checklist(2)])
    router1 = LLMRouter(providers=[prov1], retry_sleep_scale=0.0)

    profile = ProfileConfig(
        id="auto_prof",
        name="Python / Автоматизация",
        bio="Python, парсинг, RouteBot",
        portfolio_url="https://github.com/demo",
        telegram_contact="@demo_user",
        salary_expectation="от 120 000 ₽",
        honesty_rules="Не приписывать highload прод",
        search=FilterConfig(queries=["Python"]),
        scoring=ScoringConfig(min_score=70, max_ai_per_run=2, batch_size=2, generate_cover_letter=True),
        sources=SourcesConfig(enabled={"hh": True, "getmatch": True}),
    )
    settings = RuntimeSettings(
        config=AppConfig(profiles=[profile]),
        base_dir=tmp_path,
        config_path=tmp_path / "config.yaml",
        db_path=tmp_path / "vacancies.db",
        output_dir=output_dir,
        logs_dir=logs_dir,
        telegram_bot_token="tok",
        telegram_chat_id="chat1",
    )

    tg_sent: list[str] = []
    monkeypatch.setattr("job_radar.pipeline.LLMRouter.from_config", lambda _c: router1)
    monkeypatch.setattr(
        "job_radar.pipeline._collect_profile_sources",
        lambda _p, _ctx, _w: [
            SourceFetchResult(source_name="hh", items=raw_vacs),
            SourceFetchResult(source_name="getmatch", items=[], errors=["timeout"]),
        ],
    )
    monkeypatch.setattr("job_radar.pipeline.drain_telegram_callbacks", lambda *_a, **_kw: 0)
    monkeypatch.setattr(
        TelegramNotifier,
        "_send_message",
        lambda _self, text: tg_sent.append(text) or True,
    )

    db = VacancyDB(settings.db_path)
    for r_i in range(3):
        db.record_source_run(run_id=f"old_{r_i}", profile_id="auto_prof", source="getmatch", fetched_count=0, error_count=1, last_error="0 вак")
        # Старые записи удалённого superjob не должны вызывать алерт
        db.record_source_run(run_id=f"old_{r_i}", profile_id="auto_prof", source="superjob", fetched_count=0, error_count=0)

    rep1 = run_pipeline(settings, dry_run=False, run_mode="scheduled")
    assert rep1["profiles"]["auto_prof"]["scored"] == 2
    assert rep1["profiles"]["auto_prof"]["pending_queue"] == 3
    # Компактный alert источников + 1 компактный отчёт (без старой шапки «Автоматический по таймеру»)
    assert len(tg_sent) == 2
    assert any("⚠️ <b>Отклик · проблемы источников</b>" in m and "getmatch" in m and "superjob" not in m for m in tg_sent)
    report_msgs = [m for m in tg_sent if "<b>Отклик · новые вакансии" in m]
    assert len(report_msgs) == 1
    assert " · авто" in report_msgs[0]
    assert "📋 чек-лист" in report_msgs[0]

    # Проверим сохранение флага has_apply_checklist в БД
    listed = db.list_vacancies(profile_id="auto_prof")
    assert listed["total"] == 2  # pending не мусорят в ленте оцененных вакансий
    assert all(item["has_apply_checklist"] is True for item in listed["items"])
    assert all("Начать письмо со слова АВТОМАТИКА" in item["apply_checklist"] for item in listed["items"])

    # Добавим вакансию с баллом 66 и ПУСТЫМ письмом, а затем снизим min_score профиля до 65 ->
    # на Запуске 2 (даже если площадки вернули 0 новых вакансий!) очередь pending дооценится И пустое письмо автодогенерируется!
    db.upsert_vacancy(
        {
            "profile_id": "auto_prof",
            "source": "habr",
            "external_id": "no_letter_66",
            "title": "Junior+ Python Scripter",
            "company": "ScriptCo",
            "url": "https://career.habr.com/vacancies/no_letter_66",
            "description": "Автоматизация таблиц на Python. Кодовое слово: ТАБЛИЦА.",
            "status": "scored",
            "score": 66,
            "summary": "Скрипты для таблиц",
            "cover_letter": "",
            "deep_audit_json": json.dumps({"verdict": "clean"}, ensure_ascii=False),
            "sent_to_telegram": 1,
        }
    )
    profile.scoring.min_score = 65
    profile.scoring.max_ai_per_run = 3
    profile.scoring.batch_size = 3

    p1_three = json.dumps(
        {
            "items": [
                {"item_id": "0", "score": 79, "summary": "S3", "pros": "Python", "cons": "—", "red_flags": ""},
                {"item_id": "1", "score": 77, "summary": "S4", "pros": "Python", "cons": "—", "red_flags": ""},
                {"item_id": "2", "score": 75, "summary": "S5", "pros": "Python", "cons": "—", "red_flags": ""},
            ]
        },
        ensure_ascii=False,
    )
    backfill_letter_json = json.dumps(
        {
            "has_apply_checklist": True,
            "application_requirements": ["Указать кодовое слово: ТАБЛИЦА"],
            "grounded_facts_used": ["Python"],
            "cover_letter": "ТАБЛИЦА. Автоматизирую отчёты на Python, портфолио: https://github.com/demo, связь: @demo_user",
        },
        ensure_ascii=False,
    )
    prov2 = _MockLLM(
        [
            p1_three,
            _p2_with_checklist(3),
            _p2_with_checklist(4),
            _p2_with_checklist(5),
            backfill_letter_json,
        ]
    )
    router2 = LLMRouter(providers=[prov2], retry_sleep_scale=0.0)
    monkeypatch.setattr("job_radar.pipeline.LLMRouter.from_config", lambda _c: router2)
    monkeypatch.setattr(
        "job_radar.pipeline._collect_profile_sources",
        lambda _p, _ctx, _w: [SourceFetchResult(source_name="hh", items=[])],
    )

    rep2 = run_pipeline(settings, dry_run=False, run_mode="scheduled")
    assert rep2["profiles"]["auto_prof"]["scored"] == 3
    assert rep2["profiles"]["auto_prof"]["pending_queue"] == 0
    assert rep2["profiles"]["auto_prof"]["backfilled_letters"] == 1

    backfilled = db.get_vacancy_by_url("https://career.habr.com/vacancies/no_letter_66")
    assert backfilled is not None
    assert backfilled["cover_letter"].startswith("ТАБЛИЦА.")
    assert backfilled["has_apply_checklist"] is True


def test_copilot_stops_3word_fulltext_glue_protects_adjacent_skills_and_false_comm_suspicion() -> None:
    # 1. Страховочный детектор чек-листов
    reqs = detect_explicit_apply_checklist("Внимание! Начните свой отклик со слова «ПИТОН2026».")
    assert any("ПИТОН2026" in r for r in reqs)

    # 2. Copilot отсекает 3-4 словные склейки ("FastAPI Celery Redis") и не пускает смежные навыки в stop_words_title
    resume_txt = (
        "Алексей Смирнов. Опыт ~3 года: ИТ-поддержка, сисадмин Linux, автоматизация отчётов на Python, "
        "Selenium, Pandas, Celery, Redis, Docker, FastAPI (пет-проект)."
    )
    llm_draft = json.dumps(
        {
            "id": "py_auto",
            "name": "Python / Автоматизация",
            "language": "ru",
            "bio": "Автоматизация на Python.",
            "portfolio_url": "https://github.com/alex-demo",
            "telegram_contact": "@alex_dev",
            "salary_expectation": "от 120 000 ₽",
            "honesty_rules": "Не выдумывать highload",
            "facts": {
                "confirmed_skills": ["Python", "Selenium", "Pandas", "Celery", "Redis", "Docker", "Linux"],
            },
            "queries": ["Python разработчик", "Инженер автоматизации"],
            "fulltext_queries": [
                "FastAPI Celery Redis",
                "Python Selenium Pandas Linux",
                "Python автоматизация",
                "Python Selenium",
            ],
            "stop_words_title": [
                "продажи",
                "1с",
                "senior",
                "сисадмин",
                "поддержка",
                "support",
                "helpdesk",
                "fastapi",
                "linux",
            ],
        },
        ensure_ascii=False,
    )
    prov = _MockLLM([llm_draft, json.dumps({"resume_advice": ["Ок"], "suggested_edits": []})])
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    analysis = analyze_resume_with_advice(
        router,
        resume_txt,
        custom_instructions="Без холодных звонков, продаж, 1С и голосовой техподдержки. Предпочтительно ГПХ, но можно и ТК РФ.",
    )
    ft = analysis.profile.search.fulltext_queries
    assert "FastAPI Celery Redis" not in ft
    assert "Python Selenium Pandas Linux" not in ft
    assert "Python автоматизация" in ft
    assert "Python Selenium" in ft

    sw_low = [s.lower() for s in analysis.profile.search.stop_words_title]
    assert "продажи" in sw_low
    assert "1с" in sw_low
    # Смежные навыки самого кандидата НЕ попали в стоп-слова (указана только голосовая техподдержка -> calls)
    for protected in ("сисадмин", "поддержка", "support", "helpdesk", "fastapi", "linux"):
        assert protected not in sw_low

    # 3. Анти-паранойя скорера: если модель поставила suspicious только из-за созвонов с командой и ТК РФ -> автоперевод в clean!
    p1 = json.dumps({"items": [{"item_id": "0", "score": 85, "summary": "OK", "pros": "Python", "cons": "—", "red_flags": ""}]})
    p2_false_alarm = json.dumps(
        {
            "verdict": "suspicious",
            "verdict_label": "Есть сомнения",
            "tldr": "Внутренняя автоматизация.",
            "reality_check": "Оформление по ТК РФ и еженедельные созвоны с командой и тимлидом.",
            "red_flags": ["Созвон с командой раз в неделю", "Оформление по ТК РФ"],
            "honest_fit": ["Python"],
            "questions_for_hr": [],
            "grounded_facts_used": ["Python"],
            "cover_letter": "Привет!",
        },
        ensure_ascii=False,
    )
    s_prov = _MockLLM([p1, p2_false_alarm])
    s_router = LLMRouter(providers=[s_prov], retry_sleep_scale=0.0)
    vac = Vacancy(source="hh", external_id="t1", title="Python Dev", company="ProdCo", url="https://hh.ru/1", description="Python", hydrated=True)
    outcomes = TwoPhaseScorer(router=s_router, profile=analysis.profile).score_vacancies([vac])
    assert outcomes[0].audit_verdict == "clean"
    assert outcomes[0].score == 85

    # Проверка новых полей профиля в промпте Фазы 2
    pb = PromptBuilder(analysis.profile)
    sys_p2 = pb.build_precheck_enrich_system_prompt()
    assert "https://github.com/alex-demo" in sys_p2
    assert "@alex_dev" in sys_p2
    assert "от 120 000 ₽" in sys_p2
    assert "Не выдумывать highload" in sys_p2


def test_gui_two_modes_multiprofile_endpoints_and_manual_letter_generation(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # 1. Проверяем ключевые элементы v3.0 в собранном бандле (режимный тумблер удалён)
    web_dist = Path(__file__).resolve().parent.parent / "job_radar" / "web_dist"
    bundle_js = "\n".join(p.read_text(encoding="utf-8") for p in (web_dist / "assets").glob("*.js"))
    for token in (
        "Активный профиль:",
        "Переписать",
        "Чек-лист работодателя учтён",
        "Отказ",
        "portfolio_url",
        "telegram_contact",
        "salary_expectation",
    ):
        assert token in bundle_js, f"Отсутствует элемент UI v3.0: {token}"
    assert "uiModeSimpleBtn" not in bundle_js
    assert "uiModeAdvancedBtn" not in bundle_js

    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    shutil.copyfile(src_cfg, tmp_path / "config.example.yaml")

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # Сохраняем первый профиль с новыми полями
        init_state = requests.get(f"{base}/api/state", timeout=5).json()["state"]
        init_state["api_key"] = "gem_test_key"
        init_state["profile_id"] = "python_auto"
        init_state["profile_name"] = "Python / Автоматизация"
        init_state["portfolio_url"] = "https://github.com/user1"
        init_state["telegram_contact"] = "@user1_tg"
        init_state["salary_expectation"] = "130 000 ₽"
        init_state["honesty_rules"] = "Без пафоса"
        r_s1 = requests.post(f"{base}/api/save", json=init_state, timeout=5)
        assert r_s1.status_code == 200

        # Создаём второй профиль через /api/profiles/create -> первый НЕ удаляется!
        r_c2 = requests.post(
            f"{base}/api/profiles/create",
            json={"name": "Удалённый сисадмин / Поддержка"},
            timeout=5,
        )
        assert r_c2.status_code == 200
        d_c2 = r_c2.json()
        prof_ids = [p["id"] for p in d_c2["profiles"]]
        assert "python_auto" in prof_ids
        assert len(prof_ids) == 2
        second_id = d_c2["state"]["profile_id"]

        # Выключаем активность второго профиля и переключаемся обратно на первый
        r_tog = requests.post(
            f"{base}/api/profiles/toggle",
            json={"profile_id": second_id, "enabled": False},
            timeout=5,
        )
        assert r_tog.status_code == 200
        by_id = {p["id"]: p for p in r_tog.json()["profiles"]}
        assert by_id["python_auto"]["enabled"] is True
        assert by_id[second_id]["enabled"] is False

        r_sw = requests.post(f"{base}/api/profiles/switch", json={"profile_id": "python_auto"}, timeout=5)
        assert r_sw.status_code == 200
        assert r_sw.json()["state"]["portfolio_url"] == "https://github.com/user1"

        # Проверяем ручную генерацию и перегенерацию письма через /api/vacancies/generate-letter
        db = VacancyDB(tmp_path / "vacancies.db")
        vid = db.upsert_vacancy(
            {
                "profile_id": "python_auto",
                "source": "hh",
                "external_id": "gen1",
                "title": "Python Parser Dev",
                "company": "ParseCo",
                "url": "https://hh.ru/vacancy/gen1",
                "description": "Парсинг сайтов на Python. Начните отклик со слова ПАРСЕР24.",
                "status": "scored",
                "score": 82,
                "cover_letter": "",
            }
        )

        mock_letter_prov = _MockLLM(
            [
                json.dumps(
                    {
                        "has_apply_checklist": True,
                        "application_requirements": ["Начать со слова ПАРСЕР24"],
                        "grounded_facts_used": ["Python"],
                        "cover_letter": "ПАРСЕР24. Пишу парсеры на Python, примеры: https://github.com/user1, TG: @user1_tg",
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "has_apply_checklist": True,
                        "application_requirements": ["Начать со слова ПАРСЕР24"],
                        "grounded_facts_used": ["Python"],
                        "cover_letter": "ПАРСЕР24. Обновлённый живой вариант письма (@user1_tg).",
                    },
                    ensure_ascii=False,
                ),
            ]
        )
        monkeypatch.setattr(
            "job_radar.gui_setup.LLMRouter.from_config",
            lambda _cfg: LLMRouter(providers=[mock_letter_prov], retry_sleep_scale=0.0),
        )
        monkeypatch.setattr(
            "job_radar.llm.auditor._maybe_hydrate_description",
            lambda vac, _prof, settings=None: (str(vac.get("description") or ""), False),
        )

        r_gen = requests.post(f"{base}/api/vacancies/generate-letter", json={"id": vid, "regenerate": False}, timeout=5)
        assert r_gen.status_code == 200
        d_gen = r_gen.json()
        assert d_gen["ok"] is True
        assert d_gen["has_apply_checklist"] is True
        assert d_gen["cover_letter"].startswith("ПАРСЕР24.")

        r_regen = requests.post(f"{base}/api/vacancies/generate-letter", json={"id": vid, "regenerate": True}, timeout=5)
        assert r_regen.status_code == 200
        assert "Обновлённый живой вариант" in r_regen.json()["cover_letter"]
        saved_vac = db.get_vacancy_by_id(vid)
        assert saved_vac is not None
        assert "Обновлённый живой вариант" in saved_vac["cover_letter"]
        assert saved_vac["has_apply_checklist"] is True

        # Проверяем фильтр вакансий по профилю vs общую ленту (__all__)
        db.upsert_vacancy(
            {
                "profile_id": second_id,
                "source": "habr",
                "external_id": "sys1",
                "title": "Remote Linux Admin",
                "company": "InfraCo",
                "url": "https://career.habr.com/vacancies/sys1",
                "status": "scored",
                "score": 85,
            }
        )
        v_only_p1 = requests.get(f"{base}/api/vacancies?profile_id=python_auto&min_score=0", timeout=5).json()
        v_all = requests.get(f"{base}/api/vacancies?profile_id=__all__&min_score=0", timeout=5).json()
        assert len(v_only_p1["items"]) == 1
        assert len(v_all["items"]) == 2
    finally:
        srv.shutdown()
        srv.server_close()


def test_active_profile_clean_vibe_coding_and_projects_bank(tmp_path: Path) -> None:
    import yaml

    from job_radar.config_schema import load_runtime_settings
    from job_radar.llm.auditor import clean_gap_list

    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    prof_file = profiles_dir / "demo_ai_automation.local.yaml"
    prof_payload = {
        "id": "demo_ai_automation",
        "name": "Python / AI Automation",
        "email": "candidate@example.org",
        "portfolio_url": "https://example.org/portfolio",
        "telegram_contact": "@demo_candidate",
        "whatsapp_contact": "+79990001122",
        "salary_expectation": "100 000–140 000 ₽ на руки",
        "languages": {"ru": "родной", "en": "B1 — чтение техдоки"},
        "excluded_projects_for_letters": ["InternalToolX", "Universal AI Job Radar", "Job Radar"],
        "non_target_roles": [
            "чистый системный аналитик без разработки",
            "ручной QA без автоматизации",
            "менеджер холодных продаж",
        ],
        "learning_rules": [
            {"id": "r1", "scope": "scoring", "rule_text": "Штрафовать холодные продажи"},
            {"id": "r2", "scope": "audit", "rule_text": "Проверять реальную удалёнку"},
            {"id": "r3", "scope": "letter", "rule_text": "Писать без канцелярита"},
        ],
        "bio": "Инженер автоматизации на Python и ИИ-агентах.",
        "projects_bank": (
            "1. DocFlow — разбор B2B-накладных в XML.\n"
            "2. CatalogSync v2 — очистка прайс-листов.\n"
            "3. RouteBot v2 — Telegram-бот подбора маршрутов."
        ),
        "facts": {
            "confirmed_skills": ["Python", "FastAPI", "SQLite", "Cursor", "Claude Code", "Codex", "Antigravity"],
            "projects_brief": ["DocFlow", "CatalogSync v2", "RouteBot v2"],
        },
        "sources": {"enabled": {"hh": True, "rabota": False}},
    }
    prof_file.write_text(yaml.safe_dump(prof_payload, allow_unicode=True, sort_keys=False), encoding="utf-8")

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "active_profile_id": "demo_ai_automation",
                "profile_files": ["profiles/demo_ai_automation.local.yaml"],
                "profiles": [],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    settings = load_runtime_settings(config_path=cfg_file, base_dir=tmp_path)
    active_prof = next(p for p in settings.config.profiles if p.id == "demo_ai_automation")

    assert active_prof.email == "candidate@example.org"
    assert active_prof.portfolio_url == "https://example.org/portfolio"
    assert active_prof.telegram_contact == "@demo_candidate"
    assert active_prof.whatsapp_contact == "+79990001122"
    assert active_prof.sources.enabled.get("rabota") is False
    assert "ru" in active_prof.languages and "en" in active_prof.languages
    for banned_proj in ("InternalToolX", "Universal AI Job Radar", "Job Radar"):
        assert banned_proj in active_prof.excluded_projects_for_letters
    assert len(active_prof.non_target_roles) >= 3
    assert len(active_prof.learning_rules) >= 3

    # AI-среды (Vibe Coding) присутствуют в confirmed_skills и не попадают в ложные пробелы
    skills_low = {s.lower() for s in active_prof.facts.confirmed_skills}
    for ai_tool in ("cursor", "claude code", "codex", "antigravity"):
        assert ai_tool in skills_low
    assert clean_gap_list(["Cursor", "Claude Code", "Codex", "FastAPI"], active_prof.facts.confirmed_skills) == []

    # База проектов заполнена разрешёнными кейсами и не содержит забаненный Job Radar
    bank = active_prof.projects_bank
    for proj_name in ("DocFlow", "CatalogSync v2", "RouteBot v2"):
        assert proj_name in bank
    assert "Universal AI Job Radar" not in bank


def test_phase2_full_description_tail_paragraphs_and_phase2_router(tmp_path: Path) -> None:
    from job_radar.llm.auditor import StandaloneLetterResponse, detect_explicit_apply_checklist
    from job_radar.llm.prompts import PromptBuilder, format_description_for_phase2

    # 1. До 15 000 символов текст передаётся целиком без обрезки
    medium_desc = ("Описание задач и продукта компании. " * 250) + "\nОбязательно укажи свой телеграмм в сопроводительном письме и напиши, почему тебя заинтересовала данная позиция."
    assert len(medium_desc) < 15000
    assert format_description_for_phase2(medium_desc) == medium_desc

    # 2. Свыше 15 000 символов сохраняются начало и последние 4 000 символов целиком
    tail_block = ("Детали условий стажировки.\n" * 110) + "КОДОВОЕ_СЛОВО_ФИНАЛ_99. Обязательно укажи свой телеграмм @username и ожидания по ЗП."
    assert len(tail_block) < 4000
    huge_desc = "СТАРТ_ВАКАНСИИ_НАЧАЛО. " + ("Средний блок текста. " * 900) + tail_block
    assert len(huge_desc) > 18000
    formatted_huge = format_description_for_phase2(huge_desc)
    assert len(formatted_huge) <= 15000
    assert formatted_huge.startswith("СТАРТ_ВАКАНСИИ_НАЧАЛО.")
    assert "КОДОВОЕ_СЛОВО_ФИНАЛ_99" in formatted_huge
    assert formatted_huge.endswith("ожидания по ЗП.")

    # 3. Детектор требований ловит финальную просьбу про Telegram и причину интереса
    tail_reqs = detect_explicit_apply_checklist(medium_desc)
    assert len(tail_reqs) >= 1
    assert any("телеграм" in r.lower() or "заинтересовал" in r.lower() for r in tail_reqs)

    # 4. Переносы строк \n\n не съедаются при парсинге JSON и сохранении в SQLite
    multiline_letter = (
        "Здравствуйте!\n\n"
        "Откликаюсь на позицию AI Builder — зацепил продуктовый формат.\n\n"
        "Релевантные проекты:\n"
        "- DocFlow: локальный пайплайн обработки документов.\n"
        "- RouteBot v2: подбор маршрутов с каскадом LLM.\n\n"
        "Портфолио: https://example.org/portfolio\n"
        "Telegram: @demo_candidate"
    )
    parsed = StandaloneLetterResponse.model_validate_json(
        json.dumps(
            {
                "has_apply_checklist": True,
                "application_requirements": ["Указать Telegram", "Написать, почему заинтересовала позиция"],
                "grounded_facts_used": ["DocFlow", "RouteBot v2"],
                "cover_letter": multiline_letter,
            },
            ensure_ascii=False,
        )
    )
    assert "\n\n" in parsed.cover_letter
    assert parsed.cover_letter.count("\n\n") == 3

    db = VacancyDB(tmp_path / "p2.db")
    vid = db.upsert_vacancy(
        {
            "profile_id": "p1",
            "source": "hh",
            "external_id": "m1",
            "title": "AI Builder",
            "company": "TestAI",
            "url": "https://hh.ru/vacancy/m1",
            "status": "scored",
            "score": 88,
        }
    )
    db.set_vacancy_cover_letter(
        vid,
        parsed.cover_letter,
        has_apply_checklist=parsed.has_apply_checklist,
        apply_checklist=parsed.application_requirements,
    )
    stored = db.get_vacancy_by_id(vid)
    assert stored is not None
    assert stored["cover_letter"] == multiline_letter
    assert stored["cover_letter"].count("\n\n") == 3

    # 5. Системный промпт Фазы 2 содержит few-shot и бан штампов, а user_prompt включает projects_bank
    prof = ProfileConfig(
        id="p1",
        name="Builder",
        bio="Python, FastAPI, Cursor",
        projects_bank="1. DocFlow — локальный пайплайн документов",
        portfolio_url="https://example.org/portfolio",
        telegram_contact="@demo_candidate",
    )
    pb = PromptBuilder(prof)
    sys_p2 = pb.build_enrich_system_prompt()
    assert "800–1600 символов" in sys_p2
    assert "FEW-SHOT" in sys_p2
    assert "быстро итерировать функционал" in sys_p2
    usr_p2 = pb.build_enrich_user_prompt(
        Vacancy(source="hh", external_id="1", title="AI", company="C", url="https://hh.ru/1", description=huge_desc),
        summary="S",
        pros="P",
        cons="C",
    )
    assert "DocFlow — локальный пайплайн документов" in usr_p2
    assert "КОДОВОЕ_СЛОВО_ФИНАЛ_99" in usr_p2

    # 6. Роутер Фазы 2 строго использует ТОЛЬКО gemini-3.5-flash-lite для Gemini (никаких gemini-3.5-flash)
    #    и мгновенно отключает весь провайдер Mistral до конца сессии при 402
    class _CloneableMock(BaseLLMProvider):
        def __init__(self, prov_name: str, model: str, behavior: dict[str, str | Exception], base_url: str = "") -> None:
            cfg = LLMProviderConfig(
                provider="gemini" if prov_name == "gemini" else "openai_compatible",
                provider_name=prov_name,
                model=model,
                base_url=base_url,
                rpm_limit=0,
                max_retries=3,
            )
            super().__init__(cfg, api_key="k1")
            self._behavior = behavior
            self.call_log: list[str] = behavior.setdefault("_calls", [])  # type: ignore[assignment]

        def clone_for_model(self, model: str, *, temperature: float | None = None, max_retries: int = 1) -> BaseLLMProvider | None:
            return _CloneableMock(self.config.provider_name, model, self._behavior, self.config.base_url)

        def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
            tag = f"{self.config.provider_name}:{self.config.model}"
            self.call_log.append(tag)
            act = self._behavior[tag]
            if isinstance(act, Exception):
                raise act
            return LLMCallResult(raw_text=act, model=self.config.model, provider=self.config.provider_name)

    ok_payload = json.dumps(
        {
            "has_apply_checklist": False,
            "application_requirements": [],
            "grounded_facts_used": ["DocFlow"],
            "cover_letter": "Здравствуйте!\n\nЖивое письмо.",
        },
        ensure_ascii=False,
    )
    shared_behavior: dict[str, Any] = {
        "gemini:gemini-3.5-flash-lite": RuntimeError("503 UNAVAILABLE"),
        "mistral:mistral-large-latest": RuntimeError("Error code: 402 - You need a subscription"),
        "mistral:mistral-medium-latest": RuntimeError("Error code: 402 - Should not be called"),
        "groq:llama-3.3-70b-versatile": ok_payload,
    }
    g_lite = _CloneableMock("gemini", "gemini-3.5-flash", shared_behavior)
    assert g_lite.config.model == "gemini-3.5-flash-lite"
    m_large = _CloneableMock("mistral", "mistral-large-latest", shared_behavior, "https://api.mistral.ai/v1")
    m_med = _CloneableMock("mistral", "mistral-medium-latest", shared_behavior, "https://api.mistral.ai/v1")
    q_ok = _CloneableMock("groq", "llama-3.3-70b-versatile", shared_behavior, "https://api.groq.com/openai/v1")
    base_router = LLMRouter(providers=[g_lite, m_large, m_med, q_ok], retry_sleep_scale=0.0, allow_create_sibling=True)
    p2 = base_router.for_phase2()
    assert "gemini:gemini-3.5-flash" not in [p.label for p in p2.providers]
    res_parsed, res_meta = p2.complete_structured("sys", "usr", StandaloneLetterResponse)
    assert res_meta.model == "llama-3.3-70b-versatile"
    assert "\n\n" in res_parsed.cover_letter
    # Вторая модель Mistral не вызывалась после 402 на первой модели!
    assert shared_behavior["_calls"] == [
        "gemini:gemini-3.5-flash-lite",
        "mistral:mistral-large-latest",
        "groq:llama-3.3-70b-versatile",
    ]
    # На повторном запросе в той же сессии весь провайдер Mistral мгновенно пропускается без вызова!
    shared_behavior["_calls"].clear()
    shared_behavior["gemini:gemini-3.5-flash-lite"] = ok_payload
    res_parsed_2, res_meta_2 = p2.complete_structured("sys", "usr", StandaloneLetterResponse)
    assert res_meta_2.model == "gemini-3.5-flash-lite"
    assert res_parsed_2.cover_letter.startswith("Здравствуйте!")
    assert shared_behavior["_calls"] == ["gemini:gemini-3.5-flash-lite"]


def test_widescreen_split_view_tg_hashtag_salary_and_employer_deep_audit() -> None:
    from job_radar.gui_setup import build_html_page
    from job_radar.llm.auditor import (
        PrecheckEnrichResponse,
        build_deep_audit_dict,
        normalize_cover_letter_text,
    )
    from job_radar.normalization import parse_salary_range

    # 1. Игнорирование кликбейтных хештегов (#100k, #150k, #200k) при разборе ЗП в Telegram-постах
    tg_post_with_hashtag = (
        "#вакансия #удаленка #100k #150k\n"
        "Ищем Junior Python-разработчика на автоматизацию.\n"
        "Оплата: 50 000–60 000 ₽ на руки.\n"
        "#python #200k"
    )
    sal = parse_salary_range(tg_post_with_hashtag)
    assert sal.min_amount == 50000
    assert sal.max_amount == 60000
    assert sal.currency == "RUB"
    assert sal.display == "50 000–60 000 RUB на руки"

    tg_only_hashtag = "#вакансия #удаленка #150k Ищем помощника в команду, условия на собеседовании"
    sal_empty = parse_salary_range(tg_only_hashtag)
    assert sal_empty.min_amount is None
    assert sal_empty.max_amount is None

    # 2. Защита названия Antigravity от искажения в Antigraded и анти-пафос в промптах
    fixed_letter = normalize_cover_letter_text("Разрабатываю в Cursor и Antigraded.\n\nСледующий абзац.")
    assert "Antigravity" in fixed_letter
    assert "Antigraded" not in fixed_letter

    example_yaml = Path(__file__).resolve().parent.parent / "profiles" / "example_universal.yaml"
    raw_prof_txt = example_yaml.read_text(encoding="utf-8")
    for jargon in ("66-модульный", "SSE-стриминг", "29.7 с", "FastAPI/HTMX"):
        assert jargon not in raw_prof_txt

    # 3. Расширенный ответ глубокой проверки работодателя и элементы Split-View в HTML
    parsed_emp = PrecheckEnrichResponse.model_validate(
        {
            "verdict": "clean",
            "verdict_label": "Надёжная",
            "tldr": "Удалённая Python-автоматизация в продуктовой компании",
            "employer_summary": "Продуктовая ИТ-компания с верификацией на HH и прозрачным бизнесом.",
            "employer_positives": ["Прямой работодатель", "Понятный стек Python/FastAPI"],
            "reality_check": "Обычная инженерная роль без холодных продаж.",
            "red_flags": [],
            "honest_fit": ["Python и FastAPI подтверждены проектами"],
            "questions_for_hr": ["Как устроено код-ревью?"],
            "cover_letter": "Здравствуйте!\n\nИнтересна ваша продуктовая команда.",
        }
    )
    audit_dict = build_deep_audit_dict(
        parsed_emp,
        model_tag="gemini:gemini-3.5-flash",
        manual_recheck=True,
        employer_info={"trusted": True, "accredited_it": True, "open_vacancies": 4},
    )
    assert "Продуктовая ИТ-компания" in audit_dict["employer_summary"]
    assert audit_dict["employer_positives"] == ["Прямой работодатель", "Понятный стек Python/FastAPI"]
    assert audit_dict["employer_info"]["trusted"] is True

    fresh_html = build_html_page()
    assert "<title>Отклик</title>" in fresh_html
    web_dist = Path(__file__).resolve().parent.parent / "job_radar" / "web_dist"
    bundle_js = "\n".join(p.read_text(encoding="utf-8") for p in (web_dist / "assets").glob("*.js"))
    for required_token in (
        "inbox-workspace",
        "letter-studio",
        "Обновить сведения",
        "Письмо отклика",
    ):
        assert required_token in bundle_js


def test_letter_guard_violation_detector_editor_pass_and_skill_tiers(tmp_path: Path) -> None:
    """Проверяет детектор нарушений честности, второй проход редактора, skill_tiers, real_cases и приоритет Фазы 2."""
    from job_radar.config_schema import LLMProviderConfig, ProfileConfig, SkillTiers
    from job_radar.db import VacancyDB
    from job_radar.gui_setup import build_html_page
    from job_radar.llm.letter_guard import (
        detect_cover_letter_violations,
        refine_cover_letter_with_editor,
        sanitize_honest_fit,
        vacancy_requires_human_answer,
    )
    from job_radar.llm.prompts import PromptBuilder
    from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
    from job_radar.llm.router import LLMRouter

    prof = ProfileConfig(
        id="p_honest",
        name="AI Automation",
        bio=(
            "ИТ-специалист (~3 года в региональной ИТ-инфраструктуре).\n"
            "КЛЮЧЕВЫЕ НАВЫКИ:\n"
            "- SQLite WAL, 21 Playwright E2E, 6 Vitest, React 19\n"
        ),
        skill_tiers=SkillTiers(
            hands_on_experience=[
                "~3 года в ИТ-инфраструктуре организации (Windows, Linux, разбор логов и сбоев)",
                "Постановка задач ИИ-агентам и ручная проверка багов глазами",
            ],
            ai_assisted_stack=["Python", "FastAPI", "TypeScript", "React", "Node.js", "SQLite"],
            hard_no_claims=[
                "Коммерческий опыт разработки",
                "Роль архитектора / сеньора",
                "VMware / Proxmox / MikroTik / 1С-серверы",
            ],
        ),
        projects_bank=(
            "- StudioSync (портфолийный веб-проект): веб-приложение и Telegram-бот для записи и управления расписанием.\n"
            "- Universal AI Job Radar (личный проект): локальный агрегатор вакансий с веб-панелью."
        ),
        real_cases=(
            "1. Ошибка агента #1: агент поставил обрезку описаний на 3200 символов.\n"
            "2. Ошибка агента #2: парсер зарплат в Telegram подхватывал хештег #100k вместо вилки 50–60к."
        ),
        portfolio_url="https://example.org/portfolio",
        telegram_contact="@demo_candidate",
    )

    # 1. Детектор гарантированно ловит все запрещённые роли, пафос, жаргон, опечатки и отсутствие заглушки «без ИИ»
    bad_samples = [
        ("Я выступаю как архитектор и гарант качества.", "архитектор"),
        ("Самостоятельно проектирую архитектуру и выступаю как код-ревьюер.", "код-ревьюер"),
        ("У меня сильная база и я уверенно владею TypeScript и React.", "уверенно владею"),
        ("Работаю на SQLite WAL, написал 21 Playwright E2E и Vitest.", "SQLite WAL"),
        ("Починил запрос с оконными функциями в ночном скрипте FFmpeg.", "оконными функциями"),
        ("Собираю веб-приложения со стеклом веб-приложений в Antigraded.", "со стеклом"),
        ("Имею коммерческий опыт разработки на гребне волны, знаю Python в совершенстве.", "коммерческий опыт разработки"),
        ("Собрал 66-модульный сервис на HTMX и SSE-стриминге.", "66-модульный"),
    ]
    for sample_text, label_hint in bad_samples:
        viols = detect_cover_letter_violations(sample_text, profile=prof)
        assert viols, f"Детектор обязан поймать нарушение ({label_hint}) в: {sample_text}"

    # Честное отрицание коммерческого опыта НЕ считается нарушением
    honest_disclaimer = (
        "Здравствуйте!\n\n"
        "Сразу честно обозначу: коммерческого опыта разработки с нуля у меня нет, основной опыт — ~3 года "
        "в ИТ-инфраструктуре. Веб-сервисы собираю и довожу до запуска в связке с ИИ-агентами "
        "(Cursor, Claude Code, Antigravity), проверяю руками и тестами."
    )
    assert detect_cover_letter_violations(honest_disclaimer, profile=prof) == []

    # 2. Правило «без ИИ» -> обязательна заглушка [НАПИСАТЬ ОТ РУКИ: ...]
    desc_no_ai = (
        "Расскажите про техническую тему, в которую ушли с головой. "
        "Этот ответ напишите сами, без ИИ: нам важен ваш собственный рассказ."
    )
    assert vacancy_requires_human_answer(desc_no_ai) is not None
    viols_no_placeholder = detect_cover_letter_violations(
        honest_disclaimer,
        vacancy_description=desc_no_ai,
        profile=prof,
    )
    assert any("без ИИ" in v for v in viols_no_placeholder)
    assert (
        detect_cover_letter_violations(
            f"{honest_disclaimer}\n\n[НАПИСАТЬ ОТ РУКИ: кратко опиши реальный пример по вопросу работодателя]",
            vacancy_description=desc_no_ai,
            profile=prof,
        )
        == []
    )

    # 3. Второй проход «Редактор-чистильщик» автоматически переписывает грязный черновик и логирует проход
    class _EditorMockProvider(BaseLLMProvider):
        def __init__(self) -> None:
            cfg = LLMProviderConfig(
                provider="gemini",
                provider_name="gemini",
                model="gemini-3.5-flash-lite",
                rpm_limit=0,
                max_retries=1,
            )
            super().__init__(cfg, api_key="k1")
            self.calls = 0

        def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
            self.calls += 1
            clean_body = (
                "Здравствуйте!\n\n"
                "Коммерческого опыта разработки у меня нет — ~3 года работаю в ИТ-инфраструктуре, "
                "а веб-приложения собираю в связке с ИИ-агентами (Cursor, Claude Code, Antigravity) и проверяю руками.\n\n"
                "[НАПИСАТЬ ОТ РУКИ: кратко опиши реальный пример по вопросу работодателя — без ИИ]\n\n"
                "Портфолио: https://example.org/portfolio\nTelegram: @demo_candidate"
            )
            payload = json.dumps({"cover_letter": clean_body, "changes_made": ["убрал пафос и опечатки"]}, ensure_ascii=False)
            return LLMCallResult(raw_text=payload, model="gemini-3.5-flash-lite", provider="gemini")

    ed_prov = _EditorMockProvider()
    ed_router = LLMRouter(providers=[ed_prov], retry_sleep_scale=0.0, allow_create_sibling=False)
    guard_res = refine_cover_letter_with_editor(
        "Я архитектор, уверенно владею TypeScript со стеклом веб-приложений на SQLite WAL.",
        vacancy_title="Junior Fullstack",
        vacancy_company="Robotsguild",
        vacancy_description=desc_no_ai,
        profile=prof,
        router=ed_router,
        initial_model="gemini:gemini-3.5-flash-lite",
        max_passes=2,
    )
    assert ed_prov.calls == 1
    assert guard_res.editor_passes == 1
    assert len(guard_res.initial_violations) >= 4
    assert guard_res.remaining_violations == []
    assert "[НАПИСАТЬ ОТ РУКИ:" in guard_res.cover_letter
    assert "архитектор" not in guard_res.cover_letter.lower()

    # 4. Карта честности в промпте Фазы 2 изолирует сырой жаргон из bio и правит «Честную сверку»
    pb = PromptBuilder(prof)
    p2_block = pb._format_profile_block(for_phase2_letter=True)
    assert "КАРТА ЧЕСТНОСТИ НАВЫКОВ КАНДИДАТА" in p2_block
    assert "БАНК РЕАЛЬНЫХ СЛУЧАЕВ" in p2_block
    assert "StudioSync" in p2_block
    assert "SQLite WAL" not in p2_block
    assert "Playwright E2E" not in p2_block
    assert "React 19" not in p2_block

    fixed_fit = sanitize_honest_fit(
        ["Подтверждён уверенный опыт TypeScript/React 19 и SQLite WAL", "Нет опыта с VMware ESXi"],
        prof,
    )
    assert "уверенный опыт" not in fixed_fit[0].lower()
    assert "React 19" not in fixed_fit[0]
    assert "SQLite WAL" not in fixed_fit[0]
    assert "ИИ-агентов" in fixed_fit[0]
    assert fixed_fit[1] == "Нет опыта с VMware ESXi"

    # 5. В БД сохраняется cover_letter_model, а в HTML есть редактор Карты честности
    db = VacancyDB(tmp_path / "cl_model.db")
    vid = db.upsert_vacancy(
        {
            "profile_id": "p_honest",
            "source": "hh",
            "external_id": "m_99",
            "title": "Junior Fullstack",
            "company": "Robotsguild",
            "url": "https://hh.ru/vacancy/m_99",
            "status": "scored",
            "score": 88,
            "cover_letter": "Здравствуйте!",
            "cover_letter_model": "gemini:gemini-3.5-flash-lite",
        }
    )
    stored = db.get_vacancy_by_id(vid)
    assert stored is not None
    assert stored["cover_letter_model"] == "gemini:gemini-3.5-flash-lite"
    db.set_vacancy_cover_letter(vid, "Новое письмо", cover_letter_model="gemini:gemini-3.5-flash")
    stored2 = db.get_vacancy_by_id(vid)
    assert stored2 is not None and stored2["cover_letter_model"] == "gemini:gemini-3.5-flash"

    # 6. Приоритет Фазы 2: рабочая gemini-3.5-flash-lite стоит ВЫШЕ groq:openai/gpt-oss-120b
    class _DummyCloneProv(BaseLLMProvider):
        def __init__(self, prov_name: str, model: str, base_url: str = "") -> None:
            cfg = LLMProviderConfig(
                provider="gemini" if prov_name == "gemini" else "openai_compatible",
                provider_name=prov_name,
                model=model,
                base_url=base_url,
                rpm_limit=0,
                max_retries=1,
            )
            super().__init__(cfg, api_key="k1")

        def clone_for_model(self, model: str, *, temperature: float | None = None, max_retries: int = 1) -> BaseLLMProvider | None:
            return _DummyCloneProv(self.config.provider_name, model, self.config.base_url)

        def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
            return LLMCallResult(raw_text="{}", model=self.config.model, provider=self.config.provider_name)

    r_prio = LLMRouter(
        providers=[
            _DummyCloneProv("gemini", "gemini-3.5-flash-lite"),
            _DummyCloneProv("groq", "openai/gpt-oss-120b", "https://api.groq.com/openai/v1"),
        ],
        retry_sleep_scale=0.0,
        allow_create_sibling=True,
    ).for_phase2()
    labels = [p.label for p in r_prio.providers]
    assert labels.index("gemini:gemini-3.5-flash-lite") < labels.index("groq:openai/gpt-oss-120b")

    html = build_html_page()
    assert "<title>Отклик</title>" in html



