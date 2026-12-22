"""Комплексные тесты Потока 2 (Отклик v4.0): SQLite v12, шлюз /api/v4/* и отказоустойчивый LLM-роутер."""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import requests
from pydantic import BaseModel

from job_radar.config_schema import LLMProviderConfig
from job_radar.db import SCHEMA_VERSION, VacancyDB
from job_radar.gui_setup import GuiFormState, create_setup_server, save_gui_state
from job_radar.llm.providers import (
    ALLOWED_GEMINI_MODEL,
    BaseLLMProvider,
    GeminiProvider,
    LLMCallResult,
    OpenAICompatibleProvider,
)
from job_radar.llm.router import (
    GROQ_LARGE_CONTEXT_FALLBACK_MODEL,
    LLMRouter,
    compact_prompts_for_payload_limit,
    fetch_live_models,
    reset_session_dead_keys,
)

ROOT = Path(__file__).resolve().parent.parent


class _SampleOut(BaseModel):
    ok: bool
    model_used: str = ""


def test_sqlite_v12_migration_preserves_all_data_indexes_and_speed(tmp_path: Path) -> None:
    assert SCHEMA_VERSION == 12

    db_file = tmp_path / "legacy_v11.db"
    # 1. Создаём базу предыдущей версии (v11) с живыми вакансиями, профилями и правилами обучения
    conn = sqlite3.connect(db_file)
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
            has_test INTEGER NOT NULL DEFAULT 0,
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
    )
    conn.execute(
        """
        CREATE TABLE profiles (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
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
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
        """
    )

    now_iso = "2026-12-21T18:00:00+03:00"
    conn.execute(
        "INSERT INTO profiles (id, name, enabled, updated_at) VALUES (?, ?, 1, ?)",
        ("track_py", "Python Automation", now_iso),
    )
    conn.execute(
        "INSERT INTO learning_rules (profile_id, scope, rule_text, enabled, created_at) VALUES (?, ?, ?, 1, ?)",
        ("track_py", "scoring", "Игнорировать холодные продажи", now_iso),
    )
    rows_to_insert = [
        (
            "track_py",
            "hh" if i % 2 == 0 else "habr",
            f"ext_{i}",
            f"fp_{i}",
            f"Python Engineer #{i}",
            f"TechCorp {i % 25}",
            "180 000 RUB",
            180000,
            220000,
            "RUB",
            f"https://example.org/vac/{i}",
            "Разработка микросервисов Python, SQLite, FastAPI, Docker.",
            "scored",
            60 + (i % 35),
            "applied" if i % 10 == 0 else "new",
            now_iso,
            now_iso,
        )
        for i in range(400)
    ]
    conn.executemany(
        """
        INSERT INTO vacancies (
            profile_id, source, external_id, fingerprint, title, company,
            salary, salary_min_norm, salary_max_norm, salary_currency, url,
            description, status, score, user_status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows_to_insert,
    )
    conn.execute("PRAGMA user_version = 11")
    conn.commit()
    conn.close()

    # 2. Запускаем идемпотентную миграцию до v12 (дважды подряд)
    db = VacancyDB(db_file)
    db_again = VacancyDB(db_file)
    assert db_again.get_stats(profile_id="track_py")["total"] == 400

    with sqlite3.connect(db_file) as check_conn:
        ver = int(check_conn.execute("PRAGMA user_version").fetchone()[0])
        assert ver == 12

        prof_cnt = int(check_conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0])
        rules_cnt = int(check_conn.execute("SELECT COUNT(*) FROM learning_rules").fetchone()[0])
        vac_cnt = int(check_conn.execute("SELECT COUNT(*) FROM vacancies").fetchone()[0])
        assert prof_cnt == 1
        assert rules_cnt == 1
        assert vac_cnt == 400

        prep_cols = {
            r[1] for r in check_conn.execute("PRAGMA table_info(interview_prep_cache)").fetchall()
        }
        assert {"vacancy_id", "profile_id", "prep_json", "updated_at"}.issubset(prep_cols)

        indexes = {
            r[1] for r in check_conn.execute("SELECT type, name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert "idx_vac_user_status" in indexes
        assert "idx_vac_source" in indexes

    # 3. Проверяем CRUD interview_prep_cache
    assert db.get_interview_prep_cache(1) is None
    sample_prep = {
        "role_summary": "Python роль в продуктовой команде.",
        "likely_questions": [{"question": "Опыт с SQLite?", "honest_answer_angle": "WAL и миграции."}],
        "gap_talking_points": ["Прямо сказать про границы опыта с Kubernetes."],
        "questions_to_ask": ["Какие задачи на первый месяц?"],
        "test_task_tips": ["Приложить краткий README."],
        "generated_at": now_iso,
    }
    saved = db.save_interview_prep_cache(1, "track_py", sample_prep, updated_at=now_iso)
    assert saved["vacancy_id"] == 1
    cached = db.get_interview_prep_cache(1)
    assert cached is not None
    assert cached["profile_id"] == "track_py"
    assert cached["prep"]["role_summary"] == sample_prep["role_summary"]
    assert len(db.list_interview_prep_cache(profile_id="track_py")) == 1
    assert db.delete_interview_prep_cache(1) is True
    assert db.get_interview_prep_cache(1) is None

    # 4. Проверяем скорость индексной выборки для аналитики (< 10 мс на 400 вакансиях после прогрева)
    _ = db.list_vacancies_for_analytics(profile_id="track_py")
    t0 = time.perf_counter()
    fast_rows = db.list_vacancies_for_analytics(profile_id="track_py")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert len(fast_rows) == 400
    assert elapsed_ms < 10.0, f"Выборка аналитики должна быть < 10 мс, заняло: {elapsed_ms:.2f} мс"

    # 5. Если есть бэкап живой базы, проверяем миграцию на её изолированной копии без потерь
    backup_db = ROOT / ".state" / "backup_pre_v4" / "vacancies.db"
    if backup_db.is_file():
        isolated_copy = tmp_path / "live_copy.db"
        shutil.copy2(backup_db, isolated_copy)
        with sqlite3.connect(isolated_copy) as pre_c:
            before_count = int(pre_c.execute("SELECT COUNT(*) FROM vacancies").fetchone()[0])
        migrated_live = VacancyDB(isolated_copy)
        assert migrated_live.get_stats()["total"] == before_count


def test_v4_all_five_endpoints_interview_cache_and_vacancies_dedup_enrichment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src_cfg = ROOT / "config.example.yaml"
    if src_cfg.exists():
        (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    save_gui_state(
        tmp_path,
        GuiFormState(
            api_key="",
            profile_id="v4_prof",
            profile_name="Python Backend / Automation",
            bio="Практический опыт Python, SQLite, FastAPI, автоматизация и парсинг данных.",
            must_have=["Python", "SQLite"],
            queries=["Python разработчик"],
            min_score=65,
        ),
    )

    db = VacancyDB(tmp_path / "vacancies.db")
    shared_desc = (
        "Ищем Python разработчика в команду автоматизации документооборота. "
        "Стек: Python 3.12, FastAPI, PostgreSQL, Docker, SQLite, интеграции по REST API, написание тестов Pytest."
    )
    vid_hh = db.upsert_vacancy(
        {
            "profile_id": "v4_prof",
            "source": "hh",
            "external_id": "hh_101",
            "title": "Python разработчик (автоматизация)",
            "company": "ООО АльфаТех",
            "salary": "180 000 - 220 000 RUB",
            "salary_min_norm": 180000,
            "salary_max_norm": 220000,
            "salary_currency": "RUB",
            "location": "Удаленно",
            "url": "https://hh.ru/vacancy/101",
            "description": shared_desc,
            "score": 88,
            "has_test": 1,
        }
    )
    vid_tg = db.upsert_vacancy(
        {
            "profile_id": "v4_prof",
            "source": "tg:@job_python",
            "external_id": "tg_202",
            "title": "Python разработчик (автоматизация)",
            "company": "АльфаТех",
            "salary": "до 220 000 RUB",
            "salary_min_norm": None,
            "salary_max_norm": 220000,
            "salary_currency": "RUB",
            "location": "Удаленно",
            "url": "https://t.me/job_python/202",
            "description": shared_desc,
            "score": 84,
        }
    )
    vid_unique = db.upsert_vacancy(
        {
            "profile_id": "v4_prof",
            "source": "habr",
            "external_id": "habr_303",
            "title": "Data Automation Engineer",
            "company": "БетаЛаб",
            "salary": "160 000 RUB",
            "salary_min_norm": 160000,
            "salary_max_norm": 160000,
            "salary_currency": "RUB",
            "location": "Удаленно",
            "url": "https://career.habr.com/vacancies/303",
            "description": "Автоматизация пайплайнов на Python, SQL, Linux и Kubernetes.",
            "score": 76,
        }
    )
    with db._connect() as conn:
        conn.execute(
            "UPDATE vacancies SET user_status = 'applied', user_stage = 'applied', applied_at = ? WHERE id = ?",
            ("2026-12-20T12:00:00+03:00", vid_unique),
        )

    monkeypatch.setattr(
        "job_radar.v4_intel.local_ollama_bridge.probe_local_ollama",
        lambda *a, **kw: {
            "available": True,
            "models": ["qwen2.5:14b", "llama3.1:8b"],
            "recommended_model": "qwen2.5:14b",
        },
    )

    prep_call_counter = {"calls": 0}
    from job_radar.v4_intel import interview_copilot

    orig_gen_prep = interview_copilot.generate_interview_prep

    def _counted_gen_prep(*args: Any, **kwargs: Any) -> dict[str, Any]:
        prep_call_counter["calls"] += 1
        out = orig_gen_prep(*args, **kwargs)
        out["role_summary"] = f"[call #{prep_call_counter['calls']}] {out['role_summary']}"
        return out

    monkeypatch.setattr(interview_copilot, "generate_interview_prep", _counted_gen_prep)

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # 1) GET /api/v4/ollama-status
        r_ol = requests.get(f"{base}/api/v4/ollama-status", timeout=5)
        assert r_ol.status_code == 200
        d_ol = r_ol.json()
        assert d_ol == {
            "ok": True,
            "available": True,
            "models": ["qwen2.5:14b", "llama3.1:8b"],
            "recommended_model": "qwen2.5:14b",
        }

        # 2) GET /api/v4/market-insights
        r_mi = requests.get(f"{base}/api/v4/market-insights?profile_id=v4_prof", timeout=5)
        assert r_mi.status_code == 200
        d_mi = r_mi.json()
        assert d_mi["ok"] is True
        ins = d_mi["insights"]
        assert ins["total_analyzed"] == 3
        assert ins["matched_count"] == 3
        assert ins["applied_count"] == 1
        assert isinstance(ins["salary_median_rub"], int) and ins["salary_median_rub"] >= 160000
        assert isinstance(ins["salary_p25_rub"], int)
        assert isinstance(ins["salary_p75_rub"], int)
        assert ins["salary_samples_count"] == 3
        assert isinstance(ins["top_demanded_skills"], list) and len(ins["top_demanded_skills"]) >= 2
        first_sk = ins["top_demanded_skills"][0]
        assert set(first_sk.keys()) == {"name", "count", "in_profile"}
        assert isinstance(ins["source_funnel"], list) and len(ins["source_funnel"]) == 3
        assert set(ins["funnel"].keys()) == {"inbox", "applied", "interview", "offer", "rejected", "skipped"}
        assert ins["funnel"]["inbox"] == 2
        assert ins["funnel"]["applied"] == 1
        assert d_mi["ollama"] == {
            "available": True,
            "models": ["qwen2.5:14b", "llama3.1:8b"],
            "recommended_model": "qwen2.5:14b",
        }

        # 3) POST /api/v4/resume-recommendations
        r_rec = requests.post(f"{base}/api/v4/resume-recommendations", json={}, timeout=5)
        assert r_rec.status_code == 200
        d_rec = r_rec.json()
        assert d_rec["ok"] is True
        recs = d_rec["recommendations"]
        assert isinstance(recs["missing_high_demand"], list)
        assert "Docker" in recs["missing_high_demand"] or "PostgreSQL" in recs["missing_high_demand"]
        assert isinstance(recs["wording_improvements"], list) and len(recs["wording_improvements"]) >= 1
        w0 = recs["wording_improvements"][0]
        assert {"current_topic", "suggested_honest_phrasing", "reason"}.issubset(w0.keys())
        assert isinstance(recs["query_suggestions"], list)

        # 4) POST /api/v4/interview-prep (генерация -> кэш -> force=True)
        r_prep1 = requests.post(
            f"{base}/api/v4/interview-prep",
            json={"vacancy_id": vid_hh},
            timeout=5,
        )
        assert r_prep1.status_code == 200
        d_prep1 = r_prep1.json()
        assert d_prep1["ok"] is True
        assert d_prep1["cached"] is False
        assert prep_call_counter["calls"] == 1
        p1 = d_prep1["prep"]
        assert p1["role_summary"].startswith("[call #1]")
        assert isinstance(p1["likely_questions"], list) and len(p1["likely_questions"]) >= 3
        assert {"question", "honest_answer_angle"}.issubset(p1["likely_questions"][0].keys())
        assert isinstance(p1["gap_talking_points"], list) and len(p1["gap_talking_points"]) >= 1
        assert isinstance(p1["questions_to_ask"], list) and len(p1["questions_to_ask"]) >= 2
        assert isinstance(p1["test_task_tips"], list) and len(p1["test_task_tips"]) >= 2
        assert isinstance(p1["generated_at"], str) and len(p1["generated_at"]) >= 10

        # Повторный запрос без force — мгновенно из кэша!
        r_prep2 = requests.post(
            f"{base}/api/v4/interview-prep",
            json={"vacancy_id": vid_hh},
            timeout=5,
        )
        assert r_prep2.status_code == 200
        d_prep2 = r_prep2.json()
        assert d_prep2["ok"] is True
        assert d_prep2["cached"] is True
        assert prep_call_counter["calls"] == 1
        assert d_prep2["prep"]["role_summary"] == p1["role_summary"]

        # Принудительное обновление force=True — перегенерирует и обновляет кэш
        r_prep3 = requests.post(
            f"{base}/api/v4/interview-prep",
            json={"vacancy_id": vid_hh, "force": True},
            timeout=5,
        )
        assert r_prep3.status_code == 200
        d_prep3 = r_prep3.json()
        assert d_prep3["ok"] is True
        assert d_prep3["cached"] is False
        assert prep_call_counter["calls"] == 2
        assert d_prep3["prep"]["role_summary"].startswith("[call #2]")

        # Несуществующая вакансия -> 404
        r_prep_404 = requests.post(
            f"{base}/api/v4/interview-prep",
            json={"vacancy_id": 999999},
            timeout=5,
        )
        assert r_prep_404.status_code == 404

        # 5) GET /api/v4/duplicates + обогащение GET /api/vacancies
        r_dup = requests.get(f"{base}/api/v4/duplicates?profile_id=v4_prof", timeout=5)
        assert r_dup.status_code == 200
        d_dup = r_dup.json()
        assert d_dup["ok"] is True
        clusters = d_dup["clusters"]
        assert str(vid_hh) in clusters
        assert str(vid_tg) in clusters
        assert str(vid_unique) not in clusters
        c_hh = clusters[str(vid_hh)]
        assert c_hh["duplicate_count"] == 2
        assert c_hh["recommended_id"] == vid_hh
        assert len(c_hh["siblings"]) == 1
        assert c_hh["siblings"][0]["id"] == vid_tg
        assert set(c_hh["siblings"][0].keys()) == {"id", "source", "url", "salary", "score"}

        # Проверка query-параметра ?vacancy_id=... для карточки дублей
        r_dup_single = requests.get(
            f"{base}/api/v4/duplicates?profile_id=v4_prof&vacancy_id={vid_hh}",
            timeout=5,
        ).json()
        assert r_dup_single["ok"] is True
        assert r_dup_single["vacancy_id"] == vid_hh
        assert r_dup_single["duplicate_count"] == 2
        assert len(r_dup_single["duplicate_siblings"]) == 1
        assert "clusters" in r_dup_single

        r_vacs = requests.get(f"{base}/api/vacancies?profile_id=v4_prof", timeout=5)
        assert r_vacs.status_code == 200
        items_by_id = {int(it["id"]): it for it in r_vacs.json()["items"]}
        assert items_by_id[vid_hh]["duplicate_count"] == 2
        assert len(items_by_id[vid_hh]["duplicate_siblings"]) == 1
        assert items_by_id[vid_hh]["duplicate_siblings"][0]["id"] == vid_tg
        assert items_by_id[vid_unique]["duplicate_count"] == 1
        assert items_by_id[vid_unique]["duplicate_siblings"] == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_v4_api_builtin_fallbacks_work_without_v4_intel_modules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Проверяет защищённый ленивый импорт: v4_api остаётся полностью рабочим даже без модулей v4_intel."""
    for mod_name in (
        "job_radar.v4_intel",
        "job_radar.v4_intel.resume_tailor",
        "job_radar.v4_intel.interview_copilot",
        "job_radar.v4_intel.dedup_cluster",
        "job_radar.v4_intel.local_ollama_bridge",
    ):
        monkeypatch.setitem(sys.modules, mod_name, None)

    save_gui_state(
        tmp_path,
        GuiFormState(profile_id="fb_prof", profile_name="Python Dev", bio="Python, SQL"),
    )
    db = VacancyDB(tmp_path / "vacancies.db")
    vid1 = db.upsert_vacancy(
        {
            "profile_id": "fb_prof",
            "source": "hh",
            "external_id": "1",
            "title": "Python Backend",
            "company": "GammaTech",
            "salary": "150 000 RUB",
            "salary_min_norm": 150000,
            "salary_max_norm": 150000,
            "salary_currency": "RUB",
            "url": "https://hh.ru/vacancy/1",
            "description": "Python, FastAPI, Docker.",
            "score": 80,
        }
    )
    db.upsert_vacancy(
        {
            "profile_id": "fb_prof",
            "source": "habr",
            "external_id": "2",
            "title": "Python Backend",
            "company": "GammaTech",
            "salary": "150 000 RUB",
            "salary_min_norm": 150000,
            "salary_max_norm": 150000,
            "salary_currency": "RUB",
            "url": "https://career.habr.com/vacancies/2",
            "description": "Python, FastAPI, Docker.",
            "score": 78,
        }
    )

    srv = create_setup_server(tmp_path, port=0)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        assert requests.get(f"{base}/api/v4/market-insights?profile_id=fb_prof", timeout=5).json()["ok"] is True
        assert requests.post(f"{base}/api/v4/resume-recommendations", json={}, timeout=5).json()["ok"] is True
        prep_r = requests.post(f"{base}/api/v4/interview-prep", json={"vacancy_id": vid1}, timeout=5).json()
        assert prep_r["ok"] is True and prep_r["prep"]["role_summary"]
        dup_r = requests.get(f"{base}/api/v4/duplicates?profile_id=fb_prof", timeout=5).json()
        assert dup_r["ok"] is True and str(vid1) in dup_r["clusters"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_router_strict_gemini_flash_lite_across_all_profiles_and_key_rotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_session_dead_keys()

    # 1. Запрет gemini-3.5-flash и других моделей во всех конструкторах, fetch_live_models и профилях маршрутов
    cfg_bad = LLMProviderConfig(provider="gemini", model="gemini-3.5-flash", api_key_env="GEMINI_API_KEY")
    assert cfg_bad.model == ALLOWED_GEMINI_MODEL == "gemini-3.5-flash-lite"

    # Обход через model_copy или Google OpenAI-compat URL также жёстко принуждается к gemini-3.5-flash-lite
    bypassed_cfg = cfg_bad.model_copy(update={"model": "gemini-3.5-flash"})
    gem_prov = GeminiProvider.__new__(GeminiProvider)
    BaseLLMProvider.__init__(gem_prov, bypassed_cfg, "key1,key2,key3")
    gem_prov._keys = ["key1", "key2", "key3"]
    gem_prov._key_idx = 0
    gem_prov._clients = {}

    oai_google_cfg = LLMProviderConfig(
        provider="openai_compatible",
        provider_name="custom",
        model="gemini-3.5-flash",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
    )
    oai_google_prov = OpenAICompatibleProvider(oai_google_cfg, api_key="g_key")
    assert oai_google_prov.config.model == "gemini-3.5-flash-lite"

    monkeypatch.setattr(
        "job_radar.llm.router.requests.get",
        lambda url, timeout=8.0, **kw: type(
            "FakeResp",
            (),
            {
                "status_code": 200,
                "json": lambda self: {
                    "models": [
                        {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
                    ]
                },
            },
        )(),
    )
    assert fetch_live_models("gemini", "test_k") == ["gemini-3.5-flash-lite"]

    # 2. Ротация по всем ключам GEMINI_API_KEY во всех маршрутах (smart, fast, phase2, scoring, audit, letter)
    used_keys_and_models: list[tuple[str, str]] = []

    def _fake_gem_complete(system_prompt: str, user_prompt: str) -> LLMCallResult:
        cur_k = gem_prov.current_api_key
        used_keys_and_models.append((cur_k, gem_prov.config.model))
        assert gem_prov.config.model == "gemini-3.5-flash-lite"
        if cur_k in ("key1", "key2"):
            raise RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded for current key")
        return LLMCallResult(
            raw_text=json.dumps({"ok": True, "model_used": gem_prov.config.model}),
            model=gem_prov.config.model,
            provider="gemini",
        )

    monkeypatch.setattr(gem_prov, "complete_json", _fake_gem_complete)

    router = LLMRouter([gem_prov], retry_sleep_scale=0.0)
    for route_router in (
        router.for_smart(),
        router.for_fast(),
        router.for_phase2(),
        router.for_route("scoring"),
        router.for_route("audit"),
        router.for_route("letter"),
        router.for_route("learning"),
    ):
        for p in route_router.providers:
            assert p.config.model == "gemini-3.5-flash-lite"

    parsed, res = router.for_smart().complete_structured("sys", "usr", _SampleOut)
    assert parsed.ok is True
    assert res.model == "gemini-3.5-flash-lite"
    assert used_keys_and_models == [
        ("key1", "gemini-3.5-flash-lite"),
        ("key2", "gemini-3.5-flash-lite"),
        ("key3", "gemini-3.5-flash-lite"),
    ]
    reset_session_dead_keys()


def test_router_instant_402_kill_groq_413_under_200ms_and_local_ollama_survival(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_session_dead_keys()

    sleep_log: list[float] = []
    monkeypatch.setattr("job_radar.llm.router.time.sleep", lambda s: sleep_log.append(float(s)))

    # Запрещаем любые реальные сетевые вызовы /models, чтобы проверить чистый zero-net 413 fallback
    def _forbid_net_models(*args: Any, **kwargs: Any) -> list[str]:
        raise AssertionError("Обработчик 413 не должен ходить в сеть за списком моделей!")

    monkeypatch.setattr("job_radar.llm.router.requests.get", _forbid_net_models)

    events: list[tuple[str, str, int]] = []

    class _MockCloudProvider(BaseLLMProvider):
        def __init__(self, prov_name: str, model: str, base_url: str, mode: str) -> None:
            cfg = LLMProviderConfig(
                provider="openai_compatible",
                provider_name=prov_name,
                model=model,
                base_url=base_url,
                rpm_limit=15.0,  # Проверяем, что даже с rpm_limit=15 нет скрытого 4с sleep при 413!
                max_retries=3,
            )
            super().__init__(cfg, api_key=f"{prov_name}_key")
            self._mode = mode

        def clone_for_model(
            self, model: str, *, temperature: float | None = None, max_retries: int = 1
        ) -> BaseLLMProvider | None:
            return _MockCloudProvider(self.config.provider_name, model, self.config.base_url, self._mode)

        def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
            total_len = len(system_prompt) + len(user_prompt)
            events.append((self.config.provider_name, self.config.model, total_len))
            if self._mode == "mistral_402":
                if self.config.model == "mistral-large-latest":
                    raise RuntimeError("HTTP 402 Payment Required: billing_no_api_budget")
                raise AssertionError("После 402 весь провайдер Mistral обязан быть мгновенно отключён!")
            if self._mode == "groq_413":
                if self.config.model == "gpt-oss-120b":
                    raise RuntimeError("Error code: 413 - Payload Too Large for gpt-oss-120b")
                assert self.config.model == GROQ_LARGE_CONTEXT_FALLBACK_MODEL == "llama-3.3-70b-versatile"
                assert total_len <= 10_000, f"Промпт должен быть сжат до <= 10 000 симв., получено {total_len}"
                return LLMCallResult(
                    raw_text=json.dumps({"ok": True, "model_used": self.config.model}),
                    model=self.config.model,
                    provider="groq",
                )
            if self._mode == "all_overloaded":
                raise RuntimeError("503 Service Unavailable: upstream overloaded")
            raise AssertionError(f"Unknown mode {self._mode}")

    p_mis_1 = _MockCloudProvider("mistral", "mistral-large-latest", "https://api.mistral.ai/v1", "mistral_402")
    p_mis_2 = _MockCloudProvider("mistral", "mistral-small-latest", "https://api.mistral.ai/v1", "mistral_402")
    p_groq = _MockCloudProvider("groq", "gpt-oss-120b", "https://api.groq.com/openai/v1", "groq_413")

    router = LLMRouter([p_mis_1, p_mis_2, p_groq], retry_sleep_scale=1.0)

    huge_sys = (
        "Ты эксперт по оценке вакансий.\n"
        + ("Подробная инструкция скоринга. " * 250)
        + "\nЭТАЛОННЫЕ ПРИМЕРЫ:\n"
        + ("Пример длинного сопроводительного письма. " * 400)
        + '\nВЕРНИ СТРОГО JSON: {"ok": true, "model_used": "..."}'
    )
    huge_usr = (
        "ПРОФИЛЬ КАНДИДАТА: Python, SQLite.\n"
        + "КАЛИБРОВКА ПО ПРОШЛЫМ РЕШЕНИЯМ:\n"
        + ("Старый прецедент оценки вакансии. " * 400)
        + "\nПОЛНОЕ ОПИСАНИЕ ВАКАНСИИ:\n"
        + ("Требования и задачи проекта. " * 350)
        + "\nМаркер хвоста: СЕКРЕТНОЕ_СЛОВО_42"
    )
    assert len(huge_sys) + len(huge_usr) > 25_000

    t_start = time.perf_counter()
    parsed, res = router.complete_structured(huge_sys, huge_usr, _SampleOut)
    elapsed = time.perf_counter() - t_start

    assert elapsed < 0.2, f"Обработка 402 + 413 должна выполняться за < 0.2с, заняло {elapsed:.3f}с"
    assert sleep_log == []
    assert parsed.ok is True
    assert res.model == "llama-3.3-70b-versatile"
    assert [(e[0], e[1]) for e in events] == [
        ("mistral", "mistral-large-latest"),
        ("groq", "gpt-oss-120b"),
        ("groq", "llama-3.3-70b-versatile"),
    ]
    assert events[-1][2] <= 10_000

    comp_s, comp_u = compact_prompts_for_payload_limit(huge_sys, huge_usr)
    assert len(comp_s) + len(comp_u) <= 10_000
    assert "СЕКРЕТНОЕ_СЛОВО_42" in comp_u

    # Проверяем финальный контур выживания через локальную Ollama при 429/503/402 всех облаков
    p_dead_402 = _MockCloudProvider("mistral", "mistral-large-latest", "https://api.mistral.ai/v1", "mistral_402")
    p_over_503 = _MockCloudProvider("groq", "llama-3.3-70b-versatile", "https://api.groq.com/openai/v1", "all_overloaded")

    ollama_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "job_radar.v4_intel.local_ollama_bridge.probe_local_ollama",
        lambda *a, **kw: {
            "available": True,
            "models": ["qwen2.5:7b"],
            "recommended_model": "qwen2.5:7b",
        },
    )

    def _fake_call_ollama(prompt: str, system_prompt: str = "", model: str | None = None, **kw: Any) -> str:
        ollama_calls.append({"model": model, "len": len(prompt) + len(system_prompt)})
        return json.dumps({"ok": True, "model_used": model or "qwen2.5:7b"})

    monkeypatch.setattr("job_radar.v4_intel.local_ollama_bridge.call_local_ollama", _fake_call_ollama)

    survival_router = LLMRouter([p_dead_402, p_over_503], retry_sleep_scale=0.0)
    surv_parsed, surv_res = survival_router.complete_structured("sys prompt", "user prompt", _SampleOut)
    assert surv_parsed.ok is True
    assert surv_parsed.model_used == "qwen2.5:7b"
    assert surv_res.provider == "ollama"
    assert surv_res.model == "qwen2.5:7b"
    assert len(ollama_calls) == 1
    reset_session_dead_keys()


def test_gui_setup_has_no_legacy_ctrl_k_console_banner() -> None:
    gui_src = (ROOT / "job_radar" / "gui_setup.py").read_text(encoding="utf-8")
    assert "палитру Ctrl+K" not in gui_src
    assert "Ctrl+K" not in gui_src


def test_concurrent_interview_prep_singleflight_and_401_provider_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_session_dead_keys()

    # 1. Проверяем 401 на не-Gemini провайдере (мгновенная блокировка обеих моделей) vs ротация живых ключей Gemini
    trace: list[str] = []

    class _Provider401(BaseLLMProvider):
        def __init__(self, prov_name: str, model: str, base_url: str) -> None:
            super().__init__(
                LLMProviderConfig(
                    provider="openai_compatible",
                    provider_name=prov_name,
                    model=model,
                    base_url=base_url,
                    rpm_limit=0.0,
                ),
                api_key="bad_or_key",
            )

        def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
            trace.append(f"{self.config.provider_name}:{self.config.model}")
            raise RuntimeError("401 Unauthorized: invalid_api_key")

    gem_cfg = LLMProviderConfig(provider="gemini", model="gemini-3.5-flash", api_key_env="GEMINI_API_KEY", rpm_limit=0.0)
    gem = GeminiProvider.__new__(GeminiProvider)
    BaseLLMProvider.__init__(gem, gem_cfg, "dead_gem_1,live_gem_2")
    gem._keys = ["dead_gem_1", "live_gem_2"]
    gem._key_idx = 0
    gem._clients = {}

    def _gem_complete(system_prompt: str, user_prompt: str) -> LLMCallResult:
        cur = gem.current_api_key
        trace.append(f"gemini:{cur}:{gem.config.model}")
        if cur == "dead_gem_1":
            raise RuntimeError("401 API_KEY_INVALID")
        return LLMCallResult(
            raw_text=json.dumps({"ok": True, "model_used": gem.config.model}),
            model=gem.config.model,
            provider="gemini",
        )

    monkeypatch.setattr(gem, "complete_json", _gem_complete)

    or_1 = _Provider401("openrouter", "meta-llama/llama-3.3-70b-instruct:free", "https://openrouter.ai/api/v1")
    or_2 = _Provider401("openrouter", "deepseek/deepseek-chat-v3-0324:free", "https://openrouter.ai/api/v1")
    rtr = LLMRouter([or_1, or_2, gem], retry_sleep_scale=0.0)

    out, res = rtr.complete_structured("sys", "usr", _SampleOut)
    assert out.ok is True
    assert res.model == "gemini-3.5-flash-lite"
    # Вторая модель OpenRouter НЕ вызывалась после 401 первой модели!
    assert trace == [
        "openrouter:meta-llama/llama-3.3-70b-instruct:free",
        "gemini:dead_gem_1:gemini-3.5-flash-lite",
        "gemini:live_gem_2:gemini-3.5-flash-lite",
    ]
    reset_session_dead_keys()

    # 2. Проверяем singleflight-потокобезопасность кэша POST /api/v4/interview-prep под параллельной нагрузкой
    save_gui_state(tmp_path, GuiFormState(profile_id="sf_prof", profile_name="Python", bio="Python, SQLite"))
    db = VacancyDB(tmp_path / "vacancies.db")
    vid = db.upsert_vacancy(
        {
            "profile_id": "sf_prof",
            "source": "hh",
            "external_id": "sf_1",
            "title": "Python Developer",
            "company": "Concurrency Lab",
            "url": "https://hh.ru/vacancy/7771",
            "description": "Python, SQLite, threading.",
            "score": 82,
        }
    )

    gen_calls = {"n": 0}
    gen_lock = threading.Lock()
    from job_radar.v4_intel import interview_copilot

    orig_fn = interview_copilot.generate_interview_prep

    def _slow_gen(*a: Any, **kw: Any) -> dict[str, Any]:
        with gen_lock:
            gen_calls["n"] += 1
        time.sleep(0.08)
        return orig_fn(*a, **kw)

    monkeypatch.setattr(interview_copilot, "generate_interview_prep", _slow_gen)

    srv = create_setup_server(tmp_path, port=0)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        results: list[dict[str, Any]] = []
        res_lock = threading.Lock()

        def _worker() -> None:
            r = requests.post(f"{base}/api/v4/interview-prep", json={"vacancy_id": vid}, timeout=5)
            with res_lock:
                results.append(r.json())

        workers = [threading.Thread(target=_worker) for _ in range(4)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(timeout=5)

        assert len(results) == 4
        assert all(r["ok"] is True for r in results)
        assert gen_calls["n"] == 1
        assert sum(1 for r in results if r["cached"] is False) == 1
        assert sum(1 for r in results if r["cached"] is True) == 3
    finally:
        srv.shutdown()
        srv.server_close()

