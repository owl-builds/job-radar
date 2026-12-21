"""Тесты SQLite WAL-хранилища: миграция v1 -> v2, очереди, мульти-профили и health-метрики."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from job_radar.db import SCHEMA_VERSION, VacancyDB


def _create_legacy_v1_db(db_path: Path) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE vacancies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                external_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                title TEXT NOT NULL,
                company TEXT NOT NULL,
                salary TEXT DEFAULT '',
                location TEXT DEFAULT '',
                url TEXT NOT NULL,
                published_at TEXT DEFAULT '',
                description TEXT DEFAULT '',
                score INTEGER DEFAULT 0,
                summary TEXT DEFAULT '',
                pros TEXT DEFAULT '',
                cons TEXT DEFAULT '',
                cover_letter TEXT DEFAULT '',
                sent_to_telegram INTEGER DEFAULT 0,
                exported_to_sheets INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(source, external_id)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO vacancies (
                source, external_id, fingerprint, title, company, url, score, summary, sent_to_telegram, created_at
            ) VALUES
                ('hh', '101', 'abc', 'Python Dev', 'Acme', 'https://hh.ru/vacancy/101', 82, 'Отлично', 1, '2026-05-01T10:00:00'),
                ('habr', '202', 'def', 'AI Engineer', 'Beta', 'https://career.habr.com/vacancies/202', 0, 'Ошибка AI-анализа: 429', 0, '2026-05-02T10:00:00')
            """
        )


def test_migration_v1_to_v2_preserves_history_and_flags_ai_errors(tmp_path: Path) -> None:
    db_path = tmp_path / "vacancies.db"
    _create_legacy_v1_db(db_path)

    db = VacancyDB(db_path)
    with sqlite3.connect(db_path) as conn:
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
    assert ver == SCHEMA_VERSION

    stats = db.get_stats()
    assert stats["total"] == 2
    assert stats["scored"] == 1
    assert stats["ai_errors"] == 1
    assert stats["sent_to_telegram"] == 1

    retries = db.get_retry_candidates("default", max_attempts=3, limit=10)
    assert len(retries) == 1
    assert retries[0]["external_id"] == "202"
    assert retries[0]["status"] == "ai_error"


def test_queues_multi_profile_and_retry_update(tmp_path: Path) -> None:
    db = VacancyDB(tmp_path / "radar.db")

    # Одна и та же вакансия в двух разных профилях не конфликтует
    for pid, score in [("track_a", 85), ("track_b", 40)]:
        db.upsert_vacancy(
            {
                "profile_id": pid,
                "source": "hh",
                "external_id": "999",
                "title": "Python Automation",
                "company": "ООО Тех",
                "url": "https://hh.ru/vacancy/999",
                "status": "scored",
                "score": score,
            }
        )

    assert db.is_seen("track_a", "hh", "999", "Python Automation", "Тех")
    assert db.is_seen("track_b", "hh", "999", "Python Automation", "Тех")
    assert not db.is_seen("track_c", "hh", "999", "Python Automation", "Тех")

    pending_a = db.get_pending_telegram("track_a", min_score=60, limit=5)
    pending_b = db.get_pending_telegram("track_b", min_score=60, limit=5)
    assert len(pending_a) == 1
    assert len(pending_b) == 0

    db.mark_sent_telegram("track_a", "hh", "999")
    assert db.get_pending_telegram("track_a", min_score=60, limit=5) == []

    # Проверка обновления ai_error -> scored
    db.upsert_vacancy(
        {
            "profile_id": "track_a",
            "source": "habr",
            "external_id": "555",
            "title": "LLM Dev",
            "company": "StartUp",
            "url": "https://career.habr.com/vacancies/555",
            "status": "ai_error",
            "ai_attempts": 1,
            "ai_error_msg": "429",
            "score": 0,
        }
    )
    assert len(db.get_retry_candidates("track_a", max_attempts=3)) == 1

    db.upsert_vacancy(
        {
            "profile_id": "track_a",
            "source": "habr",
            "external_id": "555",
            "title": "LLM Dev",
            "company": "StartUp",
            "url": "https://career.habr.com/vacancies/555",
            "status": "scored",
            "ai_attempts": 1,
            "score": 91,
            "summary": "Успешно оценено на повторе",
        }
    )
    assert db.get_retry_candidates("track_a", max_attempts=3) == []
    pending_after = db.get_pending_telegram("track_a", min_score=60, limit=5)
    assert len(pending_after) == 1
    assert pending_after[0]["score"] == 91


def test_source_health_monitoring(tmp_path: Path) -> None:
    db = VacancyDB(tmp_path / "health.db")
    for idx in range(3):
        db.record_source_run(
            run_id=f"r{idx}",
            profile_id="default",
            source="rabota",
            fetched_count=0,
            error_count=1,
            last_error="HTTP 403",
        )
        db.record_source_run(
            run_id=f"r{idx}",
            profile_id="default",
            source="superjob",
            fetched_count=0,
            error_count=0,
        )
        db.record_source_run(
            run_id=f"r{idx}",
            profile_id="default",
            source="hh",
            fetched_count=15,
            error_count=0,
        )

    # Без фильтра активных источников видны оба проблемных источника из истории
    unhealthy_all = db.get_unhealthy_sources("default", threshold=3)
    assert {u["source"] for u in unhealthy_all} == {"rabota", "superjob"}

    # При передаче active_sources удалённый/выключенный superjob не попадает в алерты
    unhealthy = db.get_unhealthy_sources("default", threshold=3, active_sources={"hh", "rabota"})
    assert len(unhealthy) == 1
    assert unhealthy[0]["source"] == "rabota"
    assert unhealthy[0]["last_error"] == "HTTP 403"


def test_save_skipped_marks_seen_but_hides_from_excel(tmp_path: Path) -> None:
    db = VacancyDB(tmp_path / "skip.db")
    db.save_skipped(
        "default",
        {
            "source": "hh",
            "external_id": "321",
            "title": "Офисный Python",
            "company": "ООО Офис",
            "url": "https://hh.ru/vacancy/321",
        },
        reason="Отсеяно до AI (geo)",
    )
    assert db.is_seen("default", "hh", "321", "Офисный Python", "ООО Офис")
    assert db.get_all_vacancies("default") == []


def _create_legacy_v3_db(db_path: Path) -> None:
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
                status TEXT NOT NULL DEFAULT 'pending',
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
                sent_to_telegram INTEGER DEFAULT 0,
                exported_to_sheets INTEGER DEFAULT 0,
                user_stage TEXT NOT NULL DEFAULT 'new',
                user_feedback INTEGER DEFAULT 0,
                user_notes TEXT DEFAULT '',
                follow_up_at TEXT DEFAULT '',
                interview_prep TEXT DEFAULT '',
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
                status, score, user_stage, user_feedback, created_at, updated_at
            ) VALUES
                ('p1', 'hh', 'v3_1', 'fp1', 'Python Dev', 'Alpha', 'https://hh.ru/v3/1', 'scored', 88, 'applied', 1, '2026-06-01T10:00:00', '2026-06-01T12:00:00'),
                ('p1', 'hh', 'v3_2', 'fp2', 'Sales Caller', 'Beta', 'https://hh.ru/v3/2', 'scored', 25, 'hidden', -1, '2026-06-01T10:00:00', '2026-06-01T12:00:00')
            """
        )
        conn.execute("PRAGMA user_version = 3")


def test_migration_v3_to_v4_idempotent_and_maps_stages(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v3.db"
    _create_legacy_v3_db(db_path)

    VacancyDB(db_path)
    # Повторная инициализация должна быть строго идемпотентной
    db2 = VacancyDB(db_path)
    with sqlite3.connect(db_path) as conn:
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        cols = {row[1] for row in conn.execute("PRAGMA table_info(vacancies)").fetchall()}
    assert ver == 11 == SCHEMA_VERSION
    for col in ("user_status", "feedback_reason", "dialog_log", "user_notes", "applied_at", "deep_audit_json", "letter_warnings_json", "cover_letter_model", "has_test", "updated_at"):
        assert col in cols

    listing = db2.list_vacancies(profile_id="p1")
    by_url = {item["url"]: item for item in listing["items"]}
    assert by_url["https://hh.ru/v3/1"]["user_status"] == "applied"
    assert by_url["https://hh.ru/v3/1"]["applied_at"] == "2026-06-01T12:00:00"
    assert by_url["https://hh.ru/v3/2"]["user_status"] == "irrelevant"
    assert listing["counts"]["applied"] == 1
    assert listing["counts"]["irrelevant"] == 1
    assert listing["counts"]["all"] == 2


def test_v4_feedback_dialog_upsert_payload_and_examples(tmp_path: Path) -> None:
    db = VacancyDB(tmp_path / "v4.db")

    # 1. Сохранение карточки из dry-run через upsert_vacancy_from_payload
    saved = db.upsert_vacancy_from_payload(
        {
            "profile_id": "main",
            "source": "hh",
            "title": "AI Automation Engineer",
            "company": "SmartLab",
            "salary": "200 000 RUB",
            "url": "https://hh.ru/vacancy/7001",
            "score": 92,
            "summary": "Python + n8n + LLM агенты",
            "description": "Полное описание роли с автоматизацией",
        }
    )
    assert saved["id"] > 0
    assert saved["user_status"] == "new"

    # Повторный upsert по тому же URL не создаёт дубль
    saved_again = db.upsert_vacancy_from_payload(
        {
            "profile_id": "main",
            "source": "hh",
            "title": "AI Automation Engineer",
            "company": "SmartLab",
            "url": "https://hh.ru/vacancy/7001",
            "score": 92,
        }
    )
    assert saved_again["id"] == saved["id"]

    # 2. Обновление статуса applied -> выставляет applied_at, повторно не затирает
    upd_applied = db.update_user_feedback("https://hh.ru/vacancy/7001", "applied")
    assert upd_applied is not None
    assert upd_applied["user_status"] == "applied"
    assert upd_applied["applied_at"]
    first_applied_at = upd_applied["applied_at"]

    upd_dialog = db.update_vacancy_dialog(
        saved["id"],
        "--- 15.12 14:00 ---\nHR: Добрый день, когда удобно созвониться?",
        "Вилка 200к net, удалёнка без звонков",
    )
    assert upd_dialog is not None
    assert "Добрый день" in upd_dialog["dialog_log"]
    assert "200к net" in upd_dialog["user_notes"]

    upd_applied_again = db.update_user_feedback(saved["id"], "applied")
    assert upd_applied_again is not None
    assert upd_applied_again["applied_at"] == first_applied_at

    # 3. Негативный пример «Мимо» с причиной + отсеянная skipped (не должна попасть в list_vacancies)
    bad = db.upsert_vacancy_from_payload(
        {
            "profile_id": "main",
            "source": "telegram:jobs",
            "title": "Менеджер холодных продаж",
            "company": "CallCorp",
            "url": "https://t.me/jobs/12",
            "score": 45,
            "summary": "Обзвон клиентской базы",
        }
    )
    upd_bad = db.update_user_feedback(bad["url"], "irrelevant", feedback_reason="Звонки / продажи")
    assert upd_bad is not None
    assert upd_bad["user_status"] == "irrelevant"
    assert upd_bad["feedback_reason"] == "Звонки / продажи"

    db.save_skipped(
        "main",
        {
            "source": "hh",
            "external_id": "skip99",
            "title": "Офисный админ",
            "company": "OfficeCo",
            "url": "https://hh.ru/vacancy/skip99",
        },
        reason="geo",
    )

    # 4. Проверка list_vacancies: сортировка, фильтры, кириллический поиск, счётчики воронки
    all_view = db.list_vacancies(profile_id="main")
    assert all_view["total"] == 2
    assert [x["url"] for x in all_view["items"]] == [
        "https://hh.ru/vacancy/7001",
        "https://t.me/jobs/12",
    ]
    assert all_view["counts"]["applied"] == 1
    assert all_view["counts"]["irrelevant"] == 1

    filtered = db.list_vacancies(profile_id="main", min_score=80, search="УДАЛЁНКА")
    assert len(filtered["items"]) == 1
    assert filtered["items"][0]["id"] == saved["id"]

    by_src = db.list_vacancies(profile_id="main", source="telegram")
    assert len(by_src["items"]) == 1
    assert by_src["items"][0]["id"] == bad["id"]

    # 5. Выборка get_feedback_examples для самообучения скорера
    fb = db.get_feedback_examples(profile_id="main", limit_positive=5, limit_negative=8)
    assert len(fb["positive"]) == 1
    assert fb["positive"][0]["title"] == "AI Automation Engineer"
    assert len(fb["negative"]) == 1
    assert fb["negative"][0]["title"] == "Менеджер холодных продаж"
    assert fb["negative"][0]["feedback_reason"] == "Звонки / продажи"


def _create_legacy_v4_db(db_path: Path) -> None:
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
                status TEXT NOT NULL DEFAULT 'pending',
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
                status, score, created_at, updated_at
            ) VALUES (
                'p1', 'hh', 'v4_1', 'fp4', 'AI Integrator', 'SusCorp', 'https://hh.ru/v4/1',
                'scored', 78, '2026-07-01T10:00:00', '2026-07-01T10:00:00'
            )
            """
        )
        conn.execute("PRAGMA user_version = 4")


def test_migration_v4_to_v5_and_deep_audit_and_letter(tmp_path: Path) -> None:
    import json

    db_path = tmp_path / "legacy_v4.db"
    _create_legacy_v4_db(db_path)

    VacancyDB(db_path)
    db = VacancyDB(db_path)  # Идемпотентный повторный вызов
    with sqlite3.connect(db_path) as conn:
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        cols = {row[1] for row in conn.execute("PRAGMA table_info(vacancies)").fetchall()}
    assert ver == 11 == SCHEMA_VERSION
    assert "deep_audit_json" in cols
    assert "letter_warnings_json" in cols
    assert "cover_letter_model" in cols
    assert "has_test" in cols

    audit_payload = {
        "verdict": "suspicious",
        "verdict_label": "Есть сомнения",
        "reality_check": "Размытые обязанности и завышенная вилка.",
        "red_flags": ["Вилка до 300к без требований"],
        "honest_fit": ["Python подтверждён", "Нет опыта с арбитражем"],
        "questions_for_hr": ["Как устроена система оплаты?"],
        "honest_cover_letter": "Вижу задачу по автоматизации отчётов. У меня реальный опыт в Python-скриптах.",
    }
    updated = db.update_deep_audit(
        "https://hh.ru/v4/1",
        audit_payload,
        description="Догруженное полное описание вакансии для проверки.",
    )
    assert updated is not None
    stored = json.loads(updated["deep_audit_json"])
    assert stored["verdict"] == "suspicious"
    assert stored["verdict_label"] == "Есть сомнения"
    assert "Догруженное полное описание" in updated["description"]

    # Проверка замены черновика письма
    upd_letter = db.set_vacancy_cover_letter(updated["id"], audit_payload["honest_cover_letter"])
    assert upd_letter is not None
    assert upd_letter["cover_letter"] == audit_payload["honest_cover_letter"]
