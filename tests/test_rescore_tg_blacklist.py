"""Автотесты для фикса парсера Telegram, ЧС компаний (Aston) и переоценки пограничных вакансий (rescore-borderline)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

import requests
import yaml

from job_radar.config_schema import (
    AppConfig,
    FilterConfig,
    LLMConfig,
    LLMProviderConfig,
    ProfileConfig,
    RuntimeSettings,
    ScoringConfig,
    SourcesConfig,
)
from job_radar.db import VacancyDB
from job_radar.gui_setup import build_html_page, create_setup_server
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.normalization import compile_keyword_patterns, is_blacklisted_company, parse_salary_range
from job_radar.pipeline import _passes_static_filters, rescore_borderline_vacancies
from job_radar.sources.base import Vacancy
from job_radar.sources.telegram_channels import (
    extract_telegram_title_and_company,
    parse_telegram_channel_html,
)


class _StubProvider(BaseLLMProvider):
    def __init__(self, responses: list[str], model: str = "stub-rescore") -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model=model, rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test-key")
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls.append((system_prompt, user_prompt))
        idx = min(len(self.calls) - 1, len(self._responses) - 1)
        return LLMCallResult(raw_text=self._responses[idx], model=self.config.model, provider="mock")


def test_telegram_parser_ignores_url_ids_numbers_without_currency_and_hashtag_titles() -> None:
    html_post = """
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="job_python/8210">
        <time datetime="2026-12-20T12:00:00+00:00"></time>
        <div class="tgme_widget_message_text">
          #junior<br/>
          #удаленка<br/>
          Traffic Light<br/>
          Backend-разработчик (Python/Django)<br/>
          Полная занятость<br/>
          Формат работы: можно удалённо<br/>
          У нас 15000 активных клиентов и 250000 запросов в сутки.<br/>
          Откликнуться: <a href="https://career.habr.com/vacancies/1000170621">Хабр Карьера</a>
        </div>
      </div>
    </div>
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="job_python/8211">
        <time datetime="2026-12-20T13:00:00+00:00"></time>
        <div class="tgme_widget_message_text">
          #python #remote #200k<br/>
          Компания: AutoFlow<br/>
          Вакансия: Python инженер автоматизации<br/>
          Вилка: 120 000 – 160 000 ₽ на руки<br/>
          Пишем парсеры и боты на Python, удалённо.
        </div>
      </div>
    </div>
    """
    compiled = compile_keyword_patterns(["python", "django", "автоматизация"])
    vacs = parse_telegram_channel_html(
        channel="job_python",
        html_text=html_post,
        compiled_keywords=compiled,
        job_markers=("python", "разработчик", "инженер"),
        max_per_channel=10,
        max_age_days=3650,
    )
    by_ext = {v.external_id: v for v in vacs}
    assert "job_python_8210" in by_ext
    v8210 = by_ext["job_python_8210"]
    assert v8210.title == "Backend-разработчик (Python/Django)"
    assert v8210.company == "Traffic Light"
    assert v8210.salary == "См. пост"
    assert v8210.salary_min_norm is None
    assert v8210.salary_max_norm is None

    assert "job_python_8211" in by_ext
    v8211 = by_ext["job_python_8211"]
    assert v8211.title == "Python инженер автоматизации"
    assert v8211.company == "AutoFlow"
    assert v8211.salary_min_norm == 120000
    assert v8211.salary_max_norm == 160000
    assert "120 000" in v8211.salary

    # Прямая проверка parse_salary_range с URL без контекста валюты
    no_sal = parse_salary_range(
        "Ссылки из поста: https://career.habr.com/vacancies/1000170621 | ИНН 7701234567",
        require_salary_context=True,
    )
    assert no_sal.min_rub is None
    assert no_sal.max_rub is None

    t_only, c_only = extract_telegram_title_and_company("#junior\n#remote\nAcme Corp\nPython Developer", "ch")
    assert t_only == "Python Developer"
    assert c_only == "Acme Corp"


def test_company_blacklist_case_insensitive_title_and_api_skip_new(tmp_path: Path) -> None:
    # 1. Проверка подстроки в company и title + алиас exclude_companies
    bl = ["aston", "астон", "andersen"]
    assert is_blacklisted_company("Aston", bl)
    assert is_blacklisted_company("ASTON", bl)
    assert is_blacklisted_company("ООО Астон", bl)
    assert is_blacklisted_company("Andersen Lab", bl)
    assert is_blacklisted_company("Telegram @job_python", bl, title="Python разработчик в Aston (remote)")
    assert not is_blacklisted_company("Acme Tech", bl, title="Python разработчик")

    prof = ProfileConfig.model_validate(
        {
            "id": "p_bl",
            "name": "BL Track",
            "exclude_companies": ["Aston", "Andersen"],
            "search": {"queries": ["Python"]},
        }
    )
    assert "Aston" in prof.search.company_blacklist
    vac_aston = Vacancy(
        source="hh",
        external_id="a1",
        title="Python Dev",
        company="ASTON",
        url="https://hh.ru/a1",
    )
    assert _passes_static_filters(vac_aston, prof, {}) == "blacklist"

    # 2. Проверка загрузки company_blacklist из YAML-профиля
    sample_yaml = tmp_path / "sample_bl.yaml"
    sample_yaml.write_text(
        yaml.safe_dump(
            {
                "id": "bl_yaml_test",
                "name": "BL YAML",
                "search": {"company_blacklist": ["Aston", "Астон", "Andersen"]},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    raw_active = yaml.safe_load(sample_yaml.read_text(encoding="utf-8"))
    active_bl = [str(x).lower() for x in (raw_active.get("search", {}).get("company_blacklist") or [])]
    for expected in ("aston", "астон", "andersen"):
        assert expected in active_bl

    # 3. Проверка POST /api/companies/blacklist (добавляет в YAML + переводит new в skipped, не трогая applied)
    srv_dir = tmp_path / "srv_bl"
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
                "profile_id": "p_bl",
                "profile_name": "BL Track",
                "queries": ["Python"],
            },
            timeout=5,
        )
        db = VacancyDB(srv_dir / "vacancies.db")
        vid_new = db.upsert_vacancy(
            {
                "profile_id": "p_bl",
                "source": "hh",
                "external_id": "b1",
                "title": "Python Dev",
                "company": "Aston",
                "url": "https://hh.ru/b1",
                "score": 55,
            }
        )
        vid_applied = db.upsert_vacancy(
            {
                "profile_id": "p_bl",
                "source": "hh",
                "external_id": "b2",
                "title": "Backend Dev",
                "company": "ASTON",
                "url": "https://hh.ru/b2",
                "score": 80,
            }
        )
        db.update_user_feedback(vid_applied, "applied")

        resp = requests.post(
            f"{base}/api/companies/blacklist",
            json={"profile_id": "p_bl", "company": "Aston"},
            timeout=5,
        )
        assert resp.status_code == 200
        d = resp.json()
        assert d["ok"] is True
        assert d["skipped_count"] == 1
        assert "aston" in [x.lower() for x in d["company_blacklist"]]

        row_new = db.get_vacancy_by_id(vid_new)
        row_app = db.get_vacancy_by_id(vid_applied)
        assert row_new is not None and row_new["status"] == "skipped" and row_new["user_status"] == "irrelevant"
        assert row_app is not None and row_app["status"] == "scored" and row_app["user_status"] == "applied"

        # Проверяем синхронизацию с таблицей profiles
        with sqlite3.connect(srv_dir / "vacancies.db") as conn:
            bl_json = conn.execute("SELECT company_blacklist_json FROM profiles WHERE id = 'p_bl'").fetchone()[0]
        assert "aston" in bl_json.lower()
    finally:
        srv.shutdown()
        srv.server_close()
        time.sleep(0.05)


def test_rescore_borderline_filters_sources_statuses_and_promotes_with_phase2(tmp_path: Path) -> None:
    db_path = tmp_path / "rescore.db"
    db = VacancyDB(db_path)
    profile = ProfileConfig(
        id="p_res",
        name="AI Automation",
        email="user@example.com",
        scoring=ScoringConfig(min_score=65, batch_size=6, generate_cover_letter=True),
        sources=SourcesConfig(
            enabled={
                "hh": True,
                "habr": True,
                "zarplata": True,
                "telegram": True,
                "rabota": False,
                "geekjob": False,
                "getmatch": False,
                "hh_kz": False,
                "remotive": False,
                "remoteok": False,
            }
        ),
        search=FilterConfig(queries=["Python"], company_blacklist=["aston"]),
    )
    db.sync_profiles([profile])
    db.add_learning_rule("p_res", "Поднимать практические Python/AI автоматизации", scope="scoring")
    db.save_letter_example(
        "p_res",
        vacancy_title="Python AI Builder",
        company="DemoCo",
        golden_letter="Здравствуйте! Собираю ботов на Python.\n\nEmail: user@example.com",
        learned_summary="Коротко и предметно.",
    )

    # 1) Пограничная new из hh -> поднимется в 78 и пройдёт Фазу 2
    v_promote = db.upsert_vacancy(
        {
            "profile_id": "p_res",
            "source": "hh",
            "external_id": "p1",
            "title": "Python AI Automation Builder",
            "company": "GoodTech",
            "url": "https://hh.ru/p1",
            "score": 58,
            "description": "Собирать парсеры и ботов на Python с Cursor/Claude, 100% удалённо.",
        }
    )
    # 2) Пограничная new из tg:@job_python -> упадёт в 28
    v_drop = db.upsert_vacancy(
        {
            "profile_id": "p_res",
            "source": "tg:@job_python",
            "external_id": "p2",
            "title": "Системный аналитик с C1 English",
            "company": "SpecCorp",
            "url": "https://t.me/job_python/999",
            "score": 54,
            "description": "Написание ТЗ без кода, свободный английский C1 обязателен.",
        }
    )
    # 3) Выключенный источник rabota -> НЕ должна попасть в переоценку!
    v_rabota = db.upsert_vacancy(
        {
            "profile_id": "p_res",
            "source": "rabota",
            "external_id": "p3",
            "title": "Python Script Dev",
            "company": "RabotaCo",
            "url": "https://rabota.ru/p3",
            "score": 50,
        }
    )
    # 4) Уже обработанный статус applied -> НЕ должна попасть в переоценку!
    v_applied = db.upsert_vacancy(
        {
            "profile_id": "p_res",
            "source": "hh",
            "external_id": "p4",
            "title": "Python Bot Dev",
            "company": "AppliedCo",
            "url": "https://hh.ru/p4",
            "score": 60,
        }
    )
    db.update_user_feedback(v_applied, "applied")

    # 5) Пограничная Aston -> должна отсеяться в skipped по ЧС, не попадая в LLM!
    v_aston = db.upsert_vacancy(
        {
            "profile_id": "p_res",
            "source": "hh",
            "external_id": "p5",
            "title": "Junior Analyst",
            "company": "Aston",
            "url": "https://hh.ru/p5",
            "score": 52,
        }
    )

    phase1_json = json.dumps(
        {
            "items": [
                {
                    "item_id": "0",
                    "score": 78,
                    "summary": "Практическая сборка парсеров и ботов на Python + AI.",
                    "pros": "Точное попадание в Python автоматизацию и удалёнку.",
                    "cons": "—",
                    "red_flags": "",
                },
                {
                    "item_id": "1",
                    "score": 28,
                    "summary": "Чистый системный аналитик с обязательным C1 English.",
                    "pros": "—",
                    "cons": "Нецелевая роль без сборки и обязательный C1.",
                    "red_flags": "Обязательный свободный английский C1 и отсутствие разработки.",
                },
            ]
        },
        ensure_ascii=False,
    )
    phase2_json = json.dumps(
        {
            "verdict": "clean",
            "verdict_label": "Надёжная",
            "tldr": "Удалённая сборка парсеров и ботов на Python с ИИ.",
            "has_apply_checklist": False,
            "application_requirements": [],
            "must_have_gaps": [],
            "nice_to_have_gaps": [],
            "score_breakdown": {
                "stack_tasks": 21,
                "experience_level": 19,
                "conditions_fit": 20,
                "company_clarity": 19,
            },
            "language_gap_penalty": 0,
            "non_target_role_penalty": 0,
            "reality_check": "Понятные прикладные задачи по автоматизации.",
            "red_flags": [],
            "honest_fit": ["Python и парсинг подтверждены."],
            "questions_for_hr": ["Какой формат взаимодействия с командой?"],
            "ats_gaps": "",
            "grounded_facts_used": ["Python автоматизация"],
            "cover_letter": (
                "Здравствуйте!\n\n"
                "Откликаюсь на позицию Python AI Automation Builder в GoodTech: "
                "собираю парсеры и ботов в связке с ИИ-агентами, проверяю сценарии руками и довожу до запуска.\n\n"
                "Email: user@example.com"
            ),
        },
        ensure_ascii=False,
    )
    stub = _StubProvider([phase1_json, phase2_json])
    settings = RuntimeSettings(
        config=AppConfig(profiles=[profile], llm=LLMConfig()),
        base_dir=tmp_path,
        config_path=tmp_path / "config.yaml",
        db_path=db_path,
        output_dir=tmp_path / "output",
        logs_dir=tmp_path / "logs",
    )

    res = rescore_borderline_vacancies(
        settings,
        profile_id="p_res",
        min_border=35,
        router=LLMRouter([stub]),
    )

    assert res["ok"] is True
    assert res["skipped_blacklist"] == 1
    assert res["total_candidates"] == 2
    assert res["rescored_count"] == 2
    assert res["promoted_count"] == 1
    assert res["demoted_count"] == 1
    assert res["promoted"][0]["id"] == v_promote
    assert res["promoted"][0]["old_score"] == 58
    assert res["promoted"][0]["new_score"] >= 65
    assert res["top_dropped"][0]["id"] == v_drop
    assert res["top_dropped"][0]["new_score"] == 28

    # Проверяем состояние БД: поднявшаяся получила письмо + original_cover_letter, Telegram НЕ тронут
    p_row = db.get_vacancy_by_id(v_promote)
    d_row = db.get_vacancy_by_id(v_drop)
    r_row = db.get_vacancy_by_id(v_rabota)
    a_row = db.get_vacancy_by_id(v_applied)
    aston_row = db.get_vacancy_by_id(v_aston)

    assert p_row is not None
    assert p_row["score"] >= 65
    assert "GoodTech" in p_row["cover_letter"]
    assert p_row["original_cover_letter"] == p_row["cover_letter"]
    assert p_row["sent_to_telegram"] == 0
    assert p_row["user_status"] == "new"

    assert d_row is not None and d_row["score"] == 28
    assert r_row is not None and r_row["score"] == 50  # rabota не трогалась!
    assert a_row is not None and a_row["score"] == 60 and a_row["user_status"] == "applied"  # applied не трогалась!
    assert aston_row is not None and aston_row["status"] == "skipped"  # Aston ушёл в skipped!

    # Проверяем UI-кнопки в собранном бандле v3.0
    html = build_html_page()
    assert "<title>Отклик</title>" in html
    web_dist = Path(__file__).resolve().parent.parent / "job_radar" / "web_dist"
    bundle_js = "\n".join(p.read_text(encoding="utf-8") for p in (web_dist / "assets").glob("*.js"))
    assert "Переоценка спорных (35-64%)" in bundle_js
    assert "Скрыть все вакансии этой компании (в ЧС)" in bundle_js
