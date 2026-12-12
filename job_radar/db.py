"""SQLite WAL-хранилище с миграциями v1 -> v2 -> v3, CRM-воронкой, фидбеком, блоклистом и аналитикой."""

from __future__ import annotations

import logging
import re
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from job_radar.normalization import is_real_company, make_fingerprint, normalize_company, normalize_title

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 3

VALID_USER_STAGES = ("new", "saved", "applied", "interview", "offer", "rejected", "hidden")

_CREATE_VACANCIES_V3_SQL = """
CREATE TABLE IF NOT EXISTS vacancies (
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

_CREATE_SOURCE_RUNS_SQL = """
CREATE TABLE IF NOT EXISTS source_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    profile_id TEXT NOT NULL,
    source TEXT NOT NULL,
    fetched_count INTEGER NOT NULL DEFAULT 0,
    hydrated_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    last_error TEXT DEFAULT '',
    created_at TEXT NOT NULL
)
"""

_CREATE_BLOCKED_COMPANIES_SQL = """
CREATE TABLE IF NOT EXISTS blocked_companies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id TEXT NOT NULL DEFAULT 'default',
    company_norm TEXT NOT NULL,
    company_raw TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(profile_id, company_norm)
)
"""

_CREATE_BOT_STATE_SQL = """
CREATE TABLE IF NOT EXISTS bot_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

_INDEXES_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_vac_profile_fp ON vacancies(profile_id, fingerprint)",
    "CREATE INDEX IF NOT EXISTS idx_vac_profile_status_score ON vacancies(profile_id, status, score DESC)",
    "CREATE INDEX IF NOT EXISTS idx_vac_tg_queue ON vacancies(profile_id, status, sent_to_telegram, score DESC)",
    "CREATE INDEX IF NOT EXISTS idx_vac_sheets_queue ON vacancies(profile_id, status, exported_to_sheets, score DESC)",
    "CREATE INDEX IF NOT EXISTS idx_vac_stage ON vacancies(profile_id, user_stage, score DESC)",
    "CREATE INDEX IF NOT EXISTS idx_vac_feedback ON vacancies(profile_id, user_feedback, updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_source_runs_lookup ON source_runs(profile_id, source, id DESC)",
)

_SKILL_STOPWORDS = {
    "нет", "без", "для", "или", "при", "под", "над", "что", "как", "где", "это", "все", "его",
    "она", "они", "нам", "вас", "уже", "еще", "ещё", "опыт", "знание", "работы", "работа",
    "требуется", "нужен", "нужна", "нужно", "может", "быть", "более", "менее", "очень", "недостаточно",
    "указана", "указан", "вилка", "зарплата", "вакансии", "профиле", "кандидата", "необходимо",
    "желательно", "отсутствует", "хватает", "коммерческий", "коммерческого", "лет", "года",
    "and", "the", "for", "with", "not", "from", "that", "this", "have", "experience", "required",
}


class VacancyDB:
    def __init__(self, db_path: Path, tz_offset_hours: int = 3) -> None:
        self.db_path = db_path
        self.tz = timezone(timedelta(hours=tz_offset_hours))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=20.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _now_iso(self) -> str:
        return datetime.now(self.tz).isoformat(timespec="seconds")

    def _init_db(self) -> None:
        with self._connect() as conn:
            user_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
            existing_tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }

            if "vacancies" not in existing_tables:
                conn.execute(_CREATE_VACANCIES_V3_SQL)
            else:
                cols = {row["name"] for row in conn.execute("PRAGMA table_info(vacancies)").fetchall()}
                if "profile_id" not in cols or "status" not in cols:
                    self._migrate_v1_to_v3(conn)
                elif user_ver < SCHEMA_VERSION:
                    self._migrate_v2_to_v3(conn, cols)

            conn.execute(_CREATE_SOURCE_RUNS_SQL)
            conn.execute(_CREATE_BLOCKED_COMPANIES_SQL)
            conn.execute(_CREATE_BOT_STATE_SQL)
            for idx_sql in _INDEXES_SQL:
                conn.execute(idx_sql)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _migrate_v2_to_v3(self, conn: sqlite3.Connection, cols: set[str]) -> None:
        """Мягко добавляет CRM-колонки v3 в существующую таблицу v2."""
        additions = [
            ("user_notes", "TEXT DEFAULT ''"),
            ("follow_up_at", "TEXT DEFAULT ''"),
            ("interview_prep", "TEXT DEFAULT ''"),
        ]
        for col_name, col_def in additions:
            if col_name not in cols:
                conn.execute(f"ALTER TABLE vacancies ADD COLUMN {col_name} {col_def}")
        logger.info("Миграция БД v2 -> v3 завершена (%s).", self.db_path)

    def _migrate_v1_to_v3(self, conn: sqlite3.Connection) -> None:
        """Безопасно мигрирует старую таблицу vacancies (v1) в схему v3 без потери истории."""
        logger.info("Запуск миграции БД v1 -> v3 (%s)...", self.db_path)
        conn.execute("ALTER TABLE vacancies RENAME TO vacancies_v1_legacy")
        conn.execute(_CREATE_VACANCIES_V3_SQL)

        old_rows = conn.execute("SELECT * FROM vacancies_v1_legacy").fetchall()
        now_iso = self._now_iso()
        migrated = 0
        for row in old_rows:
            r = dict(row)
            title = str(r.get("title") or "")
            company = str(r.get("company") or "Не указана")
            summary = str(r.get("summary") or "")
            score = int(r.get("score") or 0)
            is_ai_err = summary.startswith("Ошибка AI-анализа")
            status = "ai_error" if is_ai_err else "scored"
            attempts = 1 if is_ai_err else 0
            created = str(r.get("created_at") or now_iso)

            conn.execute(
                """
                INSERT OR IGNORE INTO vacancies (
                    profile_id, source, external_id, fingerprint, norm_title, norm_company,
                    title, company, salary, location, url, published_at, description,
                    status, ai_attempts, ai_error_msg, score, summary, pros, cons,
                    cover_letter, sent_to_telegram, exported_to_sheets, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "default",
                    str(r.get("source") or ""),
                    str(r.get("external_id") or ""),
                    make_fingerprint(title, company),
                    normalize_title(title),
                    normalize_company(company),
                    title,
                    company,
                    str(r.get("salary") or "Не указана"),
                    str(r.get("location") or "Не указан"),
                    str(r.get("url") or ""),
                    str(r.get("published_at") or ""),
                    str(r.get("description") or ""),
                    status,
                    attempts,
                    summary if is_ai_err else "",
                    score,
                    summary,
                    str(r.get("pros") or ""),
                    str(r.get("cons") or ""),
                    str(r.get("cover_letter") or ""),
                    int(r.get("sent_to_telegram") or 0),
                    int(r.get("exported_to_sheets") or 0),
                    created,
                    now_iso,
                ),
            )
            migrated += 1

        conn.execute("DROP TABLE vacancies_v1_legacy")
        logger.info("Миграция БД v1 -> v3 завершена: перенесено %d записей.", migrated)

    # --- Базовые операции с вакансиями ---

    def is_seen(self, profile_id: str, source: str, external_id: str, title: str, company: str) -> bool:
        fp = make_fingerprint(title, company)
        real_comp = is_real_company(company)
        with self._connect() as conn:
            if real_comp:
                row = conn.execute(
                    """
                    SELECT 1 FROM vacancies
                    WHERE profile_id = ?
                      AND (
                            (source = ? AND external_id = ?)
                         OR (fingerprint = ? AND norm_company != '')
                      )
                    LIMIT 1
                    """,
                    (profile_id, source, external_id, fp),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT 1 FROM vacancies
                    WHERE profile_id = ? AND source = ? AND external_id = ?
                    LIMIT 1
                    """,
                    (profile_id, source, external_id),
                ).fetchone()
            return row is not None

    def get_recent_dedup_pairs(self, profile_id: str, days: int = 30) -> list[tuple[str, str]]:
        cutoff = (datetime.now(self.tz) - timedelta(days=days)).isoformat(timespec="seconds")
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT norm_title, norm_company
                FROM vacancies
                WHERE profile_id = ? AND norm_company != '' AND created_at >= ?
                """,
                (profile_id, cutoff),
            ).fetchall()
            return [(str(r["norm_title"]), str(r["norm_company"])) for r in rows]

    def upsert_vacancy(self, data: dict[str, Any]) -> int:
        now_iso = self._now_iso()
        profile_id = str(data.get("profile_id") or "default")
        title = str(data["title"])
        company = str(data.get("company") or "Не указана")
        fp = make_fingerprint(title, company)
        n_title = normalize_title(title)
        n_comp = normalize_company(company)
        created_at = str(data.get("created_at") or now_iso)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO vacancies (
                    profile_id, source, external_id, fingerprint, norm_title, norm_company,
                    title, company, salary, salary_min_norm, salary_max_norm, salary_currency,
                    location, url, published_at, description, contacts,
                    status, ai_attempts, ai_error_msg, llm_model,
                    score, summary, pros, cons, red_flags, ats_gaps, cover_letter,
                    sent_to_telegram, exported_to_sheets, created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?
                )
                ON CONFLICT(profile_id, source, external_id) DO UPDATE SET
                    title = excluded.title,
                    company = excluded.company,
                    fingerprint = excluded.fingerprint,
                    norm_title = excluded.norm_title,
                    norm_company = excluded.norm_company,
                    salary = excluded.salary,
                    salary_min_norm = COALESCE(excluded.salary_min_norm, vacancies.salary_min_norm),
                    salary_max_norm = COALESCE(excluded.salary_max_norm, vacancies.salary_max_norm),
                    salary_currency = CASE WHEN excluded.salary_currency != '' THEN excluded.salary_currency ELSE vacancies.salary_currency END,
                    location = excluded.location,
                    description = CASE WHEN length(excluded.description) > length(vacancies.description) THEN excluded.description ELSE vacancies.description END,
                    contacts = CASE WHEN excluded.contacts != '' THEN excluded.contacts ELSE vacancies.contacts END,
                    status = excluded.status,
                    ai_attempts = excluded.ai_attempts,
                    ai_error_msg = excluded.ai_error_msg,
                    llm_model = CASE WHEN excluded.llm_model != '' THEN excluded.llm_model ELSE vacancies.llm_model END,
                    score = excluded.score,
                    summary = excluded.summary,
                    pros = excluded.pros,
                    cons = excluded.cons,
                    red_flags = excluded.red_flags,
                    ats_gaps = excluded.ats_gaps,
                    cover_letter = excluded.cover_letter,
                    updated_at = excluded.updated_at
                """,
                (
                    profile_id,
                    str(data["source"]),
                    str(data["external_id"]),
                    fp,
                    n_title,
                    n_comp,
                    title,
                    company,
                    str(data.get("salary") or "Не указана"),
                    data.get("salary_min_norm"),
                    data.get("salary_max_norm"),
                    str(data.get("salary_currency") or ""),
                    str(data.get("location") or "Не указан"),
                    str(data["url"]),
                    str(data.get("published_at") or ""),
                    str(data.get("description") or ""),
                    str(data.get("contacts") or ""),
                    str(data.get("status") or "scored"),
                    int(data.get("ai_attempts") or 0),
                    str(data.get("ai_error_msg") or ""),
                    str(data.get("llm_model") or ""),
                    int(data.get("score") or 0),
                    str(data.get("summary") or ""),
                    str(data.get("pros") or ""),
                    str(data.get("cons") or ""),
                    str(data.get("red_flags") or ""),
                    str(data.get("ats_gaps") or ""),
                    str(data.get("cover_letter") or ""),
                    int(data.get("sent_to_telegram") or 0),
                    int(data.get("exported_to_sheets") or 0),
                    created_at,
                    now_iso,
                ),
            )
            row = conn.execute(
                "SELECT id FROM vacancies WHERE profile_id = ? AND source = ? AND external_id = ?",
                (profile_id, str(data["source"]), str(data["external_id"])),
            ).fetchone()
            return int(row["id"]) if row else 0

    def get_vacancy_by_id(self, vacancy_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM vacancies WHERE id = ?", (vacancy_id,)).fetchone()
            return dict(row) if row else None

    # --- Очереди доставки и повторного анализа ---

    def get_retry_candidates(
        self,
        profile_id: str,
        max_attempts: int = 3,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM vacancies
                WHERE profile_id = ? AND status = 'ai_error' AND ai_attempts < ?
                ORDER BY updated_at ASC
                LIMIT ?
                """,
                (profile_id, max_attempts, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_pending_telegram(
        self,
        profile_id: str,
        min_score: int,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM vacancies
                WHERE profile_id = ?
                  AND status = 'scored'
                  AND score >= ?
                  AND sent_to_telegram = 0
                  AND user_stage != 'hidden'
                ORDER BY score DESC, created_at DESC
                LIMIT ?
                """,
                (profile_id, min_score, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def count_pending_telegram(self, profile_id: str, min_score: int) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) FROM vacancies
                WHERE profile_id = ?
                  AND status = 'scored'
                  AND score >= ?
                  AND sent_to_telegram = 0
                  AND user_stage != 'hidden'
                """,
                (profile_id, min_score),
            ).fetchone()
            return int(row[0])

    def get_pending_sheets(
        self,
        profile_id: str,
        min_score: int,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM vacancies
                WHERE profile_id = ?
                  AND status = 'scored'
                  AND score >= ?
                  AND exported_to_sheets = 0
                ORDER BY score DESC, created_at ASC
                LIMIT ?
                """,
                (profile_id, min_score, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_sent_telegram(self, profile_id: str, source: str, external_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE vacancies SET sent_to_telegram = 1, updated_at = ?
                WHERE profile_id = ? AND source = ? AND external_id = ?
                """,
                (self._now_iso(), profile_id, source, external_id),
            )

    def mark_exported_sheets(self, profile_id: str, source: str, external_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE vacancies SET exported_to_sheets = 1, updated_at = ?
                WHERE profile_id = ? AND source = ? AND external_id = ?
                """,
                (self._now_iso(), profile_id, source, external_id),
            )

    # --- CRM-воронка, фидбек (Self-Learning) и чёрный список компаний ---

    def update_user_stage(
        self,
        vacancy_id: int,
        stage: str,
        *,
        notes: str | None = None,
        follow_up_at: str | None = None,
        auto_feedback: bool = True,
    ) -> bool:
        if stage not in VALID_USER_STAGES:
            raise ValueError(f"Недопустимый этап '{stage}'. Допустимые: {', '.join(VALID_USER_STAGES)}")
        sets = ["user_stage = ?", "updated_at = ?"]
        params: list[Any] = [stage, self._now_iso()]
        if notes is not None:
            sets.append("user_notes = ?")
            params.append(notes[:2000])
        if follow_up_at is not None:
            sets.append("follow_up_at = ?")
            params.append(follow_up_at[:32])
        if auto_feedback:
            if stage in ("saved", "applied", "interview", "offer"):
                sets.append("user_feedback = 1")
            elif stage == "hidden":
                sets.append("user_feedback = -1")
        params.append(vacancy_id)
        with self._connect() as conn:
            cur = conn.execute(f"UPDATE vacancies SET {', '.join(sets)} WHERE id = ?", params)
            return cur.rowcount > 0

    def set_user_feedback(self, vacancy_id: int, feedback: int) -> bool:
        fb = max(-1, min(1, int(feedback)))
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE vacancies SET user_feedback = ?, updated_at = ? WHERE id = ?",
                (fb, self._now_iso(), vacancy_id),
            )
            return cur.rowcount > 0

    def update_cover_letter(self, vacancy_id: int, cover_letter: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE vacancies SET cover_letter = ?, updated_at = ? WHERE id = ?",
                (cover_letter[:2000], self._now_iso(), vacancy_id),
            )
            return cur.rowcount > 0

    def update_interview_prep(self, vacancy_id: int, prep_text: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE vacancies SET interview_prep = ?, updated_at = ? WHERE id = ?",
                (prep_text[:6000], self._now_iso(), vacancy_id),
            )
            return cur.rowcount > 0

    def block_company(self, profile_id: str, company_name: str) -> bool:
        """Добавляет компанию в динамический чёрный список и скрывает её вакансии."""
        norm = normalize_company(company_name)
        if not norm:
            return False
        now_iso = self._now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO blocked_companies (profile_id, company_norm, company_raw, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (profile_id, norm, company_name.strip()[:120], now_iso),
            )
            conn.execute(
                """
                UPDATE vacancies
                SET user_stage = 'hidden', user_feedback = -1, updated_at = ?
                WHERE profile_id = ? AND norm_company = ?
                """,
                (now_iso, profile_id, norm),
            )
        return True

    def unblock_company(self, profile_id: str, company_norm: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM blocked_companies WHERE profile_id = ? AND company_norm = ?",
                (profile_id, company_norm),
            )
            return cur.rowcount > 0

    def get_blocked_companies(self, profile_id: str) -> list[dict[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT company_norm, company_raw, created_at
                FROM blocked_companies
                WHERE profile_id = ?
                ORDER BY created_at DESC
                """,
                (profile_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_feedback_examples(
        self,
        profile_id: str,
        limit_pos: int = 5,
        limit_neg: int = 5,
    ) -> dict[str, list[dict[str, Any]]]:
        """Возвращает свежие позитивные и негативные якоря для самообучения AI-скорера."""
        with self._connect() as conn:
            pos = conn.execute(
                """
                SELECT title, company, salary, summary, user_stage
                FROM vacancies
                WHERE profile_id = ? AND user_feedback > 0
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (profile_id, limit_pos),
            ).fetchall()
            neg = conn.execute(
                """
                SELECT title, company, salary, summary, user_notes
                FROM vacancies
                WHERE profile_id = ? AND user_feedback < 0
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (profile_id, limit_neg),
            ).fetchall()
            return {
                "liked": [dict(r) for r in pos],
                "disliked": [dict(r) for r in neg],
            }

    # --- Поиск, фильтрация и аналитика для Web Dashboard и Telegram-бота ---

    def search_vacancies(
        self,
        *,
        profile_id: str | None = None,
        query: str = "",
        stage: str | None = None,
        source: str | None = None,
        min_score: int = 0,
        include_hidden: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []

        if profile_id:
            clauses.append("profile_id = ?")
            params.append(profile_id)
        if stage:
            clauses.append("user_stage = ?")
            params.append(stage)
        elif not include_hidden:
            clauses.append("user_stage != 'hidden'")
        if source:
            clauses.append("(source = ? OR source LIKE ?)")
            params.extend([source, f"{source}:%"])
        if min_score > 0:
            clauses.append("score >= ?")
            params.append(min_score)
        if query.strip():
            like = f"%{query.strip()}%"
            clauses.append("(title LIKE ? OR company LIKE ? OR summary LIKE ? OR description LIKE ?)")
            params.extend([like, like, like, like])

        params.extend([limit, offset])
        sql = f"""
            SELECT * FROM vacancies
            WHERE {' AND '.join(clauses)}
            ORDER BY score DESC, created_at DESC
            LIMIT ? OFFSET ?
        """
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def get_analytics(self, profile_id: str | None = None) -> dict[str, Any]:
        """Агрегированная аналитика: KPI, воронка, источники, вилки ЗП и частые skill-gaps."""
        where = "WHERE profile_id = ?" if profile_id else ""
        params: tuple[Any, ...] = (profile_id,) if profile_id else ()

        with self._connect() as conn:
            stats = self.get_stats(profile_id=profile_id)
            avg_row = conn.execute(
                f"SELECT ROUND(AVG(CASE WHEN status='scored' THEN score END), 1) AS avg_score FROM vacancies {where}",
                params,
            ).fetchone()
            stats["avg_score"] = float(avg_row["avg_score"] or 0.0)

            stage_rows = conn.execute(
                f"SELECT user_stage, COUNT(*) AS cnt FROM vacancies {where} GROUP BY user_stage",
                params,
            ).fetchall()
            stages = {st: 0 for st in VALID_USER_STAGES}
            for r in stage_rows:
                stages[str(r["user_stage"])] = int(r["cnt"])

            # Распределение зарплат по бакетам (в тыс. RUB)
            sal_where = f"{where} {'AND' if where else 'WHERE'} COALESCE(salary_max_norm, salary_min_norm) IS NOT NULL"
            sal_rows = conn.execute(
                f"SELECT COALESCE(salary_max_norm, salary_min_norm) AS sal FROM vacancies {sal_where}",
                params,
            ).fetchall()
            buckets = {"<80k": 0, "80–120k": 0, "120–180k": 0, "180–250k": 0, "250k+": 0}
            sals = [int(r["sal"]) for r in sal_rows if r["sal"]]
            for s in sals:
                if s < 80_000:
                    buckets["<80k"] += 1
                elif s < 120_000:
                    buckets["80–120k"] += 1
                elif s < 180_000:
                    buckets["120–180k"] += 1
                elif s < 250_000:
                    buckets["180–250k"] += 1
                else:
                    buckets["250k+"] += 1
            median_salary = sorted(sals)[len(sals) // 2] if sals else 0

            # Skill-gap анализ: самые частые термины из cons и ats_gaps
            gap_rows = conn.execute(
                f"SELECT cons, ats_gaps FROM vacancies {where} ORDER BY created_at DESC LIMIT 300",
                params,
            ).fetchall()
            token_counts: Counter[str] = Counter()
            for r in gap_rows:
                combined = f"{r['cons'] or ''} {r['ats_gaps'] or ''}"
                for tok in re.findall(r"[A-Za-zА-Яа-яЁё0-9+#.-]{3,}", combined):
                    low = tok.lower().strip(".-")
                    if len(low) < 3 or low.isdigit() or low in _SKILL_STOPWORDS:
                        continue
                    token_counts[low] += 1
            top_gaps = [{"skill": k, "count": v} for k, v in token_counts.most_common(12)]

            # Последние запуски источников (здоровье парсеров)
            run_where = "WHERE profile_id = ?" if profile_id else ""
            recent_runs = conn.execute(
                f"""
                SELECT source,
                       COUNT(*) AS runs,
                       SUM(fetched_count) AS total_fetched,
                       SUM(error_count) AS total_errors,
                       ROUND(AVG(duration_ms), 0) AS avg_ms,
                       MAX(created_at) AS last_run
                FROM source_runs
                {run_where}
                GROUP BY source
                ORDER BY total_fetched DESC
                """,
                params,
            ).fetchall()

        return {
            "stats": stats,
            "stages": stages,
            "sources": self.get_source_summary(profile_id=profile_id),
            "salary_buckets": buckets,
            "median_salary_rub": median_salary,
            "top_skill_gaps": top_gaps,
            "source_health": [dict(r) for r in recent_runs],
        }

    # --- Состояние бота (key-value) ---

    def get_bot_state(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_bot_state(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO bot_state (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, str(value), self._now_iso()),
            )

    # --- Health-мониторинг и экспорт ---

    def record_source_run(
        self,
        *,
        run_id: str,
        profile_id: str,
        source: str,
        fetched_count: int,
        hydrated_count: int = 0,
        error_count: int = 0,
        duration_ms: int = 0,
        last_error: str = "",
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO source_runs (
                    run_id, profile_id, source, fetched_count, hydrated_count,
                    error_count, duration_ms, last_error, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    profile_id,
                    source,
                    fetched_count,
                    hydrated_count,
                    error_count,
                    duration_ms,
                    last_error[:500],
                    self._now_iso(),
                ),
            )

    def get_unhealthy_sources(self, profile_id: str, threshold: int = 3) -> list[dict[str, Any]]:
        if threshold <= 0:
            return []
        unhealthy: list[dict[str, Any]] = []
        with self._connect() as conn:
            sources = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT source FROM source_runs WHERE profile_id = ?",
                    (profile_id,),
                ).fetchall()
            ]
            for src in sources:
                recent = conn.execute(
                    """
                    SELECT fetched_count, error_count, last_error, created_at
                    FROM source_runs
                    WHERE profile_id = ? AND source = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (profile_id, src, threshold),
                ).fetchall()
                if len(recent) < threshold:
                    continue
                if all((int(r["fetched_count"]) == 0 or int(r["error_count"]) > 0) for r in recent):
                    last_err = next((str(r["last_error"]) for r in recent if r["last_error"]), "0 вакансий подряд")
                    unhealthy.append(
                        {
                            "source": src,
                            "consecutive_failures": threshold,
                            "last_error": last_err,
                            "last_run_at": str(recent[0]["created_at"]),
                        }
                    )
        return unhealthy

    def save_skipped(self, profile_id: str, vac_dict: dict[str, Any], reason: str) -> int:
        """Сохраняет отсеянную после hydration вакансию (status='skipped'), чтобы не качать её повторно."""
        return self.upsert_vacancy(
            {
                **vac_dict,
                "profile_id": profile_id,
                "status": "skipped",
                "score": 0,
                "summary": reason[:300],
                "cons": reason[:200],
            }
        )

    def get_all_vacancies(self, profile_id: str | None = None, limit: int = 2000) -> list[dict[str, Any]]:
        """Возвращает оценённые/ошибочные вакансии (без pre-filtered skipped мусора) для Excel/CSV."""
        with self._connect() as conn:
            if profile_id:
                rows = conn.execute(
                    """
                    SELECT id, profile_id, source, title, company, salary, location, score,
                           status, user_stage, summary, pros, cons, red_flags, ats_gaps, contacts,
                           cover_letter, url, published_at, created_at, llm_model
                    FROM vacancies
                    WHERE profile_id = ? AND status != 'skipped'
                    ORDER BY created_at DESC, score DESC
                    LIMIT ?
                    """,
                    (profile_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, profile_id, source, title, company, salary, location, score,
                           status, user_stage, summary, pros, cons, red_flags, ats_gaps, contacts,
                           cover_letter, url, published_at, created_at, llm_model
                    FROM vacancies
                    WHERE status != 'skipped'
                    ORDER BY created_at DESC, score DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_source_summary(self, profile_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            where = "WHERE profile_id = ?" if profile_id else ""
            params: tuple[Any, ...] = (profile_id,) if profile_id else ()
            rows = conn.execute(
                f"""
                SELECT
                    CASE WHEN instr(source, ':') > 0 THEN substr(source, 1, instr(source, ':') - 1) ELSE source END AS source_group,
                    COUNT(*) AS total,
                    SUM(CASE WHEN status = 'scored' THEN 1 ELSE 0 END) AS scored,
                    SUM(CASE WHEN status = 'ai_error' THEN 1 ELSE 0 END) AS ai_errors,
                    ROUND(AVG(CASE WHEN status = 'scored' THEN score END), 1) AS avg_score,
                    MAX(CASE WHEN status = 'scored' THEN score ELSE 0 END) AS max_score,
                    SUM(sent_to_telegram) AS sent_tg
                FROM vacancies
                {where}
                GROUP BY source_group
                ORDER BY total DESC
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def get_stats(self, profile_id: str | None = None) -> dict[str, int]:
        with self._connect() as conn:
            where = "WHERE profile_id = ?" if profile_id else ""
            params: tuple[Any, ...] = (profile_id,) if profile_id else ()
            row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN status = 'scored' THEN 1 ELSE 0 END) AS scored,
                    SUM(CASE WHEN status = 'ai_error' THEN 1 ELSE 0 END) AS ai_errors,
                    SUM(CASE WHEN sent_to_telegram = 1 THEN 1 ELSE 0 END) AS sent_to_telegram,
                    SUM(CASE WHEN exported_to_sheets = 1 THEN 1 ELSE 0 END) AS exported_to_sheets,
                    SUM(CASE WHEN user_stage = 'saved' THEN 1 ELSE 0 END) AS saved,
                    SUM(CASE WHEN user_stage IN ('applied', 'interview', 'offer') THEN 1 ELSE 0 END) AS active_applications
                FROM vacancies
                {where}
                """,
                params,
            ).fetchone()
            return {
                "total": int(row["total"] or 0),
                "scored": int(row["scored"] or 0),
                "ai_errors": int(row["ai_errors"] or 0),
                "sent_to_telegram": int(row["sent_to_telegram"] or 0),
                "exported_to_sheets": int(row["exported_to_sheets"] or 0),
                "saved": int(row["saved"] or 0),
                "active_applications": int(row["active_applications"] or 0),
            }
