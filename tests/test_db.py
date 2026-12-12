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
            source="superjob",
            fetched_count=0,
            error_count=1,
            last_error="HTTP 403",
        )
        db.record_source_run(
            run_id=f"r{idx}",
            profile_id="default",
            source="hh",
            fetched_count=15,
            error_count=0,
        )

    unhealthy = db.get_unhealthy_sources("default", threshold=3)
    assert len(unhealthy) == 1
    assert unhealthy[0]["source"] == "superjob"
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
