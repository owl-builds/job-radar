"""Автотесты трёхконтурной системы самообучения v10:
- Контур 1A: локальный BM25 Few-Shot Retrieval похожих вакансий и инъекция в Фазу 1;
- Контур 1B: счётчик решений в bot_state, фоновый триггер на 5 решениях и run_auto_reflection с защитой manual;
- Контур 2: original_cover_letter, learn_from_letter_diff, letter_examples и Golden Few-Shot в Фазе 2;
- Контур 3: ingest_critique (разбор по scope, дедупликация, лимит <= 15 активных правил);
- Миграция БД v9 -> v10 без потерь и HTTP API + UI проверка.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

import requests

from job_radar.config_schema import LLMProviderConfig, ProfileConfig
from job_radar.db import SCHEMA_VERSION, VacancyDB
from job_radar.gui_setup import build_html_page, create_setup_server
from job_radar.llm.learner import (
    MAX_ACTIVE_LEARNING_RULES,
    find_similar_feedback_vacancies,
    ingest_critique,
    learn_from_letter_diff,
    run_auto_reflection,
)
from job_radar.llm.prompts import PromptBuilder
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.sources.base import Vacancy


class _QueueStubProvider(BaseLLMProvider):
    """Детерминированный мок LLM-провайдера, записывающий все вызовы."""

    def __init__(self, responses: list[str], model: str = "stub-v10") -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model=model, rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test-key")
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls.append((system_prompt, user_prompt))
        idx = min(len(self.calls) - 1, len(self._responses) - 1)
        return LLMCallResult(raw_text=self._responses[idx], model=self.config.model, provider="mock")


def test_migration_v9_to_v10_preserves_data_and_backfills_original_letter(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v9.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE vacancies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id TEXT NOT NULL DEFAULT 'default',
                source TEXT NOT NULL,
                external_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                norm_title TEXT NOT NULL DEFAULT '',
                norm_company TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL,
                company TEXT NOT NULL,
                salary TEXT DEFAULT '',
                salary_min_norm INTEGER DEFAULT NULL,
                salary_max_norm INTEGER DEFAULT NULL,
                salary_currency TEXT DEFAULT '',
                location TEXT DEFAULT '',
                url TEXT NOT NULL,
                published_at TEXT DEFAULT '',
                description TEXT DEFAULT '',
                contacts TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'scored',
                ai_attempts INTEGER NOT NULL DEFAULT 0,
                ai_error_msg TEXT DEFAULT '',
                llm_model TEXT DEFAULT '',
                score INTEGER DEFAULT 0,
                summary TEXT DEFAULT '',
                pros TEXT DEFAULT '',
                cons TEXT DEFAULT '',
                red_flags TEXT DEFAULT '',
                ats_gaps TEXT DEFAULT '',
                cover_letter TEXT DEFAULT '',
                cover_letter_model TEXT NOT NULL DEFAULT '',
                sent_to_telegram INTEGER DEFAULT 0,
                exported_to_sheets INTEGER DEFAULT 0,
                user_stage TEXT NOT NULL DEFAULT 'new',
                user_status TEXT NOT NULL DEFAULT 'new',
                user_feedback INTEGER DEFAULT 0,
                feedback_reason TEXT NOT NULL DEFAULT '',
                dialog_log TEXT NOT NULL DEFAULT '',
                user_notes TEXT DEFAULT '',
                applied_at TEXT DEFAULT NULL,
                follow_up_at TEXT DEFAULT '',
                interview_prep TEXT DEFAULT '',
                deep_audit_json TEXT NOT NULL DEFAULT '',
                has_apply_checklist INTEGER NOT NULL DEFAULT 0,
                apply_checklist_json TEXT NOT NULL DEFAULT '',
                letter_warnings_json TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(profile_id, source, external_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE learning_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id TEXT NOT NULL DEFAULT 'default',
                scope TEXT NOT NULL DEFAULT 'all',
                rule_text TEXT NOT NULL,
                source_vacancy_id INTEGER DEFAULT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO vacancies (
                profile_id, source, external_id, fingerprint, title, company, url,
                score, cover_letter, user_status, created_at, updated_at
            ) VALUES (
                'p_v9', 'hh', '9001', 'fp9001', 'Python Automation', 'DataFlow',
                'https://hh.ru/vacancy/9001', 83, 'Исходный черновик бота из v9',
                'applied', '2026-12-10T10:00:00', '2026-12-10T10:00:00'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO learning_rules (profile_id, scope, rule_text, enabled, created_at)
            VALUES ('p_v9', 'scoring', 'Ручное правило из v9', 1, '2026-12-10T10:00:00')
            """
        )
        conn.execute("PRAGMA user_version = 9")

    # Двойной вызов проверяет идемпотентность миграции v9 -> v10
    db = VacancyDB(db_path)
    db = VacancyDB(db_path)

    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 11
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "letter_examples" in tables
        v_cols = {r[1] for r in conn.execute("PRAGMA table_info(vacancies)").fetchall()}
        assert "original_cover_letter" in v_cols
        lr_cols = {r[1] for r in conn.execute("PRAGMA table_info(learning_rules)").fetchall()}
        assert "origin" in lr_cols
        assert "updated_at" in lr_cols

    vac = db.get_vacancy_by_url("https://hh.ru/vacancy/9001")
    assert vac is not None
    assert vac["score"] == 83
    assert vac["user_status"] == "applied"
    assert vac["cover_letter"] == "Исходный черновик бота из v9"
    assert vac["original_cover_letter"] == "Исходный черновик бота из v9"

    rules = db.list_learning_rules("p_v9")
    assert len(rules) == 1
    assert rules[0]["origin"] == "manual"
    assert rules[0]["updated_at"] == "2026-12-10T10:00:00"


def test_few_shot_retrieval_and_phase1_prompt_injection(tmp_path: Path) -> None:
    db = VacancyDB(tmp_path / "radar.db")
    pid = "ai_track"

    # Наполняем базу оценёнными вакансиями с разными решениями пользователя
    v_pos = db.upsert_vacancy(
        {
            "profile_id": pid,
            "source": "hh",
            "external_id": "1",
            "title": "Python разработчик парсеров и автоматизации",
            "company": "ParseTech",
            "url": "https://hh.ru/1",
            "score": 84,
            "summary": "Сборка парсеров на Python, Playwright, Telegram-ботов и обработка таблиц",
            "description": "Разработка парсеров на Python, Playwright, интеграция API и Telegram-ботов.",
        }
    )
    db.update_user_feedback(v_pos, "applied", feedback_reason="Отличный стек по автоматизации")

    v_neg = db.upsert_vacancy(
        {
            "profile_id": pid,
            "source": "hh",
            "external_id": "2",
            "title": "Fullstack системный аналитик (AI-native)",
            "company": "SpecSoft",
            "url": "https://hh.ru/2",
            "score": 86,
            "summary": "Написание ТЗ, спецификаций, Acceptance Criteria, английский C1",
            "description": "Сбор требований, системный анализ, написание ТЗ и спецификаций без разработки кода.",
        }
    )
    db.update_user_feedback(v_neg, "irrelevant", feedback_reason="Чистый аналитик без сборки + нужен C1")

    v_unrelated = db.upsert_vacancy(
        {
            "profile_id": pid,
            "source": "hh",
            "external_id": "3",
            "title": "Бухгалтер расчётного стола 1С",
            "company": "ФинТорг",
            "url": "https://hh.ru/3",
            "score": 15,
            "summary": "Первичка, расчёт зарплаты в 1С ЗУП",
            "description": "Ведение бухгалтерского и налогового учёта в 1С Предприятие.",
        }
    )
    db.update_user_feedback(v_unrelated, "rejected", feedback_reason="Совсем мимо")

    decided = db.get_decided_vacancies(pid)
    assert len(decided) == 3

    target_vac = Vacancy(
        source="habr",
        external_id="99",
        title="Python инженер автоматизации и AI-ботов",
        company="AutoBot Lab",
        url="https://career.habr.com/99",
        description="Нужен специалист по сборке парсеров на Python, Playwright, работе с API и проверке ТЗ.",
    )
    similar = find_similar_feedback_vacancies(target_vac, decided, top_k=3)
    assert 1 <= len(similar) <= 3
    titles = [s["title"] for s in similar]
    assert "Python разработчик парсеров и автоматизации" in titles
    assert "Бухгалтер расчётного стола 1С" not in titles

    # Проверяем инъекцию прецедентов в промпт Фазы 1
    profile = ProfileConfig(id=pid, name="AI Builder")
    pb = PromptBuilder(profile, decided_vacancies=decided)
    p1_user_prompt = pb.build_batch_scoring_user_prompt([("0", target_vac)])
    assert "ЛОКАЛЬНЫЙ ПОИСК ПОХОЖИХ ПРЕЦЕДЕНТОВ ИЗ ИСТОРИИ РЕШЕНИЙ КАНДИДАТА" in p1_user_prompt
    assert "ParseTech" in p1_user_prompt
    assert "Откликнулся" in p1_user_prompt


def test_learn_from_letter_diff_saves_golden_example_dedups_rules_and_injects_phase2(tmp_path: Path) -> None:
    db = VacancyDB(tmp_path / "letter_learn.db")
    profile = ProfileConfig(id="p_let", name="Builder", email="user@example.com")

    vid = db.upsert_vacancy(
        {
            "profile_id": "p_let",
            "source": "hh",
            "external_id": "501",
            "title": "Junior AI Product Builder",
            "company": "ProductCraft",
            "url": "https://hh.ru/501",
            "score": 82,
            "description": "Собирать рабочие прототипы, ботов на Python и проверять сценарии руками.",
            "cover_letter": "Здравствуйте! Я уверенно владею TypeScript и готов усилить вашу команду.",
        }
    )
    # Убеждаемся, что при первичной записи зафиксирован original_cover_letter
    initial_row = db.get_vacancy_by_id(vid)
    assert initial_row is not None
    assert initial_row["original_cover_letter"] == "Здравствуйте! Я уверенно владею TypeScript и готов усилить вашу команду."

    # Первая правка пользователем НЕ должна затереть original_cover_letter
    db.set_vacancy_cover_letter(vid, "Промежуточная ручная правка пользователя", is_bot_draft=False)
    after_edit = db.get_vacancy_by_id(vid)
    assert after_edit is not None
    assert after_edit["original_cover_letter"] == "Здравствуйте! Я уверенно владею TypeScript и готов усилить вашу команду."

    llm_resp = json.dumps(
        {
            "summary": "Не писать «уверенно владею» про стек с ИИ-агентами и перечислять проекты предметным списком.",
            "operations": [
                {
                    "action": "add",
                    "scope": "letter",
                    "rule_text": "В письмах не писать «уверенно владею» рядом со стеком через ИИ-агентов, подавать через решённые задачи.",
                }
            ],
        },
        ensure_ascii=False,
    )
    stub = _QueueStubProvider([llm_resp, llm_resp])
    router = LLMRouter([stub])

    golden_v1 = (
        "Здравствуйте!\n\n"
        "Откликаюсь на роль AI Product Builder: собираю прикладные сервисы и ботов в связке с ИИ-агентами, "
        "проверяю логику глазами и довожу до стабильного запуска.\n\n"
        "— PriceCleaner (портфолийный проект): очистка прайсов в валидный XML.\n\n"
        "Email: user@example.com"
    )
    res1 = learn_from_letter_diff(
        db,
        profile,
        router,
        vacancy=after_edit,
        golden_letter=golden_v1,
    )
    assert res1["saved_example_id"] > 0
    assert "уверенно владею" in res1["learned_summary"]
    assert len(res1["rules_added"]) == 1
    assert res1["rules_added"][0]["origin"] == "letter_diff"

    # Повторное обучение на этой же вакансии обновляет тот же letter_example (без плодящихся записей) и не дублирует правило
    golden_v2 = golden_v1 + "\nTelegram: @builder_test"
    res2 = learn_from_letter_diff(
        db,
        profile,
        router,
        vacancy=db.get_vacancy_by_id(vid) or after_edit,
        golden_letter=golden_v2,
    )
    assert res2["saved_example_id"] == res1["saved_example_id"]
    examples = db.list_letter_examples("p_let")
    assert len(examples) == 1
    assert examples[0]["original_draft"] == "Здравствуйте! Я уверенно владею TypeScript и готов усилить вашу команду."
    assert "@builder_test" in examples[0]["golden_letter"]

    active_rules = db.list_learning_rules("p_let", enabled_only=True)
    assert len(active_rules) == 1  # Дубль не создался!

    # Проверяем инъекцию сохранённого эталона в промпт Фазы 2
    pb = PromptBuilder(profile, learning_rules=active_rules, letter_examples=examples)
    target_v = Vacancy(
        source="hh",
        external_id="502",
        title="AI Automation Builder",
        company="NextGen",
        url="https://hh.ru/502",
        description="Сборка внутренних ботов и прототипов на Python.",
    )
    enrich_user_prompt = pb.build_enrich_user_prompt(target_v, "Сборка ботов", "Python", "—")
    assert "ЭТАЛОННЫЕ ПРИМЕРЫ ЖИВОГО СТИЛЯ И ЧЕСТНОЙ ПОДАЧИ ПОЛЬЗОВАТЕЛЯ" in enrich_user_prompt
    assert "PriceCleaner" in enrich_user_prompt

    standalone_user_prompt = pb.build_standalone_letter_user_prompt(target_v.to_dict(), target_v.description)
    assert "ЭТАЛОННЫЕ ПРИМЕРЫ ЖИВОГО СТИЛЯ И ЧЕСТНОЙ ПОДАЧИ ПОЛЬЗОВАТЕЛЯ" in standalone_user_prompt


def test_ingest_critique_scopes_dedup_and_15_rules_cap(tmp_path: Path) -> None:
    db = VacancyDB(tmp_path / "critique.db")
    pid = "p_crit"
    profile = ProfileConfig(id=pid, name="Critique Test")

    # Создаём 3 ручных правила и 12 авто-правил (итого 15 активных)
    manual_rule = db.add_learning_rule(
        pid,
        "Никогда не выдумывать email и телефон кандидата в письмах",
        scope="letter",
        origin="manual",
    )
    db.add_learning_rule(
        pid,
        "Ручное правило скоринга: жёстко резать холодные продажи и обзвон",
        scope="scoring",
        origin="manual",
    )
    for idx in range(13):
        db.add_learning_rule(
            pid,
            f"Старое автоматическое правило номер {idx + 1} про оформление отчётов и фильтров",
            scope="audit",
            origin="auto_reflection",
        )
    assert len(db.list_learning_rules(pid, enabled_only=True)) == 15

    # Наставник присылает многострочный разбор с 3 пунктами + попытка отключить ручное правило
    critique_llm_json = json.dumps(
        {
            "summary": "Усвоены 2 новых правила по скорингу и аудиту, уточнено правило писем.",
            "operations": [
                {
                    "action": "disable",
                    "rule_id": manual_rule["id"],
                    "scope": "letter",
                    "rule_text": "",
                },
                {
                    "action": "add",
                    "scope": "scoring",
                    "rule_text": "Снижать оценку на 20 баллов чистому системному аналитику без написания кода и сборки.",
                },
                {
                    "action": "add",
                    "scope": "audit",
                    "rule_text": "В блоке рисков указывать только требования, буквально присутствующие в тексте вакансии.",
                },
            ],
        },
        ensure_ascii=False,
    )
    stub = _QueueStubProvider([critique_llm_json])
    router = LLMRouter([stub])

    res = ingest_critique(
        db,
        profile,
        router,
        critique_text=(
            "1. Оценка завышена: это чистый системный аналитик без сборки кода.\n"
            "2. В рисках выдуманы архитектурные паттерны, которых нет в описании.\n"
        ),
    )
    active = res["active_rules"]
    assert len(active) <= MAX_ACTIVE_LEARNING_RULES == 15

    # Уникальное ручное правило обязано остаться включённым (защита origin='manual')!
    active_ids = {int(r["id"]) for r in active}
    assert int(manual_rule["id"]) in active_ids

    # Новые правила с origin='mentor_critique' добавлены с правильными scope
    crit_rules = [r for r in active if r["origin"] == "mentor_critique"]
    assert len(crit_rules) == 2
    assert {r["scope"] for r in crit_rules} == {"scoring", "audit"}


def test_auto_reflection_trigger_on_5_decisions_and_api_routes(tmp_path: Path) -> None:
    # 1. Прямая проверка run_auto_reflection + счётчика в bot_state
    db_direct = VacancyDB(tmp_path / "reflect_direct.db")
    prof_direct = ProfileConfig(id="p_ref", name="Reflector")
    manual_keep = db_direct.add_learning_rule(
        "p_ref",
        "Строгое ручное правило пользователя: без командировок и релокации",
        scope="all",
        origin="manual",
    )

    statuses = ["applied", "irrelevant", "rejected", "interview", "offer"]
    for i, st in enumerate(statuses, start=1):
        vid = db_direct.upsert_vacancy(
            {
                "profile_id": "p_ref",
                "source": "hh",
                "external_id": f"r_{i}",
                "title": f"Vacancy {i}",
                "company": f"Comp {i}",
                "url": f"https://hh.ru/r_{i}",
                "score": 75,
                "summary": "Тестовая вакансия для авто-рефлексии",
            }
        )
        db_direct.update_user_feedback(vid, st, feedback_reason=f"Причина {i}")

    assert db_direct.get_unreflected_feedback_count("p_ref") == 5

    reflect_json = json.dumps(
        {
            "summary": "Кандидат стабильно отсекает роли с ручным тестированием без Python.",
            "operations": [
                {
                    "action": "disable",
                    "rule_id": manual_keep["id"],
                    "scope": "all",
                    "rule_text": "",
                },
                {
                    "action": "add",
                    "scope": "scoring",
                    "rule_text": "Отсекать вакансии ручного QA без автоматизации на Python.",
                },
            ],
        },
        ensure_ascii=False,
    )
    stub_ref = _QueueStubProvider([reflect_json])
    ref_res = run_auto_reflection(db_direct, prof_direct, LLMRouter([stub_ref]))
    assert ref_res["ok"] is True
    assert db_direct.get_unreflected_feedback_count("p_ref") == 0
    active_ref = db_direct.list_learning_rules("p_ref", enabled_only=True)
    assert any(int(r["id"]) == int(manual_keep["id"]) for r in active_ref)
    assert any(r["origin"] == "auto_reflection" for r in active_ref)

    # 2. Проверка HTTP эндпоинтов v10 и UI-маркеров
    srv_dir = tmp_path / "srv_ws"
    srv_dir.mkdir(parents=True, exist_ok=True)
    srv = create_setup_server(srv_dir, port=0)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        requests.post(
            f"{base}/api/save",
            json={
                "provider_label": "Google Gemini (бесплатно)",
                "api_key": "",
                "model": "gemini-3.5-flash-lite",
                "profile_id": "p_http",
                "profile_name": "HTTP Profile",
                "email": "http@example.com",
                "queries": ["Python"],
            },
            timeout=5,
        )
        srv_db = VacancyDB(srv_dir / "vacancies.db")
        vid_http = srv_db.upsert_vacancy(
            {
                "profile_id": "p_http",
                "source": "hh",
                "external_id": "h1",
                "title": "Python AI Engineer",
                "company": "HttpCorp",
                "url": "https://hh.ru/h1",
                "score": 88,
                "cover_letter": "Старый черновик от бота.",
            }
        )

        # Обучение на эталонном письме через HTTP (работает даже без живого LLM-ключа — сохраняет эталон)
        r_learn = requests.post(
            f"{base}/api/vacancies/learn-from-letter",
            json={
                "vacancy_id": vid_http,
                "golden_letter": "Здравствуйте! Живое эталонное письмо пользователя с честным опытом и контактами: http@example.com",
            },
            timeout=5,
        )
        assert r_learn.status_code == 200
        d_learn = r_learn.json()
        assert d_learn["ok"] is True
        assert d_learn["saved_example_id"] > 0
        assert len(d_learn["letter_examples"]) == 1
        assert d_learn["vacancy"]["original_cover_letter"] == "Старый черновик от бота."

        # Проверяем, что /api/state отдаёт letter_examples и счётчик рефлексии
        r_state = requests.get(f"{base}/api/state?profile_id=p_http", timeout=5)
        assert r_state.status_code == 200
        d_state = r_state.json()
        assert len(d_state["letter_examples"]) == 1
        assert d_state["unreflected_feedback_count"] == 0

        # Удаление эталонного письма через HTTP
        r_del_ex = requests.post(
            f"{base}/api/letter-examples/delete",
            json={"id": d_learn["saved_example_id"], "profile_id": "p_http"},
            timeout=5,
        )
        assert r_del_ex.status_code == 200
        assert r_del_ex.json()["letter_examples"] == []

        # Проверка инкремента счётчика рефлексии при кликах по статусам в /api/vacancies/feedback
        r_fb = requests.post(
            f"{base}/api/vacancies/feedback",
            json={"id": vid_http, "user_status": "applied"},
            timeout=5,
        )
        assert r_fb.status_code == 200
        assert r_fb.json()["unreflected_feedback_count"] == 1
    finally:
        srv.shutdown()
        srv.server_close()
        time.sleep(0.05)

    # 3. Проверяем наличие ключевых элементов самообучения v3.0 в собранном бандле web_dist
    web_dist = Path(__file__).resolve().parent.parent / "job_radar" / "web_dist"
    bundle_text = build_html_page() + "\n".join(
        p.read_text(encoding="utf-8") for p in (web_dist / "assets").glob("*.js")
    )
    for ui_marker in (
        "Осмыслить историю",
        "Подскажите ИИ, что учесть на будущее",
        "Запомнить правило",
        "Запомнить мой стиль",
        "Эталонные письма вашего стиля",
        "/api/vacancies/learn-from-letter",
        "/api/learning-rules/ingest-critique",
    ):
        assert ui_marker in bundle_text, f"Не найден UI-элемент самообучения v3.0: {ui_marker}"
