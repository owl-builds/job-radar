"""SQLite WAL-хранилище с миграциями v1 -> v12, мультипрофильностью, очередью оценки, CRM-воронкой и аудитом."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from job_radar.normalization import (
    is_blacklisted_company,
    is_real_company,
    make_fingerprint,
    normalize_company,
    normalize_title,
    parse_salary_range,
)

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 12
_DB_INIT_LOCK = threading.Lock()


class _AutoClosingConnection(sqlite3.Connection):
    """Гарантирует закрытие дескриптора SQLite на Windows при выходе из контекстного менеджера."""

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        try:
            return super().__exit__(exc_type, exc_val, exc_tb)
        finally:
            self.close()

VALID_USER_STAGES = ("new", "saved", "applied", "interview", "offer", "rejected", "hidden")
VALID_USER_STATUSES = ("new", "saved", "applied", "interview", "offer", "rejected", "irrelevant")
VALID_LEARNING_SCOPES = ("scoring", "audit", "letter", "all")
VALID_LEARNING_ORIGINS = ("manual", "auto_reflection", "letter_diff", "mentor_critique")
DECIDED_USER_STATUSES = ("applied", "interview", "offer", "rejected", "irrelevant", "skipped")


def extract_audit_verdict(raw: Any) -> str:
    """Извлекает нормализованный вердикт предпроверки ('clean' | 'suspicious' | 'high_risk' | '') из JSON/dict."""
    if not raw:
        return ""
    obj: Any = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return ""
        try:
            obj = json.loads(text)
        except Exception:
            return ""
    if not isinstance(obj, dict):
        return ""
    low = str(obj.get("verdict") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if low in ("clean", "ok", "safe", "good"):
        return "clean"
    if low in ("high_risk", "danger", "scam", "risk", "high"):
        return "high_risk"
    if low in ("suspicious", "warn", "warning", "doubt"):
        return "suspicious"
    return ""


def passes_precheck(verdict: str, *, strict_precheck: bool = True) -> bool:
    """Возвращает True, если вакансия с данным вердиктом проходит авто-предпроверку."""
    norm = str(verdict or "").strip().lower()
    if norm == "high_risk":
        return False
    if norm == "suspicious":
        return not strict_precheck
    return True


def _serialize_deep_audit(raw: Any) -> str:
    if not raw:
        return ""
    if isinstance(raw, str):
        return raw.strip()[:30000]
    if isinstance(raw, dict):
        clean_dict = {k: v for k, v in raw.items() if not str(k).startswith("_")}
        return json.dumps(clean_dict, ensure_ascii=False)[:30000]
    return ""


def extract_apply_checklist(raw_checklist: Any, raw_deep_audit: Any = None) -> list[str]:
    """Извлекает список пунктов чек-листа отклика из apply_checklist_json или deep_audit_json."""
    items: list[str] = []
    if raw_checklist:
        if isinstance(raw_checklist, list):
            items = [str(x).strip() for x in raw_checklist if str(x or "").strip()]
        elif isinstance(raw_checklist, str) and raw_checklist.strip():
            txt = raw_checklist.strip()
            try:
                parsed = json.loads(txt)
                if isinstance(parsed, list):
                    items = [str(x).strip() for x in parsed if str(x or "").strip()]
            except Exception:
                items = [line.strip() for line in txt.splitlines() if line.strip()]
    if not items and raw_deep_audit:
        audit_obj: Any = raw_deep_audit
        if isinstance(raw_deep_audit, str) and raw_deep_audit.strip():
            try:
                audit_obj = json.loads(raw_deep_audit)
            except Exception:
                audit_obj = None
        if isinstance(audit_obj, dict):
            reqs = audit_obj.get("application_requirements")
            if isinstance(reqs, list):
                items = [str(x).strip() for x in reqs if str(x or "").strip()]
    return items[:10]


def _serialize_apply_checklist(raw: Any) -> str:
    items = extract_apply_checklist(raw)
    if not items:
        return ""
    return json.dumps(items, ensure_ascii=False)[:4000]


def extract_letter_warnings(raw_warnings: Any, raw_deep_audit: Any = None) -> list[str]:
    """Извлекает список предупреждений по письму из letter_warnings_json или deep_audit_json."""
    items: list[str] = []
    if raw_warnings:
        if isinstance(raw_warnings, list):
            items = [str(x).strip() for x in raw_warnings if str(x or "").strip()]
        elif isinstance(raw_warnings, str) and raw_warnings.strip():
            txt = raw_warnings.strip()
            try:
                parsed = json.loads(txt)
                if isinstance(parsed, list):
                    items = [str(x).strip() for x in parsed if str(x or "").strip()]
            except Exception:
                items = [line.strip() for line in txt.splitlines() if line.strip()]
    if not items and raw_deep_audit:
        audit_obj: Any = raw_deep_audit
        if isinstance(raw_deep_audit, str) and raw_deep_audit.strip():
            try:
                audit_obj = json.loads(raw_deep_audit)
            except Exception:
                audit_obj = None
        if isinstance(audit_obj, dict):
            warns = audit_obj.get("letter_warnings")
            if isinstance(warns, list):
                items = [str(x).strip() for x in warns if str(x or "").strip()]
    out: list[str] = []
    seen: set[str] = set()
    for w in items:
        low = w.lower()
        if low not in seen:
            seen.add(low)
            out.append(w[:300])
        if len(out) >= 12:
            break
    return out


def _serialize_letter_warnings(raw: Any) -> str:
    items = extract_letter_warnings(raw)
    if not items:
        return ""
    return json.dumps(items, ensure_ascii=False)[:4000]


def _enrich_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    d["audit_verdict"] = extract_audit_verdict(d.get("deep_audit_json"))
    checklist = extract_apply_checklist(d.get("apply_checklist_json"), d.get("deep_audit_json"))
    d["apply_checklist"] = checklist
    d["has_apply_checklist"] = bool(int(d.get("has_apply_checklist") or 0)) or bool(checklist)
    d["letter_warnings"] = extract_letter_warnings(d.get("letter_warnings_json"), d.get("deep_audit_json"))
    cl_model = str(d.get("cover_letter_model") or "").strip()
    if not cl_model and str(d.get("cover_letter") or "").strip():
        raw_audit = d.get("deep_audit_json")
        if isinstance(raw_audit, str) and raw_audit.strip():
            try:
                parsed_a = json.loads(raw_audit)
                if isinstance(parsed_a, dict) and parsed_a.get("llm_model"):
                    cl_model = str(parsed_a["llm_model"]).strip()
            except Exception:
                pass
        if not cl_model and d.get("llm_model"):
            cl_model = str(d["llm_model"]).strip()
    d["cover_letter_model"] = cl_model
    d["original_cover_letter"] = str(d.get("original_cover_letter") or "")
    d["has_test"] = bool(int(d.get("has_test") or 0))
    return d

_CREATE_VACANCIES_V4_SQL = """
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
    has_test INTEGER NOT NULL DEFAULT 0,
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
    original_cover_letter TEXT NOT NULL DEFAULT '',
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
    letter_warnings_json TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(profile_id, source, external_id)
)
"""

_CREATE_PROFILES_SQL = """
CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    email TEXT NOT NULL DEFAULT '',
    portfolio_url TEXT NOT NULL DEFAULT '',
    telegram_contact TEXT NOT NULL DEFAULT '',
    whatsapp_contact TEXT NOT NULL DEFAULT '',
    salary_expectation TEXT NOT NULL DEFAULT '',
    languages_json TEXT NOT NULL DEFAULT '',
    excluded_projects_json TEXT NOT NULL DEFAULT '',
    non_target_roles_json TEXT NOT NULL DEFAULT '',
    company_blacklist_json TEXT NOT NULL DEFAULT '',
    honesty_rules TEXT NOT NULL DEFAULT '',
    projects_bank TEXT NOT NULL DEFAULT '',
    skill_tiers_json TEXT NOT NULL DEFAULT '',
    real_cases TEXT NOT NULL DEFAULT '',
    min_score INTEGER NOT NULL DEFAULT 60,
    updated_at TEXT NOT NULL
)
"""

_CREATE_LEARNING_RULES_SQL = """
CREATE TABLE IF NOT EXISTS learning_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id TEXT NOT NULL DEFAULT 'default',
    scope TEXT NOT NULL DEFAULT 'all',
    rule_text TEXT NOT NULL,
    source_vacancy_id INTEGER DEFAULT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    origin TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT ''
)
"""

_CREATE_LETTER_EXAMPLES_SQL = """
CREATE TABLE IF NOT EXISTS letter_examples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id TEXT NOT NULL DEFAULT 'default',
    vacancy_id INTEGER DEFAULT NULL,
    vacancy_title TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    keywords_text TEXT NOT NULL DEFAULT '',
    original_draft TEXT NOT NULL DEFAULT '',
    golden_letter TEXT NOT NULL,
    learned_summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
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

_CREATE_TG_NOTIFICATIONS_SQL = """
CREATE TABLE IF NOT EXISTS tg_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    message_id INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'report',
    full_html TEXT NOT NULL,
    collapsed_html TEXT NOT NULL,
    is_collapsed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
)
"""

_CREATE_INTERVIEW_PREP_CACHE_SQL = """
CREATE TABLE IF NOT EXISTS interview_prep_cache (
    vacancy_id INTEGER PRIMARY KEY,
    profile_id TEXT NOT NULL DEFAULT 'default',
    prep_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

_INDEXES_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_vac_profile_fp ON vacancies(profile_id, fingerprint)",
    "CREATE INDEX IF NOT EXISTS idx_vac_profile_status_score ON vacancies(profile_id, status, score DESC)",
    "CREATE INDEX IF NOT EXISTS idx_vac_tg_queue ON vacancies(profile_id, status, sent_to_telegram, score DESC)",
    "CREATE INDEX IF NOT EXISTS idx_vac_sheets_queue ON vacancies(profile_id, status, exported_to_sheets, score DESC)",
    "CREATE INDEX IF NOT EXISTS idx_vac_stage ON vacancies(profile_id, user_stage, score DESC)",
    "CREATE INDEX IF NOT EXISTS idx_vac_user_status ON vacancies(profile_id, user_status, score DESC)",
    "CREATE INDEX IF NOT EXISTS idx_vac_source ON vacancies(source)",
    "CREATE INDEX IF NOT EXISTS idx_vac_profile_source ON vacancies(profile_id, source)",
    "CREATE INDEX IF NOT EXISTS idx_vac_url ON vacancies(url)",
    "CREATE INDEX IF NOT EXISTS idx_vac_feedback ON vacancies(profile_id, user_feedback, updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_vac_pending_queue ON vacancies(profile_id, status, id ASC)",
    "CREATE INDEX IF NOT EXISTS idx_source_runs_lookup ON source_runs(profile_id, source, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_tg_notif_msg ON tg_notifications(chat_id, message_id)",
    "CREATE INDEX IF NOT EXISTS idx_learning_rules_profile ON learning_rules(profile_id, enabled, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_letter_examples_profile ON letter_examples(profile_id, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_letter_examples_vacancy ON letter_examples(profile_id, vacancy_id)",
    "CREATE INDEX IF NOT EXISTS idx_interview_prep_cache_profile ON interview_prep_cache(profile_id, updated_at DESC)",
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
        conn = sqlite3.connect(self.db_path, timeout=20.0, factory=_AutoClosingConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=20000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.create_function("py_lower", 1, lambda s: (str(s) if s is not None else "").lower())
        conn.create_function("py_audit_verdict", 1, extract_audit_verdict)
        return conn

    def _now_iso(self) -> str:
        return datetime.now(self.tz).isoformat(timespec="seconds")

    def _init_db(self) -> None:
        # Быстрый read-only путь для уже мигрированной базы v12 (не берёт write-lock при параллельных GET)
        if self.db_path.exists() and self.db_path.stat().st_size > 0:
            try:
                with self._connect() as ro_conn:
                    cur_ver = int(ro_conn.execute("PRAGMA user_version").fetchone()[0])
                    if cur_ver == SCHEMA_VERSION:
                        has_prep = ro_conn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='interview_prep_cache'"
                        ).fetchone()
                        has_src_idx = ro_conn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_vac_source'"
                        ).fetchone()
                        if has_prep is not None and has_src_idx is not None:
                            return
            except Exception:
                pass

        with _DB_INIT_LOCK:
            with self._connect() as conn:
                user_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
                existing_tables = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }

                if "vacancies" not in existing_tables:
                    conn.execute(_CREATE_VACANCIES_V4_SQL)
                else:
                    cols = {row["name"] for row in conn.execute("PRAGMA table_info(vacancies)").fetchall()}
                    if "profile_id" not in cols or "status" not in cols:
                        self._migrate_v1_to_v4(conn)
                    else:
                        # Идемпотентная миграция: проверяем недостающие колонки независимо от user_version
                        self._migrate_to_v4(conn, cols, prev_version=user_ver)

                conn.execute(_CREATE_PROFILES_SQL)
                prof_cols = {row["name"] for row in conn.execute("PRAGMA table_info(profiles)").fetchall()}
                prof_additions = (
                    ("email", "TEXT NOT NULL DEFAULT ''"),
                    ("whatsapp_contact", "TEXT NOT NULL DEFAULT ''"),
                    ("languages_json", "TEXT NOT NULL DEFAULT ''"),
                    ("excluded_projects_json", "TEXT NOT NULL DEFAULT ''"),
                    ("non_target_roles_json", "TEXT NOT NULL DEFAULT ''"),
                    ("company_blacklist_json", "TEXT NOT NULL DEFAULT ''"),
                    ("projects_bank", "TEXT NOT NULL DEFAULT ''"),
                    ("skill_tiers_json", "TEXT NOT NULL DEFAULT ''"),
                    ("real_cases", "TEXT NOT NULL DEFAULT ''"),
                )
                for col_name, col_def in prof_additions:
                    if col_name not in prof_cols:
                        conn.execute(f"ALTER TABLE profiles ADD COLUMN {col_name} {col_def}")
                conn.execute(_CREATE_LEARNING_RULES_SQL)
                lr_cols = {row["name"] for row in conn.execute("PRAGMA table_info(learning_rules)").fetchall()}
                if "origin" not in lr_cols:
                    conn.execute("ALTER TABLE learning_rules ADD COLUMN origin TEXT NOT NULL DEFAULT 'manual'")
                if "updated_at" not in lr_cols:
                    conn.execute("ALTER TABLE learning_rules ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
                    conn.execute("UPDATE learning_rules SET updated_at = created_at WHERE updated_at = ''")
                conn.execute(_CREATE_LETTER_EXAMPLES_SQL)
                conn.execute(_CREATE_SOURCE_RUNS_SQL)
                conn.execute(_CREATE_BLOCKED_COMPANIES_SQL)
                conn.execute(_CREATE_BOT_STATE_SQL)
                conn.execute(_CREATE_TG_NOTIFICATIONS_SQL)
                conn.execute(_CREATE_INTERVIEW_PREP_CACHE_SQL)
                for idx_sql in _INDEXES_SQL:
                    conn.execute(idx_sql)
                # Разовая идемпотентная очистка старых битых Telegram-записей (v12)
                repaired_flag = conn.execute(
                    "SELECT value FROM bot_state WHERE key = 'tg_legacy_repair_v12'"
                ).fetchone()
                if repaired_flag is None:
                    repaired_cnt = self._repair_legacy_telegram_vacancies_conn(conn)
                    conn.execute(
                        "INSERT OR REPLACE INTO bot_state (key, value, updated_at) VALUES (?, ?, ?)",
                        ("tg_legacy_repair_v12", str(repaired_cnt), self._now_iso()),
                    )
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _migrate_to_v4(self, conn: sqlite3.Connection, cols: set[str], prev_version: int = 0) -> None:
        """Идемпотентно добавляет отсутствующие колонки v3..v6 через ALTER TABLE без потери данных."""
        had_user_status = "user_status" in cols
        had_checklist = "has_apply_checklist" in cols
        had_original_letter = "original_cover_letter" in cols
        additions = [
            ("user_stage", "TEXT NOT NULL DEFAULT 'new'"),
            ("user_feedback", "INTEGER DEFAULT 0"),
            ("user_status", "TEXT NOT NULL DEFAULT 'new'"),
            ("feedback_reason", "TEXT NOT NULL DEFAULT ''"),
            ("dialog_log", "TEXT NOT NULL DEFAULT ''"),
            ("user_notes", "TEXT NOT NULL DEFAULT ''"),
            ("applied_at", "TEXT DEFAULT NULL"),
            ("follow_up_at", "TEXT DEFAULT ''"),
            ("interview_prep", "TEXT DEFAULT ''"),
            ("deep_audit_json", "TEXT NOT NULL DEFAULT ''"),
            ("has_apply_checklist", "INTEGER NOT NULL DEFAULT 0"),
            ("apply_checklist_json", "TEXT NOT NULL DEFAULT ''"),
            ("letter_warnings_json", "TEXT NOT NULL DEFAULT ''"),
            ("original_cover_letter", "TEXT NOT NULL DEFAULT ''"),
            ("cover_letter_model", "TEXT NOT NULL DEFAULT ''"),
            ("has_test", "INTEGER NOT NULL DEFAULT 0"),
            ("updated_at", "TEXT NOT NULL DEFAULT ''"),
        ]
        added_any = False
        for col_name, col_def in additions:
            if col_name not in cols:
                conn.execute(f"ALTER TABLE vacancies ADD COLUMN {col_name} {col_def}")
                cols.add(col_name)
                added_any = True

        if not had_original_letter:
            conn.execute(
                "UPDATE vacancies SET original_cover_letter = cover_letter "
                "WHERE original_cover_letter = '' AND cover_letter IS NOT NULL AND cover_letter != ''"
            )

        # Синхронизируем legacy user_stage -> user_status при первом переходе на v4
        if not had_user_status and "user_stage" in cols:
            conn.execute(
                """
                UPDATE vacancies
                SET user_status = CASE
                    WHEN user_stage = 'hidden' THEN 'irrelevant'
                    WHEN user_stage IN ('saved', 'applied', 'interview', 'offer', 'rejected') THEN user_stage
                    ELSE 'new'
                END
                WHERE user_status = 'new' AND user_stage IS NOT NULL AND user_stage != 'new'
                """
            )
            conn.execute(
                """
                UPDATE vacancies
                SET applied_at = updated_at
                WHERE user_status = 'applied' AND (applied_at IS NULL OR applied_at = '')
                """
            )

        # Мягкий бэкфилл has_apply_checklist из уже накопленного deep_audit_json при переходе на v6
        if not had_checklist and "deep_audit_json" in cols:
            audit_rows = conn.execute(
                "SELECT id, deep_audit_json FROM vacancies WHERE deep_audit_json != ''"
            ).fetchall()
            for r in audit_rows:
                reqs = extract_apply_checklist(None, r["deep_audit_json"])
                if reqs:
                    conn.execute(
                        "UPDATE vacancies SET has_apply_checklist = 1, apply_checklist_json = ? WHERE id = ?",
                        (_serialize_apply_checklist(reqs), int(r["id"])),
                    )

        if added_any or prev_version < SCHEMA_VERSION:
            logger.info("Миграция БД v%d -> v%d завершена (%s).", prev_version, SCHEMA_VERSION, self.db_path)

    def _migrate_v1_to_v4(self, conn: sqlite3.Connection) -> None:
        """Безопасно мигрирует старую таблицу vacancies (v1) в схему v4 без потери истории."""
        logger.info("Запуск миграции БД v1 -> v4 (%s)...", self.db_path)
        conn.execute("ALTER TABLE vacancies RENAME TO vacancies_v1_legacy")
        conn.execute(_CREATE_VACANCIES_V4_SQL)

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

    # --- Ремонт старых битых записей Telegram (v12) ---

    _TG_BAD_TITLES = frozenset(
        {
            "junior",
            "middle",
            "senior",
            "lead",
            "intern",
            "trainee",
            "python",
            "remote",
            "удаленка",
            "удалёнка",
            "вакансия",
            "работа",
            "job",
            "jobs",
            "vacancy",
            "fullstack",
            "backend",
            "frontend",
            "вакансия из telegram",
        }
    )

    def _repair_legacy_telegram_vacancies_conn(
        self,
        conn: sqlite3.Connection,
        currency_rates: dict[str, float] | None = None,
    ) -> int:
        """Безопасно восстанавливает заголовок, компанию и зарплату у старых битых записей tg:*."""
        from job_radar.sources.telegram_channels import extract_telegram_title_and_company

        rows = conn.execute(
            """
            SELECT id, source, title, company, salary, salary_min_norm, salary_max_norm,
                   salary_currency, description
            FROM vacancies
            WHERE source LIKE 'tg:%'
            """
        ).fetchall()
        if not rows:
            return 0

        updated_count = 0
        now_iso = self._now_iso()
        for r in rows:
            vid = int(r["id"])
            src = str(r["source"] or "")
            channel = src.split(":", 1)[1].lstrip("@").strip() if ":" in src else ""
            old_title = str(r["title"] or "").strip()
            old_company = str(r["company"] or "").strip()
            old_salary = str(r["salary"] or "").strip()
            old_min = r["salary_min_norm"]
            old_max = r["salary_max_norm"]
            old_curr = str(r["salary_currency"] or "").strip()
            desc = str(r["description"] or "").strip()
            if not desc:
                continue

            new_title = old_title
            new_company = old_company
            extracted_title, extracted_company = extract_telegram_title_and_company(desc, channel)

            low_title = old_title.lower().lstrip("#").strip()
            title_is_bad = (
                not old_title
                or old_title.startswith("#")
                or low_title in self._TG_BAD_TITLES
                or (
                    extracted_company
                    and not extracted_company.lower().startswith("telegram @")
                    and low_title == extracted_company.lower()
                    and extracted_title != "Вакансия из Telegram"
                )
            )
            if title_is_bad and extracted_title and extracted_title != "Вакансия из Telegram":
                new_title = extracted_title

            company_is_bad = (
                not old_company
                or old_company.lower().startswith("telegram @")
                or old_company.lower() in ("telegram", "не указана", "не указано", "ищем", "требуется", "нужен", "нужна")
                or old_company.startswith("«")
            )
            if company_is_bad:
                if extracted_company and not extracted_company.lower().startswith("telegram @"):
                    new_company = extracted_company
                elif old_company.lower() in ("ищем", "требуется", "нужен", "нужна") or old_company.startswith("«"):
                    new_company = f"Telegram @{channel}" if channel else "Telegram"

            # Перепарсинг зарплаты: чистим аномальные ID из URL (>= 900k RUB) и фейковые суммы из хэштегов (#100k/#200k)
            parsed_sal = parse_salary_range(desc, rates=currency_rates, require_salary_context=True)
            has_hashtag_sal = bool(re.search(r"#\d{2,3}[kк]\b", desc, re.IGNORECASE))
            is_anomalous_sal = bool(
                (old_min is not None and int(old_min) >= 900_000 and (old_curr in ("", "RUB", "RUR")))
                or (old_max is not None and int(old_max) >= 900_000 and (old_curr in ("", "RUB", "RUR")))
            )
            new_salary = old_salary
            new_min = old_min
            new_max = old_max
            new_curr = old_curr

            parsed_display = parsed_sal.display if (parsed_sal.min_rub or parsed_sal.max_rub) else "См. пост"
            if is_anomalous_sal or has_hashtag_sal or title_is_bad or company_is_bad:
                if (
                    parsed_display != old_salary
                    or parsed_sal.min_rub != old_min
                    or parsed_sal.max_rub != old_max
                ):
                    new_salary = parsed_display
                    new_min = parsed_sal.min_rub
                    new_max = parsed_sal.max_rub
                    new_curr = parsed_sal.currency

            if (
                new_title != old_title
                or new_company != old_company
                or new_salary != old_salary
                or new_min != old_min
                or new_max != old_max
            ):
                conn.execute(
                    """
                    UPDATE vacancies
                    SET title = ?,
                        company = ?,
                        norm_title = ?,
                        norm_company = ?,
                        fingerprint = ?,
                        salary = ?,
                        salary_min_norm = ?,
                        salary_max_norm = ?,
                        salary_currency = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_title,
                        new_company,
                        normalize_title(new_title),
                        normalize_company(new_company),
                        make_fingerprint(new_title, new_company),
                        new_salary,
                        new_min,
                        new_max,
                        new_curr,
                        now_iso,
                        vid,
                    ),
                )
                updated_count += 1

        if updated_count:
            logger.info("Ремонт старых Telegram-записей (v12): обновлено %d шт.", updated_count)
        return updated_count

    def repair_legacy_telegram_vacancies(self, currency_rates: dict[str, float] | None = None) -> int:
        """Публичный идемпотентный запуск ремонта старых битых записей tg:* в vacancies.db."""
        with self._connect() as conn:
            cnt = self._repair_legacy_telegram_vacancies_conn(conn, currency_rates=currency_rates)
            conn.execute(
                "INSERT OR REPLACE INTO bot_state (key, value, updated_at) VALUES (?, ?, ?)",
                ("tg_legacy_repair_v12", str(cnt), self._now_iso()),
            )
            return cnt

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

    def is_fingerprint_seen_elsewhere(
        self,
        profile_id: str,
        source: str,
        external_id: str,
        title: str,
        company: str,
    ) -> bool:
        """Проверяет, встречалась ли уже эта вакансия (по fingerprint) в другой записи этого же профиля."""
        if not is_real_company(company):
            return False
        fp = make_fingerprint(title, company)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM vacancies
                WHERE profile_id = ?
                  AND fingerprint = ?
                  AND norm_company != ''
                  AND NOT (source = ? AND external_id = ?)
                LIMIT 1
                """,
                (profile_id, fp, source, external_id),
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
        deep_audit_str = _serialize_deep_audit(data.get("deep_audit_json"))
        checklist_items = extract_apply_checklist(
            data.get("apply_checklist") or data.get("apply_checklist_json"),
            deep_audit_str,
        )
        has_checklist_int = 1 if (bool(data.get("has_apply_checklist")) or bool(checklist_items)) else 0
        checklist_str = _serialize_apply_checklist(checklist_items)
        warnings_items = extract_letter_warnings(
            data.get("letter_warnings") or data.get("letter_warnings_json"),
            deep_audit_str,
        )
        warnings_str = _serialize_letter_warnings(warnings_items)
        cover_str = str(data.get("cover_letter") or "")
        orig_cover_str = str(
            data.get("original_cover_letter")
            if data.get("original_cover_letter") is not None
            else cover_str
        )
        has_test_int = 1 if bool(data.get("has_test")) else 0

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO vacancies (
                    profile_id, source, external_id, fingerprint, norm_title, norm_company,
                    title, company, salary, salary_min_norm, salary_max_norm, salary_currency,
                    location, url, published_at, description, contacts, has_test,
                    status, ai_attempts, ai_error_msg, llm_model,
                    score, summary, pros, cons, red_flags, ats_gaps,
                    cover_letter, original_cover_letter, cover_letter_model,
                    deep_audit_json, has_apply_checklist, apply_checklist_json, letter_warnings_json,
                    sent_to_telegram, exported_to_sheets, created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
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
                    has_test = CASE WHEN excluded.has_test != 0 THEN 1 ELSE vacancies.has_test END,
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
                    cover_letter = CASE WHEN excluded.cover_letter != '' THEN excluded.cover_letter ELSE vacancies.cover_letter END,
                    original_cover_letter = CASE WHEN vacancies.original_cover_letter = '' AND excluded.original_cover_letter != '' THEN excluded.original_cover_letter ELSE vacancies.original_cover_letter END,
                    cover_letter_model = CASE WHEN excluded.cover_letter_model != '' THEN excluded.cover_letter_model ELSE vacancies.cover_letter_model END,
                    deep_audit_json = CASE WHEN excluded.deep_audit_json != '' THEN excluded.deep_audit_json ELSE vacancies.deep_audit_json END,
                    has_apply_checklist = CASE WHEN excluded.has_apply_checklist != 0 THEN excluded.has_apply_checklist ELSE vacancies.has_apply_checklist END,
                    apply_checklist_json = CASE WHEN excluded.apply_checklist_json != '' THEN excluded.apply_checklist_json ELSE vacancies.apply_checklist_json END,
                    letter_warnings_json = CASE WHEN excluded.letter_warnings_json != '' THEN excluded.letter_warnings_json ELSE vacancies.letter_warnings_json END,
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
                    has_test_int,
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
                    cover_str,
                    orig_cover_str,
                    str(data.get("cover_letter_model") or ""),
                    deep_audit_str,
                    has_checklist_int,
                    checklist_str,
                    warnings_str,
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
            return _enrich_row(row) if row else None

    def get_vacancy_by_url(self, url: str) -> dict[str, Any] | None:
        clean_url = str(url or "").strip()
        if not clean_url:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM vacancies WHERE url = ? ORDER BY id DESC LIMIT 1",
                (clean_url,),
            ).fetchone()
            return _enrich_row(row) if row else None

    def get_vacancies_by_urls(self, urls: list[str]) -> dict[str, dict[str, Any]]:
        clean_urls = [str(u).strip() for u in urls if str(u or "").strip()]
        if not clean_urls:
            return {}
        unique_urls = list(dict.fromkeys(clean_urls))
        placeholders = ",".join("?" for _ in unique_urls)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM vacancies WHERE url IN ({placeholders}) ORDER BY id ASC",
                unique_urls,
            ).fetchall()
            # При нескольких записях с одинаковым URL более свежая (id DESC) перезаписывает старую
            return {str(r["url"]): _enrich_row(r) for r in rows}

    def _resolve_vacancy_id(self, conn: sqlite3.Connection, vacancy_id_or_url: int | str) -> int | None:
        if isinstance(vacancy_id_or_url, int):
            row = conn.execute("SELECT id FROM vacancies WHERE id = ?", (vacancy_id_or_url,)).fetchone()
            return int(row["id"]) if row else None
        raw = str(vacancy_id_or_url or "").strip()
        if not raw:
            return None
        if raw.isdigit():
            row = conn.execute("SELECT id FROM vacancies WHERE id = ?", (int(raw),)).fetchone()
            if row:
                return int(row["id"])
        row = conn.execute(
            "SELECT id FROM vacancies WHERE url = ? ORDER BY id DESC LIMIT 1",
            (raw,),
        ).fetchone()
        return int(row["id"]) if row else None

    def upsert_vacancy_from_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Аккуратно сохраняет или обновляет вакансию из UI/dry-run в БД, не теряя пользовательские данные."""
        url = str(payload.get("url") or "").strip()
        profile_id = str(payload.get("profile_id") or "default").strip() or "default"
        title = str(payload.get("title") or "Без названия").strip() or "Без названия"
        company = str(payload.get("company") or "Не указана").strip() or "Не указана"
        source = str(payload.get("source") or "dry_run").strip() or "dry_run"

        existing_id: int | None = None
        if payload.get("id") and str(payload["id"]).isdigit():
            existing = self.get_vacancy_by_id(int(payload["id"]))
            if existing:
                existing_id = int(existing["id"])
        if existing_id is None and url:
            existing = self.get_vacancy_by_url(url)
            if existing:
                existing_id = int(existing["id"])

        if existing_id is not None:
            rec = self.get_vacancy_by_id(existing_id)
            assert rec is not None
            return rec

        ext_id = str(payload.get("external_id") or "").strip()
        if not ext_id:
            seed = url or f"{source}:{title}:{company}"
            ext_id = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]

        vid = self.upsert_vacancy(
            {
                "profile_id": profile_id,
                "source": source,
                "external_id": ext_id,
                "title": title,
                "company": company,
                "salary": str(payload.get("salary") or "Не указана"),
                "salary_min_norm": payload.get("salary_min_norm"),
                "salary_max_norm": payload.get("salary_max_norm"),
                "salary_currency": str(payload.get("salary_currency") or ""),
                "location": str(payload.get("location") or "Не указан"),
                "url": url or f"local://{source}/{ext_id}",
                "published_at": str(payload.get("published_at") or ""),
                "description": str(payload.get("description") or ""),
                "contacts": str(payload.get("contacts") or ""),
                "has_test": bool(payload.get("has_test")),
                "status": str(payload.get("status") or "scored"),
                "ai_attempts": int(payload.get("ai_attempts") or 0),
                "ai_error_msg": str(payload.get("ai_error_msg") or ""),
                "llm_model": str(payload.get("llm_model") or ""),
                "score": int(payload.get("score") or 0),
                "summary": str(payload.get("summary") or ""),
                "pros": str(payload.get("pros") or ""),
                "cons": str(payload.get("cons") or ""),
                "red_flags": str(payload.get("red_flags") or ""),
                "ats_gaps": str(payload.get("ats_gaps") or ""),
                "cover_letter": str(payload.get("cover_letter") or ""),
                "original_cover_letter": payload.get("original_cover_letter"),
                "letter_warnings": payload.get("letter_warnings") or payload.get("letter_warnings_json") or [],
                "deep_audit_json": payload.get("deep_audit_json") or "",
                "created_at": str(payload.get("created_at") or self._now_iso()),
            }
        )
        # Если в payload уже переданы пользовательские поля — аккуратно сохраним их
        init_status = str(payload.get("user_status") or "").strip()
        if init_status in VALID_USER_STATUSES and init_status != "new":
            self.update_user_feedback(vid, init_status, feedback_reason=str(payload.get("feedback_reason") or ""))
        if payload.get("dialog_log") or payload.get("user_notes"):
            self.update_vacancy_dialog(
                vid,
                str(payload.get("dialog_log") or ""),
                str(payload.get("user_notes") or ""),
            )
        if payload.get("deep_audit_json"):
            self.update_deep_audit(vid, payload["deep_audit_json"])
        saved = self.get_vacancy_by_id(vid)
        assert saved is not None
        return saved

    def sync_profiles(self, profiles: Sequence[Any]) -> None:
        """Синхронизирует метаданные профилей (и стартовые learning_rules) из конфига в БД, не удаляя вакансии."""
        now_iso = self._now_iso()
        rules_to_sync: list[tuple[str, list[Any]]] = []
        with self._connect() as conn:
            for p in profiles:
                pid = str(getattr(p, "id", "") or "").strip()
                if not pid:
                    continue
                name = str(getattr(p, "name", "") or pid).strip()
                enabled = 1 if bool(getattr(p, "enabled", True)) else 0
                email = str(getattr(p, "email", "") or "").strip()
                portfolio_url = str(getattr(p, "portfolio_url", "") or "").strip()
                telegram_contact = str(getattr(p, "telegram_contact", "") or "").strip()
                whatsapp_contact = str(getattr(p, "whatsapp_contact", "") or "").strip()
                salary_expectation = str(getattr(p, "salary_expectation", "") or "").strip()
                langs_obj = getattr(p, "languages", None)
                languages_json = (
                    json.dumps(langs_obj, ensure_ascii=False)
                    if isinstance(langs_obj, dict) and langs_obj
                    else ""
                )
                excl_obj = getattr(p, "excluded_projects_for_letters", None)
                excluded_projects_json = (
                    json.dumps(list(excl_obj), ensure_ascii=False)
                    if isinstance(excl_obj, (list, tuple)) and excl_obj
                    else ""
                )
                non_target_obj = getattr(p, "non_target_roles", None)
                non_target_roles_json = (
                    json.dumps(list(non_target_obj), ensure_ascii=False)
                    if isinstance(non_target_obj, (list, tuple)) and non_target_obj
                    else ""
                )
                search_obj = getattr(p, "search", None)
                bl_obj = getattr(search_obj, "company_blacklist", None) if search_obj is not None else None
                company_blacklist_json = (
                    json.dumps(list(bl_obj), ensure_ascii=False)
                    if isinstance(bl_obj, (list, tuple)) and bl_obj
                    else ""
                )
                honesty_rules = str(getattr(p, "honesty_rules", "") or "").strip()
                projects_bank = str(getattr(p, "projects_bank", "") or "").strip()
                st_obj = getattr(p, "skill_tiers", None)
                skill_tiers_json = (
                    json.dumps(st_obj.model_dump(mode="json"), ensure_ascii=False)
                    if st_obj is not None and hasattr(st_obj, "model_dump")
                    else ""
                )
                real_cases = str(getattr(p, "real_cases", "") or "").strip()
                scoring_obj = getattr(p, "scoring", None)
                min_score = int(getattr(scoring_obj, "min_score", 60) if scoring_obj is not None else 60)
                conn.execute(
                    """
                    INSERT INTO profiles (
                        id, name, enabled, email, portfolio_url, telegram_contact, whatsapp_contact,
                        salary_expectation, languages_json, excluded_projects_json, non_target_roles_json,
                        company_blacklist_json, honesty_rules, projects_bank, skill_tiers_json, real_cases,
                        min_score, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        name = excluded.name,
                        enabled = excluded.enabled,
                        email = excluded.email,
                        portfolio_url = excluded.portfolio_url,
                        telegram_contact = excluded.telegram_contact,
                        whatsapp_contact = excluded.whatsapp_contact,
                        salary_expectation = excluded.salary_expectation,
                        languages_json = excluded.languages_json,
                        excluded_projects_json = excluded.excluded_projects_json,
                        non_target_roles_json = excluded.non_target_roles_json,
                        company_blacklist_json = excluded.company_blacklist_json,
                        honesty_rules = excluded.honesty_rules,
                        projects_bank = excluded.projects_bank,
                        skill_tiers_json = excluded.skill_tiers_json,
                        real_cases = excluded.real_cases,
                        min_score = excluded.min_score,
                        updated_at = excluded.updated_at
                    """,
                    (
                        pid,
                        name,
                        enabled,
                        email,
                        portfolio_url,
                        telegram_contact,
                        whatsapp_contact,
                        salary_expectation,
                        languages_json,
                        excluded_projects_json,
                        non_target_roles_json,
                        company_blacklist_json,
                        honesty_rules,
                        projects_bank,
                        skill_tiers_json,
                        real_cases,
                        min_score,
                        now_iso,
                    ),
                )
                p_rules = getattr(p, "learning_rules", None)
                if isinstance(p_rules, list) and p_rules:
                    rules_to_sync.append((pid, p_rules))

        for pid, p_rules in rules_to_sync:
            self.sync_profile_learning_rules(pid, p_rules)

    def list_profiles(self) -> list[dict[str, Any]]:
        """Возвращает сохранённые профили из БД (и известные profile_id из таблицы vacancies)."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM profiles ORDER BY id ASC").fetchall()
            by_id: dict[str, dict[str, Any]] = {}
            for r in rows:
                d = dict(r)
                d["enabled"] = bool(d.get("enabled", 1))
                by_id[str(d["id"])] = d
            vac_pids = conn.execute("SELECT DISTINCT profile_id FROM vacancies").fetchall()
            for vr in vac_pids:
                vpid = str(vr[0] or "").strip()
                if vpid and vpid not in by_id:
                    by_id[vpid] = {
                        "id": vpid,
                        "name": vpid,
                        "enabled": False,
                        "email": "",
                        "portfolio_url": "",
                        "telegram_contact": "",
                        "whatsapp_contact": "",
                        "salary_expectation": "",
                        "languages_json": "",
                        "excluded_projects_json": "",
                        "non_target_roles_json": "",
                        "company_blacklist_json": "",
                        "honesty_rules": "",
                        "projects_bank": "",
                        "min_score": 60,
                        "updated_at": "",
                    }
            return list(by_id.values())

    # --- База правил самообучения (learning_rules) ---

    def _enrich_rule_row(self, row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        d["enabled"] = bool(d.get("enabled", 1))
        orig = str(d.get("origin") or "manual").strip().lower()
        d["origin"] = orig if orig in VALID_LEARNING_ORIGINS else "manual"
        d["updated_at"] = str(d.get("updated_at") or d.get("created_at") or "")
        return d

    def add_learning_rule(
        self,
        profile_id: str,
        rule_text: str,
        *,
        scope: str = "all",
        source_vacancy_id: int | None = None,
        enabled: bool = True,
        origin: str = "manual",
    ) -> dict[str, Any]:
        """Добавляет правило обучения (идемпотентно по profile_id + scope + тексту) и возвращает запись."""
        pid = str(profile_id or "default").strip() or "default"
        clean_text = re.sub(r"\s+", " ", str(rule_text or "")).strip()[:600]
        if not clean_text:
            raise ValueError("Текст правила обучения не может быть пустым.")
        clean_scope = str(scope or "all").strip().lower()
        if clean_scope not in VALID_LEARNING_SCOPES:
            raise ValueError(
                f"Недопустимая область правила '{scope}'. Допустимые: {', '.join(VALID_LEARNING_SCOPES)}"
            )
        clean_origin = str(origin or "manual").strip().lower()
        if clean_origin not in VALID_LEARNING_ORIGINS:
            clean_origin = "manual"
        src_vid = int(source_vacancy_id) if (source_vacancy_id is not None and str(source_vacancy_id).isdigit()) else None
        enabled_int = 1 if bool(enabled) else 0
        now_iso = self._now_iso()

        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT * FROM learning_rules
                WHERE profile_id = ? AND scope = ? AND py_lower(rule_text) = ?
                ORDER BY id DESC LIMIT 1
                """,
                (pid, clean_scope, clean_text.lower()),
            ).fetchone()
            if existing is not None:
                return self._enrich_rule_row(existing)
            cur = conn.execute(
                """
                INSERT INTO learning_rules (
                    profile_id, scope, rule_text, source_vacancy_id, enabled, origin, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, clean_scope, clean_text, src_vid, enabled_int, clean_origin, now_iso, now_iso),
            )
            row = conn.execute("SELECT * FROM learning_rules WHERE id = ?", (int(cur.lastrowid),)).fetchone()
            assert row is not None
            return self._enrich_rule_row(row)

    def list_learning_rules(
        self,
        profile_id: str | None = None,
        *,
        scope: str | None = None,
        enabled_only: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Возвращает правила обучения профиля (с фильтрацией по scope и enabled)."""
        clauses = ["1=1"]
        params: list[Any] = []
        if profile_id:
            clauses.append("profile_id = ?")
            params.append(str(profile_id).strip())
        if enabled_only:
            clauses.append("enabled = 1")
        if scope and scope != "all":
            sc = str(scope).strip().lower()
            if sc in VALID_LEARNING_SCOPES:
                clauses.append("scope IN (?, 'all')")
                params.append(sc)
        params.append(max(1, min(200, int(limit))))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM learning_rules
                WHERE {' AND '.join(clauses)}
                ORDER BY id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [self._enrich_rule_row(r) for r in rows]

    def update_learning_rule(
        self,
        rule_id: int,
        *,
        rule_text: str | None = None,
        scope: str | None = None,
        enabled: bool | None = None,
        origin: str | None = None,
    ) -> dict[str, Any] | None:
        """Обновляет текст, область применения, origin или статус enabled правила обучения."""
        sets: list[str] = []
        params: list[Any] = []
        if rule_text is not None:
            clean = re.sub(r"\s+", " ", str(rule_text)).strip()[:600]
            if not clean:
                raise ValueError("Текст правила обучения не может быть пустым.")
            sets.append("rule_text = ?")
            params.append(clean)
        if scope is not None:
            sc = str(scope).strip().lower()
            if sc not in VALID_LEARNING_SCOPES:
                raise ValueError(
                    f"Недопустимая область правила '{scope}'. Допустимые: {', '.join(VALID_LEARNING_SCOPES)}"
                )
            sets.append("scope = ?")
            params.append(sc)
        if enabled is not None:
            sets.append("enabled = ?")
            params.append(1 if bool(enabled) else 0)
        if origin is not None:
            orig = str(origin).strip().lower()
            if orig in VALID_LEARNING_ORIGINS:
                sets.append("origin = ?")
                params.append(orig)
        if not sets:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM learning_rules WHERE id = ?", (int(rule_id),)).fetchone()
                return self._enrich_rule_row(row) if row else None
        sets.append("updated_at = ?")
        params.append(self._now_iso())
        params.append(int(rule_id))
        with self._connect() as conn:
            conn.execute(f"UPDATE learning_rules SET {', '.join(sets)} WHERE id = ?", params)
            row = conn.execute("SELECT * FROM learning_rules WHERE id = ?", (int(rule_id),)).fetchone()
            return self._enrich_rule_row(row) if row else None

    def delete_learning_rule(self, rule_id: int) -> bool:
        """Удаляет правило обучения по id."""
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM learning_rules WHERE id = ?", (int(rule_id),))
            return cur.rowcount > 0

    def sync_profile_learning_rules(self, profile_id: str, rules: Sequence[Any]) -> int:
        """Идемпотентно добавляет стартовые/профильные правила из YAML в таблицу learning_rules."""
        pid = str(profile_id or "default").strip() or "default"
        added = 0
        for item in rules:
            if isinstance(item, dict):
                txt = str(item.get("rule_text") or "").strip()
                sc = str(item.get("scope") or "all").strip().lower()
                en = bool(item.get("enabled", True))
                orig = str(item.get("origin") or "manual").strip().lower()
            else:
                txt = str(getattr(item, "rule_text", "") or "").strip()
                sc = str(getattr(item, "scope", "all") or "all").strip().lower()
                en = bool(getattr(item, "enabled", True))
                orig = str(getattr(item, "origin", "manual") or "manual").strip().lower()
            if not txt:
                continue
            if sc not in VALID_LEARNING_SCOPES:
                sc = "all"
            if orig not in VALID_LEARNING_ORIGINS:
                orig = "manual"
            before = len(self.list_learning_rules(pid, limit=200))
            self.add_learning_rule(pid, txt, scope=sc, enabled=en, origin=orig)
            after = len(self.list_learning_rules(pid, limit=200))
            if after > before:
                added += 1
        return added

    # --- Эталонные письма пользователя (letter_examples) ---

    def save_letter_example(
        self,
        profile_id: str,
        *,
        golden_letter: str,
        vacancy_id: int | None = None,
        vacancy_title: str = "",
        company: str = "",
        source: str = "",
        keywords_text: str = "",
        original_draft: str = "",
        learned_summary: str = "",
    ) -> dict[str, Any]:
        """Сохраняет или обновляет (по profile_id + vacancy_id) эталонное письмо пользователя."""
        pid = str(profile_id or "default").strip() or "default"
        clean_golden = str(golden_letter or "").replace("\r\n", "\n").replace("\r", "\n").strip()[:6000]
        if not clean_golden:
            raise ValueError("Текст эталонного письма не может быть пустым.")
        vid = int(vacancy_id) if (vacancy_id is not None and str(vacancy_id).isdigit()) else None
        clean_title = str(vacancy_title or "").strip()[:300]
        clean_comp = str(company or "").strip()[:200]
        clean_src = str(source or "").strip()[:100]
        clean_kw = str(keywords_text or "").strip()[:1500]
        clean_orig = str(original_draft or "").replace("\r\n", "\n").replace("\r", "\n").strip()[:6000]
        clean_sum = str(learned_summary or "").strip()[:1000]
        now_iso = self._now_iso()

        with self._connect() as conn:
            existing_row = None
            if vid is not None:
                existing_row = conn.execute(
                    """
                    SELECT * FROM letter_examples
                    WHERE profile_id = ? AND vacancy_id = ?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (pid, vid),
                ).fetchone()
            if existing_row is not None:
                ex_id = int(existing_row["id"])
                eff_orig = clean_orig if clean_orig else str(existing_row["original_draft"] or "")
                eff_title = clean_title if clean_title else str(existing_row["vacancy_title"] or "")
                eff_comp = clean_comp if clean_comp else str(existing_row["company"] or "")
                eff_src = clean_src if clean_src else str(existing_row["source"] or "")
                eff_kw = clean_kw if clean_kw else str(existing_row["keywords_text"] or "")
                conn.execute(
                    """
                    UPDATE letter_examples
                    SET vacancy_title = ?, company = ?, source = ?, keywords_text = ?,
                        original_draft = ?, golden_letter = ?, learned_summary = ?, created_at = ?
                    WHERE id = ?
                    """,
                    (eff_title, eff_comp, eff_src, eff_kw, eff_orig, clean_golden, clean_sum, now_iso, ex_id),
                )
                row = conn.execute("SELECT * FROM letter_examples WHERE id = ?", (ex_id,)).fetchone()
                assert row is not None
                return dict(row)

            cur = conn.execute(
                """
                INSERT INTO letter_examples (
                    profile_id, vacancy_id, vacancy_title, company, source,
                    keywords_text, original_draft, golden_letter, learned_summary, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, vid, clean_title, clean_comp, clean_src, clean_kw, clean_orig, clean_golden, clean_sum, now_iso),
            )
            row = conn.execute("SELECT * FROM letter_examples WHERE id = ?", (int(cur.lastrowid),)).fetchone()
            assert row is not None
            return dict(row)

    def list_letter_examples(
        self,
        profile_id: str | None = None,
        *,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Возвращает сохранённые эталонные письма (по убыванию id)."""
        clauses = ["1=1"]
        params: list[Any] = []
        if profile_id:
            clauses.append("profile_id = ?")
            params.append(str(profile_id).strip())
        params.append(max(1, min(200, int(limit))))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM letter_examples
                WHERE {' AND '.join(clauses)}
                ORDER BY id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_letter_example(self, example_id: int) -> bool:
        """Удаляет эталонное письмо по id."""
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM letter_examples WHERE id = ?", (int(example_id),))
            return cur.rowcount > 0

    # --- История пользовательских решений и счётчик авто-рефлексии ---

    def get_decided_vacancies(
        self,
        profile_id: str,
        *,
        limit: int = 250,
    ) -> list[dict[str, Any]]:
        """Возвращает вакансии профиля с явным решением пользователя (applied/interview/offer/rejected/irrelevant/skipped)."""
        pid = str(profile_id or "default").strip() or "default"
        lim = max(1, min(500, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, profile_id, source, title, company, salary, location, score,
                       summary, pros, cons, red_flags, description,
                       status, user_status, user_stage, user_feedback, feedback_reason, user_notes,
                       updated_at, created_at
                FROM vacancies
                WHERE profile_id = ?
                  AND (
                        user_status IN ('applied', 'interview', 'offer', 'rejected', 'irrelevant', 'skipped')
                     OR (status = 'skipped' AND (user_feedback < 0 OR TRIM(COALESCE(feedback_reason, '')) != ''))
                  )
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (pid, lim),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_unreflected_feedback_count(self, profile_id: str) -> int:
        key = f"unreflected_feedback_count_{str(profile_id or 'default').strip() or 'default'}"
        raw = self.get_bot_state(key, "0")
        try:
            return max(0, int(raw or 0))
        except (TypeError, ValueError):
            return 0

    def increment_unreflected_feedback_count(self, profile_id: str, delta: int = 1) -> int:
        pid = str(profile_id or "default").strip() or "default"
        key = f"unreflected_feedback_count_{pid}"
        now_iso = self._now_iso()
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,)).fetchone()
            try:
                cur_val = max(0, int(row["value"])) if row else 0
            except (TypeError, ValueError):
                cur_val = 0
            new_val = max(0, cur_val + int(delta))
            conn.execute(
                """
                INSERT INTO bot_state (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, str(new_val), now_iso),
            )
            return new_val

    def reset_unreflected_feedback_count(self, profile_id: str) -> None:
        pid = str(profile_id or "default").strip() or "default"
        now_iso = self._now_iso()
        self.set_bot_state(f"unreflected_feedback_count_{pid}", "0")
        self.set_bot_state(f"last_auto_reflection_at_{pid}", now_iso)

    def enqueue_pending_vacancies(self, profile_id: str, vacancies_data: Sequence[dict[str, Any]]) -> int:
        """Гарантированно сохраняет неоценённые вакансии в очередь (status='pending') без перезаписи уже существующих."""
        if not vacancies_data:
            return 0
        now_iso = self._now_iso()
        inserted = 0
        with self._connect() as conn:
            for data in vacancies_data:
                title = str(data.get("title") or "Без названия")
                company = str(data.get("company") or "Не указана")
                fp = make_fingerprint(title, company)
                n_title = normalize_title(title)
                n_comp = normalize_company(company)
                cur = conn.execute(
                    """
                    INSERT INTO vacancies (
                        profile_id, source, external_id, fingerprint, norm_title, norm_company,
                        title, company, salary, salary_min_norm, salary_max_norm, salary_currency,
                        location, url, published_at, description, contacts, has_test,
                        status, score, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?)
                    ON CONFLICT(profile_id, source, external_id) DO NOTHING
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
                        1 if bool(data.get("has_test")) else 0,
                        str(data.get("created_at") or now_iso),
                        now_iso,
                    ),
                )
                if cur.rowcount > 0:
                    inserted += 1
        return inserted

    def get_pending_scoring_candidates(self, profile_id: str, limit: int = 300) -> list[dict[str, Any]]:
        """Возвращает неоценённые вакансии из гарантированной очереди БД (status='pending')."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM vacancies
                WHERE profile_id = ? AND status = 'pending'
                ORDER BY id ASC
                LIMIT ?
                """,
                (profile_id, max(1, int(limit))),
            ).fetchall()
            return [dict(r) for r in rows]

    def count_pending_scoring(self, profile_id: str | None = None) -> int:
        with self._connect() as conn:
            if profile_id:
                row = conn.execute(
                    "SELECT COUNT(*) FROM vacancies WHERE profile_id = ? AND status = 'pending'",
                    (profile_id,),
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) FROM vacancies WHERE status = 'pending'").fetchone()
            return int(row[0] or 0)

    def get_missing_cover_letter_candidates(
        self,
        profile_id: str,
        min_score: int,
        limit: int = 20,
        *,
        strict_precheck: bool = True,
    ) -> list[dict[str, Any]]:
        """Возвращает подходящие вакансии (score >= min_score), у которых ещё не сгенерировано письмо."""
        audit_clause = (
            "AND py_audit_verdict(deep_audit_json) NOT IN ('suspicious', 'high_risk')"
            if strict_precheck
            else "AND py_audit_verdict(deep_audit_json) != 'high_risk'"
        )
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM vacancies
                WHERE profile_id = ?
                  AND status IN ('scored', 'new')
                  AND score >= ?
                  AND TRIM(COALESCE(cover_letter, '')) = ''
                  AND COALESCE(has_test, 0) = 0
                  AND user_stage != 'hidden'
                  AND user_status != 'irrelevant'
                  {audit_clause}
                ORDER BY score DESC, id DESC
                LIMIT ?
                """,
                (profile_id, int(min_score), max(1, int(limit))),
            ).fetchall()
            return [_enrich_row(r) for r in rows]

    def list_vacancies(
        self,
        profile_id: str | None = None,
        user_status: str | None = None,
        min_score: int | None = None,
        source: str | None = None,
        search: str | None = None,
        audit_verdict: str | None = None,
        strict_precheck: bool = True,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Возвращает карточки вакансий (без status='skipped'/'pending'), счётчики воронки и предпроверки."""
        base_clauses = ["status NOT IN ('skipped', 'pending')"]
        base_params: list[Any] = []
        if profile_id:
            base_clauses.append("profile_id = ?")
            base_params.append(profile_id)

        base_where = " AND ".join(base_clauses)
        counts: dict[str, int] = {"all": 0, **{st: 0 for st in VALID_USER_STATUSES}}
        audit_counts: dict[str, int] = {"clean": 0, "suspicious": 0, "high_risk": 0, "unchecked": 0}

        with self._connect() as conn:
            cnt_rows = conn.execute(
                f"SELECT user_status, COUNT(*) AS cnt FROM vacancies WHERE {base_where} GROUP BY user_status",
                base_params,
            ).fetchall()
            for r in cnt_rows:
                st = str(r["user_status"] or "new")
                c = int(r["cnt"] or 0)
                counts["all"] += c
                if st in counts:
                    counts[st] += c

            verdict_rows = conn.execute(
                f"""
                SELECT py_audit_verdict(deep_audit_json) AS verdict, COUNT(*) AS cnt
                FROM vacancies
                WHERE {base_where}
                GROUP BY verdict
                """,
                base_params,
            ).fetchall()
            for r in verdict_rows:
                v = str(r["verdict"] or "")
                c = int(r["cnt"] or 0)
                if v in audit_counts:
                    audit_counts[v] += c
                else:
                    audit_counts["unchecked"] += c

            src_rows = conn.execute(
                f"""
                SELECT DISTINCT
                    CASE WHEN instr(source, ':') > 0 THEN substr(source, 1, instr(source, ':') - 1) ELSE source END AS src_group
                FROM vacancies
                WHERE {base_where}
                ORDER BY src_group ASC
                """,
                base_params,
            ).fetchall()
            available_sources = [str(r["src_group"]) for r in src_rows if r["src_group"]]

            clauses = list(base_clauses)
            params = list(base_params)
            if user_status and user_status != "all":
                st_norm = str(user_status).strip().lower()
                if st_norm == "in_progress":
                    status_group = ["interview", "offer"]
                elif st_norm == "archive":
                    status_group = ["rejected", "irrelevant"]
                elif "," in st_norm:
                    status_group = [s.strip() for s in st_norm.split(",") if s.strip() in VALID_USER_STATUSES]
                else:
                    status_group = [st_norm]
                if len(status_group) == 1:
                    clauses.append("user_status = ?")
                    params.append(status_group[0])
                elif len(status_group) > 1:
                    ph = ",".join("?" for _ in status_group)
                    clauses.append(f"user_status IN ({ph})")
                    params.extend(status_group)
            if min_score is not None and int(min_score) > 0:
                clauses.append("score >= ?")
                params.append(int(min_score))
            if source and source != "all":
                clauses.append("(source = ? OR source LIKE ?)")
                params.extend([source, f"{source}:%"])

            av = str(audit_verdict or "").strip().lower()
            if av in ("clean", "suspicious", "high_risk"):
                clauses.append("py_audit_verdict(deep_audit_json) = ?")
                params.append(av)
            elif av in ("flagged", "suspicious_or_risk", "rejected_precheck"):
                clauses.append("py_audit_verdict(deep_audit_json) IN ('suspicious', 'high_risk')")
            elif av in ("passed", "trusted"):
                if strict_precheck:
                    clauses.append("py_audit_verdict(deep_audit_json) NOT IN ('suspicious', 'high_risk')")
                else:
                    clauses.append("py_audit_verdict(deep_audit_json) != 'high_risk'")

            if search and search.strip():
                like = f"%{search.strip().lower()}%"
                clauses.append(
                    "(py_lower(title) LIKE ? OR py_lower(company) LIKE ? OR py_lower(summary) LIKE ? "
                    "OR py_lower(description) LIKE ? OR py_lower(user_notes) LIKE ? "
                    "OR py_lower(dialog_log) LIKE ? OR py_lower(feedback_reason) LIKE ?)"
                )
                params.extend([like, like, like, like, like, like, like])

            params.append(max(1, min(1000, int(limit))))
            rows = conn.execute(
                f"""
                SELECT * FROM vacancies
                WHERE {' AND '.join(clauses)}
                ORDER BY score DESC, id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            items = [_enrich_row(r) for r in rows]

        return {
            "items": items,
            "counts": counts,
            "audit_counts": audit_counts,
            "suspicious_count": audit_counts["suspicious"],
            "high_risk_count": audit_counts["high_risk"],
            "flagged_count": audit_counts["suspicious"] + audit_counts["high_risk"],
            "sources": available_sources,
            "total": counts["all"],
        }

    def update_user_feedback(
        self,
        vacancy_id_or_url: int | str,
        user_status: str,
        feedback_reason: str | None = None,
    ) -> dict[str, Any] | None:
        """Обновляет user_status, feedback_reason, updated_at и applied_at (при первом 'applied')."""
        if user_status == "skipped":
            user_status = "irrelevant"
        if user_status not in VALID_USER_STATUSES:
            raise ValueError(
                f"Недопустимый статус '{user_status}'. Допустимые: {', '.join(VALID_USER_STATUSES)}"
            )
        now_iso = self._now_iso()
        stage_mirror = "hidden" if user_status == "irrelevant" else user_status
        if user_status in ("saved", "applied", "interview", "offer"):
            fb_val = 1
        elif user_status == "irrelevant":
            fb_val = -1
        else:
            fb_val = 0

        should_inc_reflection = False
        prof_id_for_inc = "default"
        with self._connect() as conn:
            vid = self._resolve_vacancy_id(conn, vacancy_id_or_url)
            if vid is None:
                return None

            prev_row = conn.execute(
                "SELECT profile_id, user_status FROM vacancies WHERE id = ?",
                (vid,),
            ).fetchone()
            prev_status = str(prev_row["user_status"] or "new") if prev_row else "new"
            prof_id_for_inc = str(prev_row["profile_id"] or "default") if prev_row else "default"

            sets = [
                "user_status = ?",
                "user_stage = ?",
                "user_feedback = ?",
                "updated_at = ?",
            ]
            params: list[Any] = [user_status, stage_mirror, fb_val, now_iso]

            if feedback_reason is not None:
                sets.append("feedback_reason = ?")
                params.append(str(feedback_reason).strip()[:500])

            if user_status == "applied":
                sets.append("applied_at = CASE WHEN applied_at IS NULL OR applied_at = '' THEN ? ELSE applied_at END")
                params.append(now_iso)

            params.append(vid)
            conn.execute(f"UPDATE vacancies SET {', '.join(sets)} WHERE id = ?", params)
            if user_status in ("applied", "interview", "offer", "rejected", "irrelevant") and user_status != prev_status:
                should_inc_reflection = True
            row = conn.execute("SELECT * FROM vacancies WHERE id = ?", (vid,)).fetchone()
            enriched = _enrich_row(row) if row else None

        if should_inc_reflection:
            self.increment_unreflected_feedback_count(prof_id_for_inc, 1)
        return enriched

    def update_vacancy_dialog(
        self,
        vacancy_id_or_url: int | str,
        dialog_log: str,
        user_notes: str,
    ) -> dict[str, Any] | None:
        """Сохраняет переписку с работодателем (dialog_log) и личные заметки (user_notes)."""
        now_iso = self._now_iso()
        with self._connect() as conn:
            vid = self._resolve_vacancy_id(conn, vacancy_id_or_url)
            if vid is None:
                return None
            conn.execute(
                """
                UPDATE vacancies
                SET dialog_log = ?, user_notes = ?, updated_at = ?
                WHERE id = ?
                """,
                (str(dialog_log or "")[:50000], str(user_notes or "")[:10000], now_iso, vid),
            )
            row = conn.execute("SELECT * FROM vacancies WHERE id = ?", (vid,)).fetchone()
            return _enrich_row(row) if row else None

    def update_deep_audit(
        self,
        vacancy_id_or_url: int | str,
        audit_data: dict[str, Any] | str,
        *,
        description: str | None = None,
    ) -> dict[str, Any] | None:
        """Сохраняет JSON-результат глубокого аудита (deep_audit_json), чек-лист отклика, предупреждения и при необходимости описание."""
        raw_json = _serialize_deep_audit(audit_data)
        checklist = extract_apply_checklist(None, audit_data)
        has_cl = 1 if checklist else 0
        cl_json = _serialize_apply_checklist(checklist)
        warns = extract_letter_warnings(None, audit_data)
        warns_json = _serialize_letter_warnings(warns)
        audit_letter = ""
        if isinstance(audit_data, dict):
            audit_letter = str(audit_data.get("honest_cover_letter") or audit_data.get("cover_letter") or "").strip()

        now_iso = self._now_iso()
        with self._connect() as conn:
            vid = self._resolve_vacancy_id(conn, vacancy_id_or_url)
            if vid is None:
                return None
            if description and description.strip():
                conn.execute(
                    """
                    UPDATE vacancies
                    SET deep_audit_json = ?,
                        has_apply_checklist = CASE WHEN ? != 0 THEN ? ELSE has_apply_checklist END,
                        apply_checklist_json = CASE WHEN ? != '' THEN ? ELSE apply_checklist_json END,
                        letter_warnings_json = ?,
                        original_cover_letter = CASE WHEN original_cover_letter = '' AND ? != '' THEN ? ELSE original_cover_letter END,
                        description = CASE WHEN length(?) > length(description) THEN ? ELSE description END,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        raw_json[:30000],
                        has_cl,
                        has_cl,
                        cl_json,
                        cl_json,
                        warns_json,
                        audit_letter[:5000],
                        audit_letter[:5000],
                        description.strip(),
                        description.strip(),
                        now_iso,
                        vid,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE vacancies
                    SET deep_audit_json = ?,
                        has_apply_checklist = CASE WHEN ? != 0 THEN ? ELSE has_apply_checklist END,
                        apply_checklist_json = CASE WHEN ? != '' THEN ? ELSE apply_checklist_json END,
                        letter_warnings_json = ?,
                        original_cover_letter = CASE WHEN original_cover_letter = '' AND ? != '' THEN ? ELSE original_cover_letter END,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        raw_json[:30000],
                        has_cl,
                        has_cl,
                        cl_json,
                        cl_json,
                        warns_json,
                        audit_letter[:5000],
                        audit_letter[:5000],
                        now_iso,
                        vid,
                    ),
                )
            row = conn.execute("SELECT * FROM vacancies WHERE id = ?", (vid,)).fetchone()
            return _enrich_row(row) if row else None

    def set_vacancy_cover_letter(
        self,
        vacancy_id_or_url: int | str,
        cover_letter: str,
        *,
        has_apply_checklist: bool | None = None,
        apply_checklist: list[str] | None = None,
        letter_warnings: list[str] | None = None,
        description: str | None = None,
        cover_letter_model: str | None = None,
        is_bot_draft: bool = False,
        original_cover_letter: str | None = None,
    ) -> dict[str, Any] | None:
        """Обновляет сопроводительное письмо (сохраняя original_cover_letter для чистого diff) и возвращает запись."""
        now_iso = self._now_iso()
        with self._connect() as conn:
            vid = self._resolve_vacancy_id(conn, vacancy_id_or_url)
            if vid is None:
                return None
            cur_row = conn.execute(
                "SELECT cover_letter, original_cover_letter, deep_audit_json FROM vacancies WHERE id = ?",
                (vid,),
            ).fetchone()
            prev_letter = str(cur_row["cover_letter"] or "").strip() if cur_row else ""
            prev_orig = str(cur_row["original_cover_letter"] or "").strip() if cur_row else ""

            sets = ["cover_letter = ?", "updated_at = ?"]
            clean_letter = str(cover_letter or "").replace("\r\n", "\n").replace("\r", "\n").strip()[:5000]
            params: list[Any] = [clean_letter, now_iso]

            if original_cover_letter is not None:
                clean_orig = str(original_cover_letter).replace("\r\n", "\n").replace("\r", "\n").strip()[:5000]
                sets.append("original_cover_letter = ?")
                params.append(clean_orig)
            elif is_bot_draft:
                sets.append("original_cover_letter = ?")
                params.append(clean_letter)
            elif not prev_orig and prev_letter:
                sets.append("original_cover_letter = ?")
                params.append(prev_letter[:5000])

            if cover_letter_model is not None and str(cover_letter_model).strip():
                sets.append("cover_letter_model = ?")
                params.append(str(cover_letter_model).strip()[:160])

            if letter_warnings is not None:
                sets.append("letter_warnings_json = ?")
                params.append(_serialize_letter_warnings(letter_warnings))

            need_audit_sync = (
                apply_checklist is not None
                or has_apply_checklist is not None
                or letter_warnings is not None
            )
            if apply_checklist is not None or has_apply_checklist is not None:
                cl_items = extract_apply_checklist(apply_checklist)
                cl_flag = 1 if (bool(has_apply_checklist) or bool(cl_items)) else 0
                sets.extend(["has_apply_checklist = ?", "apply_checklist_json = ?"])
                params.extend([cl_flag, _serialize_apply_checklist(cl_items)])
            else:
                cl_items = None

            if need_audit_sync and cur_row and cur_row["deep_audit_json"]:
                try:
                    audit_obj = json.loads(cur_row["deep_audit_json"])
                    if isinstance(audit_obj, dict):
                        if cl_items is not None:
                            audit_obj["application_requirements"] = cl_items
                        if letter_warnings is not None:
                            audit_obj["letter_warnings"] = extract_letter_warnings(letter_warnings)
                        audit_obj["honest_cover_letter"] = clean_letter
                        sets.append("deep_audit_json = ?")
                        params.append(_serialize_deep_audit(audit_obj))
                except Exception:
                    pass

            if description and description.strip():
                sets.append("description = CASE WHEN length(?) > length(description) THEN ? ELSE description END")
                params.extend([description.strip(), description.strip()])

            params.append(vid)
            conn.execute(f"UPDATE vacancies SET {', '.join(sets)} WHERE id = ?", params)
            row = conn.execute("SELECT * FROM vacancies WHERE id = ?", (vid,)).fetchone()
            return _enrich_row(row) if row else None

    # --- Очереди доставки и повторного анализа ---

    def get_retry_candidates(
        self,
        profile_id: str,
        max_attempts: int = 3,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        effective_max = max(int(max_attempts or 3), 10)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM vacancies
                WHERE profile_id = ? AND status = 'ai_error' AND ai_attempts < ?
                ORDER BY updated_at ASC
                LIMIT ?
                """,
                (profile_id, effective_max, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_pending_telegram(
        self,
        profile_id: str,
        min_score: int,
        limit: int = 10,
        *,
        strict_precheck: bool = True,
    ) -> list[dict[str, Any]]:
        audit_clause = (
            "AND py_audit_verdict(deep_audit_json) NOT IN ('suspicious', 'high_risk')"
            if strict_precheck
            else "AND py_audit_verdict(deep_audit_json) != 'high_risk'"
        )
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM vacancies
                WHERE profile_id = ?
                  AND status IN ('scored', 'new')
                  AND score >= ?
                  AND sent_to_telegram = 0
                  AND user_stage != 'hidden'
                  AND user_status != 'irrelevant'
                  {audit_clause}
                ORDER BY score DESC, created_at DESC
                LIMIT ?
                """,
                (profile_id, min_score, limit),
            ).fetchall()
            return [_enrich_row(r) for r in rows]

    def count_pending_telegram(
        self,
        profile_id: str,
        min_score: int,
        *,
        strict_precheck: bool = True,
    ) -> int:
        audit_clause = (
            "AND py_audit_verdict(deep_audit_json) NOT IN ('suspicious', 'high_risk')"
            if strict_precheck
            else "AND py_audit_verdict(deep_audit_json) != 'high_risk'"
        )
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT COUNT(*) FROM vacancies
                WHERE profile_id = ?
                  AND status = 'scored'
                  AND score >= ?
                  AND sent_to_telegram = 0
                  AND user_stage != 'hidden'
                  AND user_status != 'irrelevant'
                  {audit_clause}
                """,
                (profile_id, min_score),
            ).fetchone()
            return int(row[0])

    def get_pending_sheets(
        self,
        profile_id: str,
        min_score: int,
        limit: int = 200,
        *,
        strict_precheck: bool = True,
    ) -> list[dict[str, Any]]:
        audit_clause = (
            "AND py_audit_verdict(deep_audit_json) NOT IN ('suspicious', 'high_risk')"
            if strict_precheck
            else "AND py_audit_verdict(deep_audit_json) != 'high_risk'"
        )
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM vacancies
                WHERE profile_id = ?
                  AND status IN ('scored', 'new')
                  AND score >= ?
                  AND exported_to_sheets = 0
                  {audit_clause}
                ORDER BY score DESC, created_at ASC
                LIMIT ?
                """,
                (profile_id, min_score, limit),
            ).fetchall()
            return [_enrich_row(r) for r in rows]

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
        now_iso = self._now_iso()
        status_mirror = "irrelevant" if stage == "hidden" else stage
        sets = ["user_stage = ?", "user_status = ?", "updated_at = ?"]
        params: list[Any] = [stage, status_mirror, now_iso]
        if stage == "applied":
            sets.append("applied_at = CASE WHEN applied_at IS NULL OR applied_at = '' THEN ? ELSE applied_at END")
            params.append(now_iso)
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
        should_inc_reflection = False
        prof_id_for_inc = "default"
        with self._connect() as conn:
            prev_row = conn.execute(
                "SELECT profile_id, user_status FROM vacancies WHERE id = ?",
                (vacancy_id,),
            ).fetchone()
            prev_status = str(prev_row["user_status"] or "new") if prev_row else "new"
            prof_id_for_inc = str(prev_row["profile_id"] or "default") if prev_row else "default"
            cur = conn.execute(f"UPDATE vacancies SET {', '.join(sets)} WHERE id = ?", params)
            changed = cur.rowcount > 0
            if changed and status_mirror in ("applied", "interview", "offer", "rejected", "irrelevant") and status_mirror != prev_status:
                should_inc_reflection = True
        if should_inc_reflection:
            self.increment_unreflected_feedback_count(prof_id_for_inc, 1)
        return changed

    def set_user_feedback(self, vacancy_id: int, feedback: int) -> bool:
        fb = max(-1, min(1, int(feedback)))
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE vacancies SET user_feedback = ?, updated_at = ? WHERE id = ?",
                (fb, self._now_iso(), vacancy_id),
            )
            return cur.rowcount > 0

    def update_cover_letter(self, vacancy_id: int, cover_letter: str, *, is_bot_draft: bool = False) -> bool:
        clean = str(cover_letter or "")[:5000]
        with self._connect() as conn:
            if is_bot_draft:
                cur = conn.execute(
                    "UPDATE vacancies SET cover_letter = ?, original_cover_letter = ?, updated_at = ? WHERE id = ?",
                    (clean, clean, self._now_iso(), vacancy_id),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE vacancies
                    SET original_cover_letter = CASE
                            WHEN original_cover_letter = '' AND cover_letter != '' THEN cover_letter
                            ELSE original_cover_letter
                        END,
                        cover_letter = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (clean, self._now_iso(), vacancy_id),
                )
            return cur.rowcount > 0

    def update_interview_prep(self, vacancy_id: int, prep_text: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE vacancies SET interview_prep = ?, updated_at = ? WHERE id = ?",
                (prep_text[:6000], self._now_iso(), vacancy_id),
            )
            return cur.rowcount > 0

    # --- Кэш подготовки к собеседованию v4 (interview_prep_cache) и быстрая аналитическая выборка ---

    def get_interview_prep_cache(self, vacancy_id: int) -> dict[str, Any] | None:
        """Возвращает сохранённый пакет подготовки к собеседованию из interview_prep_cache за O(log N)."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT vacancy_id, profile_id, prep_json, updated_at
                FROM interview_prep_cache
                WHERE vacancy_id = ?
                """,
                (int(vacancy_id),),
            ).fetchone()
        if row is None:
            return None
        raw_json = str(row["prep_json"] or "").strip()
        if not raw_json:
            return None
        try:
            parsed = json.loads(raw_json)
        except Exception:
            return None
        if not isinstance(parsed, dict):
            return None
        return {
            "vacancy_id": int(row["vacancy_id"]),
            "profile_id": str(row["profile_id"] or "default"),
            "prep": parsed,
            "prep_json": raw_json,
            "updated_at": str(row["updated_at"] or ""),
        }

    def save_interview_prep_cache(
        self,
        vacancy_id: int,
        profile_id: str | None,
        prep_data: dict[str, Any] | str,
        *,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        """Создаёт или обновляет запись в interview_prep_cache (и синхронизирует колонку vacancies.interview_prep)."""
        vid = int(vacancy_id)
        pid = str(profile_id or "default").strip() or "default"
        ts = str(updated_at or "").strip() or self._now_iso()
        if isinstance(prep_data, str):
            raw_json = prep_data.strip()
            parsed = json.loads(raw_json) if raw_json else {}
        elif isinstance(prep_data, dict):
            parsed = dict(prep_data)
            raw_json = json.dumps(parsed, ensure_ascii=False)
        else:
            raise TypeError("prep_data должен быть словарём JSON или строкой JSON.")

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO interview_prep_cache (vacancy_id, profile_id, prep_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(vacancy_id) DO UPDATE SET
                    profile_id = excluded.profile_id,
                    prep_json = excluded.prep_json,
                    updated_at = excluded.updated_at
                """,
                (vid, pid, raw_json, ts),
            )
            conn.execute(
                "UPDATE vacancies SET interview_prep = ?, updated_at = ? WHERE id = ?",
                (raw_json[:12000], ts, vid),
            )
        return {
            "vacancy_id": vid,
            "profile_id": pid,
            "prep": parsed if isinstance(parsed, dict) else {},
            "prep_json": raw_json,
            "updated_at": ts,
        }

    def delete_interview_prep_cache(self, vacancy_id: int) -> bool:
        """Удаляет кэш подготовки к собеседованию для указанной вакансии."""
        vid = int(vacancy_id)
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM interview_prep_cache WHERE vacancy_id = ?", (vid,))
            conn.execute("UPDATE vacancies SET interview_prep = '' WHERE id = ?", (vid,))
            return cur.rowcount > 0

    def list_interview_prep_cache(
        self,
        profile_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Возвращает последние записи кэша подготовки к собеседованию (по профилю или всем)."""
        safe_limit = max(1, min(1000, int(limit)))
        with self._connect() as conn:
            if profile_id:
                rows = conn.execute(
                    """
                    SELECT vacancy_id, profile_id, prep_json, updated_at
                    FROM interview_prep_cache
                    WHERE profile_id = ?
                    ORDER BY updated_at DESC, vacancy_id DESC
                    LIMIT ?
                    """,
                    (str(profile_id), safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT vacancy_id, profile_id, prep_json, updated_at
                    FROM interview_prep_cache
                    ORDER BY updated_at DESC, vacancy_id DESC
                    LIMIT ?
                    """,
                    (safe_limit,),
                ).fetchall()

        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                parsed = json.loads(str(r["prep_json"] or "{}"))
            except Exception:
                continue
            if isinstance(parsed, dict):
                out.append(
                    {
                        "vacancy_id": int(r["vacancy_id"]),
                        "profile_id": str(r["profile_id"] or "default"),
                        "prep": parsed,
                        "updated_at": str(r["updated_at"] or ""),
                    }
                )
        return out

    def list_vacancies_for_analytics(
        self,
        profile_id: str | None = None,
        *,
        include_skipped: bool = True,
        include_pending: bool = False,
        desc_max_len: int = 2000,
        limit: int = 5000,
    ) -> list[dict[str, Any]]:
        """Сверхбыстрая выборка вакансий профиля (< 10 мс) без тяжёлых логов/писем для аналитики и кластеризации."""
        clauses: list[str] = []
        params: list[Any] = []
        if profile_id and profile_id not in ("__all__", "all", "*"):
            clauses.append("profile_id = ?")
            params.append(str(profile_id))
        if not include_pending:
            clauses.append("status != 'pending'")
        if not include_skipped:
            clauses.append("status != 'skipped'")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(20000, int(limit)))
        if desc_max_len > 0:
            desc_col = "SUBSTR(description, 1, ?) AS description"
            select_params: list[Any] = [int(desc_max_len), *params, safe_limit]
        else:
            desc_col = "'' AS description"
            select_params = [*params, safe_limit]

        sql = f"""
            SELECT
                id, profile_id, source, external_id, fingerprint, norm_title, norm_company,
                title, company, salary, salary_min_norm, salary_max_norm, salary_currency,
                location, url, published_at, created_at, updated_at,
                status, user_status, user_stage, applied_at,
                score, summary, pros, cons, ats_gaps, contacts, has_test,
                SUBSTR(deep_audit_json, 1, 600) AS deep_audit_json,
                {desc_col}
            FROM vacancies
            {where_sql}
            ORDER BY score DESC, id DESC
            LIMIT ?
        """
        with self._connect() as conn:
            rows = conn.execute(sql, select_params).fetchall()
            return [dict(r) for r in rows]

    list_vacancies_light = list_vacancies_for_analytics

    def block_company_and_skip_new(self, profile_id: str, company_name: str) -> int:
        """Добавляет компанию в ЧС профиля и переводит её new-вакансии в status='skipped' (не трогая applied/interview/offer/rejected)."""
        raw_clean = str(company_name or "").strip()[:120]
        if not raw_clean:
            return 0
        norm = normalize_company(raw_clean) or raw_clean.lower()
        now_iso = self._now_iso()
        skipped_ids: list[int] = []
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO blocked_companies (profile_id, company_norm, company_raw, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (profile_id, norm, raw_clean, now_iso),
            )
            rows = conn.execute(
                """
                SELECT id, company, title
                FROM vacancies
                WHERE profile_id = ?
                  AND user_status = 'new'
                  AND status != 'skipped'
                """,
                (profile_id,),
            ).fetchall()
            for r in rows:
                if is_blacklisted_company(str(r["company"] or ""), [raw_clean], title=str(r["title"] or "")):
                    skipped_ids.append(int(r["id"]))
            if skipped_ids:
                placeholders = ",".join("?" for _ in skipped_ids)
                conn.execute(
                    f"""
                    UPDATE vacancies
                    SET status = 'skipped',
                        user_stage = 'hidden',
                        user_status = 'irrelevant',
                        user_feedback = -1,
                        feedback_reason = CASE WHEN feedback_reason = '' THEN 'Компания в ЧС' ELSE feedback_reason END,
                        updated_at = ?
                    WHERE id IN ({placeholders})
                    """,
                    [now_iso, *skipped_ids],
                )
        return len(skipped_ids)

    def get_borderline_vacancies(
        self,
        profile_id: str,
        *,
        min_score_low: int = 35,
        max_score_high: int = 65,
        active_sources: Sequence[str] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Возвращает пограничные вакансии со статусом user_status='new' (min_score_low <= score < max_score_high) из активных источников."""
        clauses = [
            "profile_id = ?",
            "status = 'scored'",
            "user_status = 'new'",
            "score >= ?",
            "score < ?",
        ]
        params: list[Any] = [
            str(profile_id or "default").strip() or "default",
            int(min_score_low),
            int(max_score_high),
        ]
        if active_sources is not None:
            src_list = [str(s).strip().lower() for s in active_sources if str(s or "").strip()]
            if not src_list:
                return []
            src_or: list[str] = []
            for src in src_list:
                if src == "telegram":
                    src_or.append("(source = 'telegram' OR source LIKE 'tg:%')")
                else:
                    src_or.append("(source = ? OR source LIKE ?)")
                    params.extend([src, f"{src}:%"])
            clauses.append("(" + " OR ".join(src_or) + ")")

        lim_sql = ""
        if limit is not None and int(limit) > 0:
            lim_sql = "LIMIT ?"
            params.append(int(limit))

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM vacancies
                WHERE {' AND '.join(clauses)}
                ORDER BY score DESC, id DESC
                {lim_sql}
                """,
                params,
            ).fetchall()
            return [_enrich_row(r) for r in rows]

    def update_rescored_vacancy(self, vacancy_id: int, data: dict[str, Any]) -> dict[str, Any] | None:
        """Обновляет AI-оценку (и при подъёме в >=min_score результаты Фазы 2), НЕ трогая user_status и Telegram-флаги."""
        now_iso = self._now_iso()
        sets = [
            "score = ?",
            "summary = ?",
            "pros = ?",
            "cons = ?",
            "red_flags = ?",
            "llm_model = CASE WHEN ? != '' THEN ? ELSE llm_model END",
            "updated_at = ?",
        ]
        llm_model = str(data.get("llm_model") or "").strip()
        params: list[Any] = [
            int(data.get("score") or 0),
            str(data.get("summary") or ""),
            str(data.get("pros") or ""),
            str(data.get("cons") or ""),
            str(data.get("red_flags") or ""),
            llm_model,
            llm_model,
            now_iso,
        ]
        if data.get("ats_gaps"):
            sets.append("ats_gaps = ?")
            params.append(str(data.get("ats_gaps") or ""))

        cover_txt = str(data.get("cover_letter") or "").strip()
        if cover_txt:
            orig_txt = str(data.get("original_cover_letter") or cover_txt).strip()
            sets.extend(["cover_letter = ?", "original_cover_letter = ?"])
            params.extend([cover_txt[:5000], orig_txt[:5000]])
            cl_model = str(data.get("cover_letter_model") or llm_model).strip()
            if cl_model:
                sets.append("cover_letter_model = ?")
                params.append(cl_model[:160])

        deep_audit_str = _serialize_deep_audit(data.get("deep_audit_json"))
        if deep_audit_str:
            checklist_items = extract_apply_checklist(
                data.get("apply_checklist") or data.get("apply_checklist_json"),
                deep_audit_str,
            )
            has_cl = 1 if (bool(data.get("has_apply_checklist")) or bool(checklist_items)) else 0
            warnings_items = extract_letter_warnings(
                data.get("letter_warnings") or data.get("letter_warnings_json"),
                deep_audit_str,
            )
            sets.extend(
                [
                    "deep_audit_json = ?",
                    "has_apply_checklist = ?",
                    "apply_checklist_json = ?",
                    "letter_warnings_json = ?",
                ]
            )
            params.extend(
                [
                    deep_audit_str,
                    has_cl,
                    _serialize_apply_checklist(checklist_items),
                    _serialize_letter_warnings(warnings_items),
                ]
            )

        params.append(int(vacancy_id))
        with self._connect() as conn:
            conn.execute(f"UPDATE vacancies SET {', '.join(sets)} WHERE id = ?", params)
            row = conn.execute("SELECT * FROM vacancies WHERE id = ?", (int(vacancy_id),)).fetchone()
            return _enrich_row(row) if row else None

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
                SET user_stage = 'hidden', user_status = 'irrelevant', user_feedback = -1, updated_at = ?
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
        profile_id: str | None = None,
        limit_positive: int = 5,
        limit_negative: int = 8,
        *,
        limit_pos: int | None = None,
        limit_neg: int | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Возвращает свежие позитивные эталоны и негативные анти-примеры («МИМО») для самообучения AI."""
        pos_lim = int(limit_pos if limit_pos is not None else limit_positive)
        neg_lim = int(limit_neg if limit_neg is not None else limit_negative)
        prof_clause = "AND profile_id = ?" if profile_id else ""
        pos_params: list[Any] = ([profile_id] if profile_id else []) + [pos_lim]
        neg_params: list[Any] = ([profile_id] if profile_id else []) + [neg_lim]

        with self._connect() as conn:
            pos = conn.execute(
                f"""
                SELECT title, company, salary, summary, user_status, user_stage
                FROM vacancies
                WHERE status != 'skipped'
                  AND (user_status IN ('applied', 'interview', 'offer', 'saved') OR user_feedback > 0)
                  {prof_clause}
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                pos_params,
            ).fetchall()
            neg = conn.execute(
                f"""
                SELECT title, company, salary, summary, feedback_reason, user_notes, user_status
                FROM vacancies
                WHERE status != 'skipped'
                  AND (user_status = 'irrelevant' OR user_feedback < 0)
                  {prof_clause}
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                neg_params,
            ).fetchall()
            pos_list = [dict(r) for r in pos]
            neg_list = [dict(r) for r in neg]
            return {
                "positive": pos_list,
                "negative": neg_list,
                "liked": pos_list,
                "disliked": neg_list,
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
            return [_enrich_row(r) for r in conn.execute(sql, params).fetchall()]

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

    def get_tg_last_update_id(self) -> int:
        raw = self.get_bot_state("tg_last_update_id", "0")
        try:
            return max(0, int(raw or 0))
        except (TypeError, ValueError):
            return 0

    def set_tg_last_update_id(self, update_id: int) -> None:
        self.set_bot_state("tg_last_update_id", str(max(0, int(update_id))))

    # --- Интерактивные Telegram-уведомления (сворачивание/разворачивание/удаление) ---

    def save_tg_notification(
        self,
        *,
        chat_id: str,
        message_id: int = 0,
        kind: str = "report",
        full_html: str,
        collapsed_html: str,
        is_collapsed: bool = False,
    ) -> int:
        safe_kind = kind if kind in ("report", "alert") else "report"
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO tg_notifications (chat_id, message_id, kind, full_html, collapsed_html, is_collapsed, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(chat_id),
                    int(message_id),
                    safe_kind,
                    str(full_html),
                    str(collapsed_html),
                    1 if is_collapsed else 0,
                    self._now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def update_tg_notification_message_id(self, notif_id: int, message_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE tg_notifications SET message_id = ? WHERE id = ?",
                (int(message_id), int(notif_id)),
            )

    def get_tg_notification(self, notif_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tg_notifications WHERE id = ?",
                (int(notif_id),),
            ).fetchone()
            return dict(row) if row else None

    def set_tg_notification_collapsed(self, notif_id: int, is_collapsed: bool) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE tg_notifications SET is_collapsed = ? WHERE id = ?",
                (1 if is_collapsed else 0, int(notif_id)),
            )

    def delete_tg_notification(self, notif_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM tg_notifications WHERE id = ?",
                (int(notif_id),),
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

    def get_unhealthy_sources(
        self,
        profile_id: str,
        threshold: int = 3,
        active_sources: set[str] | list[str] | tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        if threshold <= 0:
            return []
        allowed: set[str] | None = None
        if active_sources is not None:
            allowed = {str(s).strip() for s in active_sources if str(s).strip()}
            if not allowed:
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
            if allowed is not None:
                sources = [src for src in sources if src in allowed]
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
        """Сохраняет отсеянную фильтром вакансию (status='skipped'), не затирая уже оценённые карточки."""
        pid = str(profile_id or "default")
        src = str(vac_dict.get("source") or "")
        ext_id = str(vac_dict.get("external_id") or "")
        if src and ext_id:
            with self._connect() as conn:
                existing = conn.execute(
                    "SELECT id, status, user_status FROM vacancies WHERE profile_id = ? AND source = ? AND external_id = ?",
                    (pid, src, ext_id),
                ).fetchone()
                if existing is not None:
                    ex_status = str(existing["status"] or "")
                    ex_user_status = str(existing["user_status"] or "new")
                    if ex_status in ("scored", "new") or ex_user_status != "new":
                        return int(existing["id"])
        clean_reason = str(reason or "Отсеяно фильтром").replace("—", "-").replace("–", "-").strip()
        return self.upsert_vacancy(
            {
                **vac_dict,
                "profile_id": pid,
                "status": "skipped",
                "score": 0,
                "summary": clean_reason[:300],
                "cons": clean_reason[:200],
            }
        )

    def get_all_vacancies(self, profile_id: str | None = None, limit: int = 2000) -> list[dict[str, Any]]:
        """Возвращает оценённые/ошибочные вакансии (без skipped/pending) для Excel/CSV."""
        with self._connect() as conn:
            if profile_id:
                rows = conn.execute(
                    """
                    SELECT id, profile_id, source, title, company, salary, location, score,
                           status, user_stage, summary, pros, cons, red_flags, ats_gaps, contacts,
                           cover_letter, deep_audit_json, has_apply_checklist, apply_checklist_json,
                           has_test, url, published_at, created_at, llm_model
                    FROM vacancies
                    WHERE profile_id = ? AND status NOT IN ('skipped', 'pending')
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
                           cover_letter, deep_audit_json, has_apply_checklist, apply_checklist_json,
                           has_test, url, published_at, created_at, llm_model
                    FROM vacancies
                    WHERE status NOT IN ('skipped', 'pending')
                    ORDER BY created_at DESC, score DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [_enrich_row(r) for r in rows]

    def get_source_summary(self, profile_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            where = "WHERE profile_id = ?" if profile_id else ""
            params: tuple[Any, ...] = (profile_id,) if profile_id else ()
            rows = conn.execute(
                f"""
                SELECT
                    CASE WHEN instr(source, ':') > 0 THEN substr(source, 1, instr(source, ':') - 1) ELSE source END AS source_group,
                    COUNT(*) AS total,
                    SUM(CASE WHEN status IN ('scored', 'new') THEN 1 ELSE 0 END) AS scored,
                    SUM(CASE WHEN status = 'ai_error' THEN 1 ELSE 0 END) AS ai_errors,
                    ROUND(AVG(CASE WHEN status IN ('scored', 'new') THEN score END), 1) AS avg_score,
                    MAX(CASE WHEN status IN ('scored', 'new') THEN score ELSE 0 END) AS max_score,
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
                    SUM(CASE WHEN status IN ('scored', 'new') THEN 1 ELSE 0 END) AS scored,
                    SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending_queue,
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
                "pending_queue": int(row["pending_queue"] or 0),
                "ai_errors": int(row["ai_errors"] or 0),
                "sent_to_telegram": int(row["sent_to_telegram"] or 0),
                "exported_to_sheets": int(row["exported_to_sheets"] or 0),
                "saved": int(row["saved"] or 0),
                "active_applications": int(row["active_applications"] or 0),
            }


Database = VacancyDB
