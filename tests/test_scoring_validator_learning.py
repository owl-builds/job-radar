"""Автотесты валидатора писем, штрафов скоринга, правил самообучения (learning_rules) и миграции БД v9."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

import requests

from job_radar.config_schema import (
    LearningRuleConfig,
    LLMProviderConfig,
    ProfileConfig,
    ScoringConfig,
)
from job_radar.db import SCHEMA_VERSION, VacancyDB
from job_radar.gui_setup import build_html_page, create_setup_server, load_gui_state
from job_radar.llm.copilot import extract_contacts_from_resume
from job_radar.llm.letter_guard import (
    detect_cover_letter_violations,
    refine_cover_letter_with_editor,
    validate_and_fix_cover_letter,
)
from job_radar.llm.prompts import PromptBuilder
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.llm.scorer import TwoPhaseScorer, compute_calibrated_score
from job_radar.sources.base import Vacancy


class _SeqStubProvider(BaseLLMProvider):
    def __init__(self, responses: list[str], model: str = "stub-v9") -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model=model, rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test-key")
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls.append((system_prompt, user_prompt))
        return LLMCallResult(raw_text=self._responses.pop(0), model=self.config.model, provider="mock")


def test_universal_defaults_have_no_personal_data_and_extract_contacts_from_resume() -> None:
    default_prof = ProfileConfig()
    assert default_prof.email == ""
    assert default_prof.whatsapp_contact == ""
    assert default_prof.telegram_contact == ""
    assert default_prof.portfolio_url == ""
    assert default_prof.languages == {}
    assert default_prof.excluded_projects_for_letters == []
    assert default_prof.non_target_roles == []
    assert default_prof.learning_rules == []

    # В универсальном модуле prompts.py не захардкожены личные контакты или забаненный Job Radar
    import re

    prompts_src = (Path(__file__).resolve().parent.parent / "job_radar" / "llm" / "prompts.py").read_text(encoding="utf-8")
    assert "Universal AI Job Radar" not in prompts_src
    assert re.search(r"\+79\d{9}", prompts_src) is None
    assert re.search(r"[a-z0-9._%+-]+@gmail\.com", prompts_src, re.IGNORECASE) is None

    # Детерминированное извлечение контактов строго из текста резюме
    sample_resume = (
        "Иван Петров\n"
        "Контакты: +7 (999) 123-45-67 · Telegram: @ivan_dev · ivan.petrov@example.org\n"
        "Опыт: Python, FastAPI."
    )
    contacts = extract_contacts_from_resume(sample_resume)
    assert contacts["email"] == "ivan.petrov@example.org"
    assert contacts["telegram_contact"] == "@ivan_dev"
    assert contacts["whatsapp_contact"] == "+79991234567"

    # Если в резюме нет контактов — возвращаются пустые строки, ничего не придумывается
    empty_contacts = extract_contacts_from_resume("Опыт разработки на Python 2 года.")
    assert empty_contacts == {"email": "", "telegram_contact": "", "whatsapp_contact": ""}


def test_letter_post_validator_fixes_cyrillic_and_fake_email_and_placeholders() -> None:
    prof_with_email = ProfileConfig(
        id="p_email",
        name="Builder",
        email="real.user@example.com",
        excluded_projects_for_letters=["InternalToolX", "Universal AI Job Radar", "Job Radar"],
        languages={"ru": "родной", "en": "B1 — чтение техдоки с переводчиком и ИИ"},
    )

    # 1. Кириллический выдуманный email -> автозамена на profile.email + предупреждение
    dirty_letter = (
        "Здравствуйте!\n\n"
        "Собрал проекты CatalogSync v2 и Universal AI Job Radar.\n\n"
        "Мои контакты: почта ivan.petrоv.dev@example.ru, Telegram: @demo_tg"
    )
    fixed, warnings = validate_and_fix_cover_letter(
        dirty_letter,
        profile=prof_with_email,
        vacancy_description="В отклике просьба указывать электронную почту!",
    )
    assert "ivan.petrоv.dev@example.ru" not in fixed
    assert "real.user@example.com" in fixed
    assert "Universal AI Job Radar" not in fixed
    assert any("email" in w.lower() for w in warnings)
    assert any("запрещённого проекта" in w.lower() for w in warnings)

    # 2. Если email в профиле пуст -> любой левый email заменяется на [УКАЗАТЬ_EMAIL] + предупреждение
    prof_no_email = ProfileConfig(id="p_no_email", name="Builder", email="")
    fixed_no_email, warn_no_email = validate_and_fix_cover_letter(
        "Здравствуйте!\n\nПишите на fake.person@yandex.ru.",
        profile=prof_no_email,
        vacancy_description="В отклике укажите вашу электронную почту.",
    )
    assert "fake.person@yandex.ru" not in fixed_no_email
    assert "[УКАЗАТЬ_EMAIL]" in fixed_no_email
    assert any("[УКАЗАТЬ_EMAIL]" in w for w in warn_no_email)

    # 3. Если email пуст в профиле и модель вообще забыла вставить email при требовании вакансии -> добавляется [УКАЗАТЬ_EMAIL]
    fixed_missing, warn_missing = validate_and_fix_cover_letter(
        "Здравствуйте!\n\nИнтересна ваша вакансия.",
        profile=prof_no_email,
        vacancy_description="В отклике обязательно укажите электронную почту.",
    )
    assert "[УКАЗАТЬ_EMAIL]" in fixed_missing
    assert any("[УКАЗАТЬ_EMAIL]" in w for w in warn_missing)

    # 4. Завышение уровня английского и ручная заглушка [НАПИСАТЬ ОТ РУКИ: ...] фиксируются в letter_warnings
    overclaim_letter = (
        "Здравствуйте!\n\n"
        "Свободно читаю техническую документацию на английском без переводчика.\n\n"
        "[НАПИСАТЬ ОТ РУКИ: расскажи о своём пет-проекте]"
    )
    _, warn_overclaim = validate_and_fix_cover_letter(
        overclaim_letter,
        profile=prof_with_email,
    )
    assert any("английского" in w.lower() for w in warn_overclaim)
    assert any("НАПИСАТЬ ОТ РУКИ" in w for w in warn_overclaim)


def test_letter_guard_retries_on_banned_project_leak_and_cleans_on_fallback() -> None:
    prof = ProfileConfig(
        id="p_ban",
        name="Builder",
        email="builder@example.com",
        projects_bank="1. CatalogSync v2 — очистка прайсов в XML.\n2. InternalToolX — внутренний инструмент.",
        excluded_projects_for_letters=["InternalToolX", "Universal AI Job Radar", "Job Radar"],
    )

    # 1. При утечке InternalToolX / Universal AI Job Radar детектор срабатывает и запускает 1 авто-повтор редактора
    leaked_draft = (
        "Здравствуйте!\n\n"
        "В портфолио собрал CatalogSync v2, InternalToolX и Universal AI Job Radar.\n\n"
        "Email: wrong@mail.ru"
    )
    viols = detect_cover_letter_violations(leaked_draft, profile=prof)
    assert any("InternalToolX" in v for v in viols)
    assert any("Universal AI Job Radar" in v for v in viols)
    assert any("wrong@mail.ru" in v for v in viols)

    clean_rewrite = json.dumps(
        {
            "cover_letter": (
                "Здравствуйте!\n\n"
                "Из релевантного собрал портфолийный проект CatalogSync v2 — сервис очистки грязных прайсов.\n\n"
                "Email: builder@example.com"
            ),
            "changes_made": ["убрал InternalToolX и Universal AI Job Radar, исправил email"],
        },
        ensure_ascii=False,
    )
    prov = _SeqStubProvider([clean_rewrite])
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0, allow_create_sibling=False)
    res = refine_cover_letter_with_editor(
        leaked_draft,
        vacancy_title="Python Automation",
        vacancy_company="TestCo",
        vacancy_description="Укажите email в отклике.",
        profile=prof,
        router=router,
        initial_model="mock:stub",
        max_passes=2,
    )
    assert len(prov.calls) == 1
    assert res.editor_passes == 1
    assert "InternalToolX" not in res.cover_letter
    assert "Universal AI Job Radar" not in res.cover_letter
    assert "builder@example.com" in res.cover_letter
    assert res.remaining_violations == []
    assert res.letter_warnings == []

    # 2. Если LLM-редактор всё равно оставил banned project -> фолбэк вычищает и ставит warning
    still_dirty_rewrite = json.dumps(
        {
            "cover_letter": "Здравствуйте!\n\nРаботал над CatalogSync v2 и InternalToolX.\n\nEmail: builder@example.com",
            "changes_made": [],
        },
        ensure_ascii=False,
    )
    prov_stubborn = _SeqStubProvider([still_dirty_rewrite, still_dirty_rewrite])
    router_stubborn = LLMRouter(providers=[prov_stubborn], retry_sleep_scale=0.0, allow_create_sibling=False)
    res_fb = refine_cover_letter_with_editor(
        "Здравствуйте!\n\nДелал InternalToolX.",
        vacancy_title="Python",
        vacancy_company="Co",
        vacancy_description="",
        profile=prof,
        router=router_stubborn,
        max_passes=1,
    )
    assert "InternalToolX" not in res_fb.cover_letter
    assert any("InternalToolX" in w for w in res_fb.letter_warnings)


def test_learning_rules_crud_sync_and_prompt_injection(tmp_path: Path) -> None:
    db = VacancyDB(tmp_path / "learn.db")

    # CRUD + дедупликация
    r1 = db.add_learning_rule("track_a", "Не давать 80+ чистому системному аналитику", scope="scoring")
    r1_dup = db.add_learning_rule("track_a", "не давать 80+ чистому системному аналитику", scope="scoring")
    assert r1["id"] == r1_dup["id"]

    r2 = db.add_learning_rule("track_a", "В письмах всегда ставить реальный email", scope="letter")
    r3 = db.add_learning_rule("track_a", "Штрафовать за обязательный C1 английский", scope="all")
    r_disabled = db.add_learning_rule("track_a", "Отключённое правило", scope="all", enabled=False)

    assert len(db.list_learning_rules("track_a")) == 4
    scoring_rules = db.list_learning_rules("track_a", scope="scoring", enabled_only=True)
    assert {r["id"] for r in scoring_rules} == {r1["id"], r3["id"]}
    letter_rules = db.list_learning_rules("track_a", scope="letter", enabled_only=True)
    assert {r["id"] for r in letter_rules} == {r2["id"], r3["id"]}

    # Update + toggle + delete
    updated = db.update_learning_rule(r_disabled["id"], rule_text="Включённое правило", scope="audit", enabled=True)
    assert updated is not None
    assert updated["enabled"] is True
    assert updated["scope"] == "audit"
    assert db.delete_learning_rule(r_disabled["id"]) is True
    assert len(db.list_learning_rules("track_a")) == 3

    # Инъекция в промпты Фазы 1 (scoring), Аудитора/Фазы 2 (all) и Писем (letter) + кап лимита 20
    prof = ProfileConfig(
        id="track_a",
        name="Automation",
        email="user@example.com",
        languages={"ru": "родной", "en": "B1 — чтение техдоки с переводчиком"},
        excluded_projects_for_letters=["SecretTool"],
        non_target_roles=["чистый системный аналитик без разработки"],
        projects_bank="1. CleanApp — веб-сервис.\n\n2. SecretTool — внутренний проект.",
        learning_rules=[
            LearningRuleConfig(scope="scoring", rule_text="YAML-правило скоринга"),
        ],
    )
    active_rules = db.list_learning_rules("track_a", enabled_only=True, limit=20)
    pb = PromptBuilder(prof, learning_rules=active_rules)

    p1_sys = pb.build_batch_scoring_system_prompt()
    assert "Не давать 80+ чистому системному аналитику" in p1_sys
    assert "Штрафовать за обязательный C1 английский" in p1_sys
    assert "В письмах всегда ставить реальный email" not in p1_sys  # scope=letter не засоряет скоринг

    p2_sys = pb.build_precheck_enrich_system_prompt()
    assert "Штрафовать за обязательный C1 английский" in p2_sys
    assert "В письмах всегда ставить реальный email" in p2_sys
    assert "user@example.com" in p2_sys
    assert "SecretTool" in p2_sys

    p2_profile_blk = pb._format_profile_block(for_phase2_letter=True)
    assert "CleanApp" in p2_profile_blk
    assert "SecretTool — внутренний проект" not in p2_profile_blk  # вычищен из projects_bank для письма

    letter_sys = pb.build_standalone_letter_system_prompt()
    assert "В письмах всегда ставить реальный email" in letter_sys
    assert "Не давать 80+ чистому системному аналитику" not in letter_sys  # scope=scoring не засоряет письмо


def test_scorer_applies_language_and_non_target_role_penalties_and_saves_warnings() -> None:
    # Детерминированная калибровка с штрафами
    assert compute_calibrated_score(88, {"stack_tasks": 22, "experience_level": 23, "conditions_fit": 25, "company_clarity": 24}, ["свободный английский"], language_gap_penalty=15) == 73
    assert compute_calibrated_score(88, {"stack_tasks": 14, "experience_level": 20, "conditions_fit": 25, "company_clarity": 22}, ["свободный английский"], language_gap_penalty=15, non_target_role_penalty=15) == 51

    prof = ProfileConfig(
        id="p_pen",
        name="Automation Builder",
        email="user@example.com",
        languages={"ru": "родной", "en": "B1 — чтение техдоки с переводчиком, не свободный"},
        excluded_projects_for_letters=["Universal AI Job Radar"],
        non_target_roles=["чистый системный аналитик без сборки"],
        scoring=ScoringConfig(min_score=60, batch_size=2, generate_cover_letter=True),
    )
    vac = Vacancy(
        source="hh",
        external_id="139165170",
        title="Fullstack аналитик",
        company="Everys",
        url="https://hh.ru/vacancy/139165170",
        description=(
            "Требования: базовое техническое понимание клиент-сервера; "
            "Английский язык: уровень «свободно читаю и понимаю техническую документацию». "
            "В отклике просьба указывать электронную почту!"
        ),
        hydrated=True,
    )
    p1_json = json.dumps(
        {
            "items": [
                {
                    "item_id": "0",
                    "score": 68,
                    "summary": "Системный аналитик с AI-инструментами",
                    "pros": "Опыт с ИИ-инструментами",
                    "cons": "Обязательно свободное чтение техдоки на английском",
                    "red_flags": "Свободный английский выше уровня профиля",
                }
            ]
        },
        ensure_ascii=False,
    )
    p2_json = json.dumps(
        {
            "verdict": "clean",
            "verdict_label": "Надёжная",
            "tldr": "Аналитик с AI-процессами и требованием свободного английского.",
            "has_apply_checklist": True,
            "application_requirements": ["Указать электронную почту в отклике"],
            "must_have_gaps": ["свободное чтение и понимание технической документации на английском языке"],
            "nice_to_have_gaps": ["французский язык"],
            "score_breakdown": {"stack_tasks": 14, "experience_level": 17, "conditions_fit": 24, "company_clarity": 23},
            "language_gap_penalty": 15,
            "non_target_role_penalty": 15,
            "reality_check": "80% работы — анализ требований и спецификации без сборки кода.",
            "red_flags": ["Обязательный свободный английский для чтения техдоки"],
            "honest_fit": ["Базовое понимание клиент-сервера есть; уровень английского ниже требуемого."],
            "questions_for_hr": ["Какой процент задач связан со сборкой прототипов?"],
            "grounded_facts_used": ["Опыт с таблицами и автоматизацией"],
            "cover_letter": "Здравствуйте!\n\nИнтересен формат AI-процессов. Email: fake@yandex.ru",
        },
        ensure_ascii=False,
    )
    # Редактор переписывает письмо с правильным email
    editor_json = json.dumps(
        {
            "cover_letter": "Здравствуйте!\n\nИнтересен формат AI-процессов.\n\nEmail: user@example.com",
            "changes_made": ["исправлен email"],
        },
        ensure_ascii=False,
    )
    prov = _SeqStubProvider([p1_json, p2_json, editor_json])
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0, allow_create_sibling=False)
    outcomes = TwoPhaseScorer(router=router, profile=prof).score_vacancies([vac])
    assert len(outcomes) == 1
    out = outcomes[0]
    assert out.score <= 60  # Штрафы за язык и нецелевую роль резко снизили балл!
    assert "user@example.com" in out.cover_letter
    assert "fake@yandex.ru" not in out.cover_letter
    assert "язык" in out.red_flags.lower() or "английск" in out.red_flags.lower()


def test_migration_v8_to_v9_preserves_data_and_gui_learning_api(tmp_path: Path) -> None:
    # 1. Создаём имитацию реальной БД версии v8 (без learning_rules и letter_warnings_json)
    db_path = tmp_path / "vacancies.db"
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
                user_notes TEXT NOT NULL DEFAULT '',
                applied_at TEXT DEFAULT NULL,
                follow_up_at TEXT DEFAULT '',
                interview_prep TEXT DEFAULT '',
                deep_audit_json TEXT NOT NULL DEFAULT '',
                has_apply_checklist INTEGER NOT NULL DEFAULT 0,
                apply_checklist_json TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(profile_id, source, external_id)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO vacancies (
                profile_id, source, external_id, fingerprint, title, company, url,
                score, user_status, user_notes, created_at, updated_at
            ) VALUES ('p_v8', 'hh', '777', 'fp777', 'Python Dev', 'Alpha', 'https://hh.ru/777', 84, 'saved', 'Важно!', '2026-12-01', '2026-12-01')
            """
        )
        conn.execute("PRAGMA user_version = 8")

    # Идемпотентная миграция v8 -> v9
    db = VacancyDB(db_path)
    VacancyDB(db_path)
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 11
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "learning_rules" in tables
        v_cols = {r[1] for r in conn.execute("PRAGMA table_info(vacancies)").fetchall()}
        assert "letter_warnings_json" in v_cols
        p_cols = {r[1] for r in conn.execute("PRAGMA table_info(profiles)").fetchall()}
        for col in ("email", "whatsapp_contact", "languages_json", "excluded_projects_json", "non_target_roles_json"):
            assert col in p_cols
    preserved = db.get_vacancy_by_url("https://hh.ru/777")
    assert preserved is not None
    assert preserved["user_status"] == "saved"
    assert preserved["user_notes"] == "Важно!"

    # 2. Проверяем REST API обучения, новых полей профиля и пересчёта letter_warnings
    srv = create_setup_server(tmp_path, port=0)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        save_payload = {
            "provider_label": "Google Gemini (бесплатно)",
            "api_key": "k",
            "model": "gemini-3.5-flash-lite",
            "profile_id": "p_v8",
            "profile_name": "Automation",
            "email": "me@example.com",
            "whatsapp_contact": "+79990001122",
            "languages": {"ru": "родной", "en": "B1 — с переводчиком"},
            "excluded_projects_for_letters": ["InternalToolX", "Job Radar"],
            "non_target_roles": ["чистый системный аналитик"],
            "queries": ["Python"],
        }
        r_save = requests.post(f"{base}/api/save", json=save_payload, timeout=5)
        assert r_save.status_code == 200
        st = load_gui_state(tmp_path, profile_id="p_v8")
        assert st.email == "me@example.com"
        assert st.whatsapp_contact == "+79990001122"
        assert st.languages["en"] == "B1 — с переводчиком"
        assert st.excluded_projects_for_letters == ["InternalToolX", "Job Radar"]
        assert st.non_target_roles == ["чистый системный аналитик"]

        # Feedback «Мимо» с сохранением правила
        r_fb = requests.post(
            f"{base}/api/vacancies/feedback",
            json={
                "url": "https://hh.ru/777",
                "user_status": "irrelevant",
                "feedback_reason": "Язык / требования",
                "learning_rule_text": "Снижать балл при обязательном C1",
                "save_learning_rule": True,
                "learning_rule_scope": "scoring",
            },
            timeout=5,
        )
        assert r_fb.status_code == 200
        d_fb = r_fb.json()
        assert d_fb["learning_rule"]["rule_text"] == "Снижать балл при обязательном C1"
        rule_id = d_fb["learning_rule"]["id"]

        # Список, обновление и удаление правил через API
        r_list = requests.get(f"{base}/api/learning-rules?profile_id=p_v8", timeout=5)
        assert r_list.status_code == 200
        assert len(r_list.json()["rules"]) == 1

        r_upd = requests.post(
            f"{base}/api/learning-rules/update",
            json={"id": rule_id, "enabled": False, "scope": "all"},
            timeout=5,
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["rule"]["enabled"] is False

        r_del = requests.post(
            f"{base}/api/learning-rules/delete",
            json={"id": rule_id, "profile_id": "p_v8"},
            timeout=5,
        )
        assert r_del.status_code == 200
        assert r_del.json()["rules"] == []

        # Ручное редактирование письма пересчитывает letter_warnings (заглушка появляется и исчезает)
        r_l1 = requests.post(
            f"{base}/api/vacancies/apply-letter",
            json={"url": "https://hh.ru/777", "cover_letter": "Привет! Email: [УКАЗАТЬ_EMAIL]"},
            timeout=5,
        )
        assert r_l1.status_code == 200
        assert any("[УКАЗАТЬ_EMAIL]" in w for w in r_l1.json()["vacancy"]["letter_warnings"])

        r_l2 = requests.post(
            f"{base}/api/vacancies/apply-letter",
            json={"url": "https://hh.ru/777", "cover_letter": "Привет! Email: me@example.com"},
            timeout=5,
        )
        assert r_l2.status_code == 200
        assert r_l2.json()["vacancy"]["letter_warnings"] == []
    finally:
        srv.shutdown()
        srv.server_close()

    # 3. Проверяем ключевые элементы нового UI (контакты, языки, бан-лист, правила, предохранитель)
    html = build_html_page()
    for token in (
        'id="email"',
        'id="whatsapp_contact"',
        'id="languages_input"',
        'id="excluded_projects_for_letters"',
        'id="non_target_roles"',
        'id="learningRulesDetails"',
        'id="learningRulesList"',
        "Память и корректировки AI",
        "Чему научить радар?",
        "Сохранить как правило для AI",
        "Поправить бота",
        "letterGuardConfirmBox",
        "letterWarningsBanner",
        "Поправить текст",
        "Всё равно скопировать и открыть",
    ):
        assert token in html, f"Отсутствует UI-элемент: {token}"
