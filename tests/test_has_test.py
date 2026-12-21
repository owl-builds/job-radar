"""Тесты распознавания обязательной анкеты (`has_test`), БД v11, пропуска авто-письма и UI/Telegram."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import requests

from job_radar.config_schema import (
    AppConfig,
    ProfileConfig,
    RuntimeSettings,
    ScoringConfig,
    SourcesConfig,
)
from job_radar.db import SCHEMA_VERSION, VacancyDB
from job_radar.exporters.telegram_notifier import format_report_vacancy_item, format_vacancy_card
from job_radar.gui_setup import create_setup_server
from job_radar.llm.auditor import PrecheckEnrichResponse
from job_radar.llm.scorer import BatchScoreItem, BatchScoreResponse, TwoPhaseScorer
from job_radar.pipeline import rescore_borderline_vacancies
from job_radar.sources.base import SourceContext, Vacancy
from job_radar.sources.hh import HHSource, ZarplataSource


class _FakeResponse:
    def __init__(self, *, status_code: int = 200, json_data: Any = None, text: str = "") -> None:
        self.status_code = status_code
        self._json_data = json_data
        self.text = text

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def raise_for_status(self) -> None:
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> Any:
        return self._json_data


class _FakeHttpClient:
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def get(self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None, browser: bool = False) -> _FakeResponse:
        return self._handler(url, params=params or {}, headers=headers or {}, browser=browser)


def _make_profile() -> ProfileConfig:
    return ProfileConfig(
        id="p_test",
        name="Python Automation",
        enabled=True,
        bio="Python, FastAPI, автоматизация и ИИ-агенты.",
        search={"queries": ["Python"], "max_per_source": 10},  # type: ignore[arg-type]
        scoring=ScoringConfig(min_score=65, batch_size=4, generate_cover_letter=True, strict_precheck=True),
        sources=SourcesConfig(enabled={"hh": True, "zarplata": True, "rabota": False}),
    )


def test_hh_and_zarplata_extract_has_test_from_api_ssr_and_hydrate() -> None:
    profile = _make_profile()

    # 1. API список hh.ru (has_test=True, test.required=True, has_test=False)
    def _api_handler(url: str, *, params: dict[str, Any], headers: dict[str, str], browser: bool) -> _FakeResponse:
        assert "api.hh.ru/vacancies" in url
        return _FakeResponse(
            json_data={
                "items": [
                    {
                        "id": "101",
                        "name": "Python AI Engineer",
                        "employer": {"name": "Alpha"},
                        "alternate_url": "https://hh.ru/vacancy/101",
                        "has_test": True,
                        "snippet": {"requirement": "Python", "responsibility": "Bots"},
                    },
                    {
                        "id": "102",
                        "name": "Automation Developer",
                        "employer": {"name": "Beta"},
                        "alternate_url": "https://hh.ru/vacancy/102",
                        "has_test": False,
                        "test": {"required": True},
                        "snippet": {"requirement": "FastAPI", "responsibility": "Integrations"},
                    },
                    {
                        "id": "103",
                        "name": "Backend Python",
                        "employer": {"name": "Gamma"},
                        "alternate_url": "https://hh.ru/vacancy/103",
                        "has_test": False,
                        "snippet": {"requirement": "Python", "responsibility": "API"},
                    },
                ]
            }
        )

    ctx_api = SourceContext(profile=profile, client=_FakeHttpClient(_api_handler), hh_access_token="tok")  # type: ignore[arg-type]
    hh_items, hh_errs = HHSource()._collect(ctx_api)
    assert not hh_errs
    by_id = {v.external_id: v for v in hh_items}
    assert by_id["101"].has_test is True
    assert by_id["102"].has_test is True
    assert by_id["103"].has_test is False

    # 2. API список zarplata.ru
    zp_items, zp_errs = ZarplataSource()._collect(ctx_api)
    assert not zp_errs
    zp_by_id = {v.external_id: v for v in zp_items}
    assert zp_by_id["101"].has_test is True
    assert zp_by_id["102"].has_test is True
    assert zp_by_id["103"].has_test is False

    # 3. SSR парсинг hh.ru
    ssr_state = {
        "vacancySearchResult": {
            "vacancies": [
                {"vacancyId": "201", "name": "AI Dev", "company": {"name": "SsrCo"}, "hasTest": True},
                {"vacancyId": "202", "name": "Python Dev", "company": {"name": "SsrCo2"}, "hasTest": False},
            ]
        }
    }
    ssr_html = f'<template id="HH-Lux-InitialState">{json.dumps(ssr_state)}</template>'
    ctx_ssr = SourceContext(
        profile=profile,
        client=_FakeHttpClient(lambda *a, **kw: _FakeResponse(text=ssr_html)),  # type: ignore[arg-type]
        hh_access_token="",
    )
    ssr_items, ssr_errs = HHSource()._collect(ctx_ssr)
    assert not ssr_errs
    ssr_by_id = {v.external_id: v for v in ssr_items}
    assert ssr_by_id["201"].has_test is True
    assert ssr_by_id["202"].has_test is False

    # 4. Hydrate через API (`detail.test.required = True`)
    vac_api_hyd = Vacancy(
        source="hh",
        external_id="301",
        title="AI Engineer",
        company="Delta",
        url="https://hh.ru/vacancy/301",
        has_test=False,
    )
    ctx_hyd_api = SourceContext(
        profile=profile,
        client=_FakeHttpClient(
            lambda *a, **kw: _FakeResponse(
                json_data={"description": "<p>Python FastAPI</p>", "test": {"required": True}}
            )
        ),  # type: ignore[arg-type]
    )
    hydrated_api = HHSource().hydrate(vac_api_hyd, ctx_hyd_api)
    assert hydrated_api.has_test is True
    assert hydrated_api.hydrated is True

    # 5. Hydrate zarplata.ru HTML fallback (`data-qa="vacancy-response-with-test"`)
    vac_html_hyd = Vacancy(
        source="zarplata",
        external_id="401",
        title="Python Dev",
        company="Zeta",
        url="https://www.zarplata.ru/vacancy/401",
        has_test=False,
    )

    def _html_fallback(url: str, *, params: dict[str, Any], headers: dict[str, str], browser: bool) -> _FakeResponse:
        if "api.hh.ru" in url:
            return _FakeResponse(status_code=403)
        return _FakeResponse(
            text=(
                '<div data-qa="vacancy-description">Автоматизация на Python</div>'
                '<a data-qa="vacancy-response-with-test">Откликнуться с анкетой</a>'
            )
        )

    ctx_hyd_html = SourceContext(profile=profile, client=_FakeHttpClient(_html_fallback))  # type: ignore[arg-type]
    hydrated_html = ZarplataSource().hydrate(vac_html_hyd, ctx_hyd_html)
    assert hydrated_html.has_test is True

    # 6. Дефолт для других источников (например telegram/habr) — False
    tg_vac = Vacancy(
        source="tg:@job_python",
        external_id="501",
        title="Python Bot Dev",
        company="Indie",
        url="https://t.me/job_python/501",
    )
    assert tg_vac.has_test is False
    assert tg_vac.to_dict()["has_test"] is False


def test_db_migration_v10_to_v11_preserves_rows_and_excludes_has_test_from_backfill(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v10.db"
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
            INSERT INTO vacancies (
                profile_id, source, external_id, fingerprint, title, company, url,
                status, score, user_status, user_notes, created_at, updated_at
            ) VALUES
                ('p_v10', 'hh', '1', 'fp1', 'Python AI', 'Acme', 'https://hh.ru/vacancy/1', 'scored', 82, 'saved', 'Отличная', '2026-12-20', '2026-12-20'),
                ('p_v10', 'zarplata', '2', 'fp2', 'Automation Eng', 'Beta', 'https://zarplata.ru/vacancy/2', 'scored', 76, 'new', '', '2026-12-20', '2026-12-20')
            """
        )
        conn.execute("PRAGMA user_version = 10")

    # Идемпотентная миграция v10 -> v11
    db = VacancyDB(db_path)
    db = VacancyDB(db_path)

    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 11
        cols = {row[1] for row in conn.execute("PRAGMA table_info(vacancies)").fetchall()}
        assert "has_test" in cols
        assert conn.execute("SELECT COUNT(*) FROM vacancies").fetchone()[0] == 2

    saved_row = db.get_vacancy_by_url("https://hh.ru/vacancy/1")
    assert saved_row is not None
    assert saved_row["user_status"] == "saved"
    assert saved_row["user_notes"] == "Отличная"
    assert saved_row["has_test"] is False

    # Новая вакансия с has_test=True и пустым письмом не должна попадать в автодогенерацию
    vid_test = db.upsert_vacancy(
        {
            "profile_id": "p_v10",
            "source": "hh",
            "external_id": "3",
            "title": "AI Developer (с анкетой)",
            "company": "QuizCorp",
            "url": "https://hh.ru/vacancy/3",
            "status": "scored",
            "score": 88,
            "cover_letter": "",
            "has_test": True,
        }
    )
    row_test = db.get_vacancy_by_id(vid_test)
    assert row_test is not None
    assert row_test["has_test"] is True

    # Очередь pending также сохраняет has_test
    enq = db.enqueue_pending_vacancies(
        "p_v10",
        [
            {
                "source": "hh",
                "external_id": "4",
                "title": "Pending Quiz Role",
                "company": "QueueCorp",
                "url": "https://hh.ru/vacancy/4",
                "has_test": True,
            }
        ],
    )
    assert enq == 1
    pending_rows = db.get_pending_scoring_candidates("p_v10")
    assert len(pending_rows) == 1
    assert bool(pending_rows[0]["has_test"]) is True

    # get_missing_cover_letter_candidates исключает has_test=1
    missing = db.get_missing_cover_letter_candidates("p_v10", min_score=65, limit=10)
    missing_urls = {r["url"] for r in missing}
    assert "https://hh.ru/vacancy/1" in missing_urls
    assert "https://zarplata.ru/vacancy/2" in missing_urls
    assert "https://hh.ru/vacancy/3" not in missing_urls

    # get_all_vacancies возвращает has_test
    all_vacs = {r["url"]: r for r in db.get_all_vacancies(profile_id="p_v10")}
    assert all_vacs["https://hh.ru/vacancy/3"]["has_test"] is True
    assert all_vacs["https://hh.ru/vacancy/1"]["has_test"] is False


def test_phase2_skips_auto_letter_for_has_test_but_keeps_audit_and_manual_generate(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    profile = _make_profile()
    recorded_phase2_calls: list[dict[str, str]] = []
    editor_calls: list[str] = []

    class _MockRouter:
        is_available = True

        def for_phase2(self) -> _MockRouter:
            return self

        def complete_structured(
            self,
            system_prompt: str,
            user_prompt: str,
            schema: type[Any],
        ) -> tuple[Any, Any]:
            meta = SimpleNamespace(provider="mock", model="mock-llm")
            if schema is BatchScoreResponse:
                items = []
                for idx in range(user_prompt.count("--- ITEM_ID:")):
                    items.append(
                        BatchScoreItem(
                            item_id=str(idx),
                            score=82,
                            summary="Отличное совпадение по Python и автоматизации.",
                            pros="Python, автоматизация, ИИ-агенты",
                            cons="Нет коммерческого Kubernetes",
                            red_flags="",
                        )
                    )
                return BatchScoreResponse(items=items), meta

            assert schema is PrecheckEnrichResponse
            recorded_phase2_calls.append({"system": system_prompt, "user": user_prompt})
            # Специально возвращаем непустой cover_letter, чтобы убедиться, что для has_test=True код всё равно его обнулит
            return (
                PrecheckEnrichResponse(
                    verdict="clean",
                    verdict_label="Надёжная",
                    tldr="Автоматизация бизнес-процессов на Python.",
                    score_breakdown={
                        "stack_tasks": 21,
                        "experience_level": 20,
                        "conditions_fit": 21,
                        "company_clarity": 20,
                    },
                    reality_check="Реальные задачи по сборке интеграций без холодных звонков.",
                    red_flags=[],
                    honest_fit=["Python и автоматизация подтверждены в профиле."],
                    questions_for_hr=["Какой стек очередей используется?"],
                    cover_letter="Здравствуйте! Сгенерированный текст письма для проверки фильтра.",
                ),
                meta,
            )

    def _spy_refine(cover_letter: str, **kwargs: Any) -> Any:
        editor_calls.append(str(kwargs.get("vacancy_title") or ""))

        class _Res:
            def __init__(self, txt: str) -> None:
                self.cover_letter = txt
                self.llm_model = "mock:mock-llm"
                self.letter_warnings: list[str] = []

        return _Res(cover_letter)

    monkeypatch.setattr("job_radar.llm.scorer.refine_cover_letter_with_editor", _spy_refine)

    vac_with_test = Vacancy(
        source="hh",
        external_id="t1",
        title="AI Automation Engineer (Анкета)",
        company="QuizTech",
        url="https://hh.ru/vacancy/t1",
        description="Разработка автоматизаций и ботов на Python.",
        has_test=True,
    )
    vac_normal = Vacancy(
        source="hh",
        external_id="t2",
        title="Python Automation Developer",
        company="NormalTech",
        url="https://hh.ru/vacancy/t2",
        description="Разработка автоматизаций и API на Python.",
        has_test=False,
    )

    scorer = TwoPhaseScorer(
        router=_MockRouter(),  # type: ignore[arg-type]
        profile=profile,
        letter_examples=[{"vacancy_title": "Эталон", "golden_letter": "Живой пример письма."}],
    )
    outcomes = scorer.score_vacancies([vac_with_test, vac_normal])
    assert len(outcomes) == 2

    out_test, out_normal = outcomes[0], outcomes[1]
    # Вакансия с анкетой: аудит выполнен, но письмо пропущено и промпт облегчён
    assert out_test.status == "scored"
    assert out_test.score == 82
    assert out_test.audit_verdict == "clean"
    assert out_test.pros == "Python, автоматизация, ИИ-агенты"
    assert out_test.cover_letter == ""
    assert out_test.original_cover_letter == ""
    assert out_test.cover_letter_model == ""
    parsed_test_audit = json.loads(out_test.deep_audit_json)
    assert parsed_test_audit["verdict"] == "clean"
    assert parsed_test_audit["honest_fit"] == ["Python и автоматизация подтверждены в профиле."]
    assert parsed_test_audit["honest_cover_letter"] == ""

    # Для has_test=True системный промпт Фазы 2 не тратил токены на правила письма и эталоны
    assert "ПРАВИЛА ГЕНЕРАЦИИ СОПРОВОДИТЕЛЬНОГО ПИСЬМА" not in recorded_phase2_calls[0]["system"]
    assert "ЭТАЛОННЫЕ ПРИМЕРЫ ЖИВОГО СТИЛЯ" not in recorded_phase2_calls[0]["user"]
    # Для обычной вакансии — письмо сгенерировано и прошёл letter_guard
    assert "ПРАВИЛА ГЕНЕРАЦИИ СОПРОВОДИТЕЛЬНОГО ПИСЬМА" in recorded_phase2_calls[1]["system"]
    assert out_normal.cover_letter != ""
    assert editor_calls == ["Python Automation Developer"]

    # Проверяем rescore_borderline_vacancies: поднятая has_test-вакансия получает аудит, но БЕЗ письма
    db_path = tmp_path / "vacancies.db"
    db = VacancyDB(db_path)
    vid = db.upsert_vacancy(
        {
            "profile_id": profile.id,
            "source": "hh",
            "external_id": "b1",
            "title": "Borderline Quiz Role",
            "company": "QuizBorder",
            "url": "https://hh.ru/vacancy/b1",
            "description": "Python FastAPI автоматизация.",
            "status": "scored",
            "score": 58,
            "has_test": True,
        }
    )

    fallback_gen_called = False

    def _forbid_fallback(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal fallback_gen_called
        fallback_gen_called = True
        return {"cover_letter": "НЕ ДОЛЖНО ВЫЗЫВАТЬСЯ"}

    monkeypatch.setattr("job_radar.pipeline.generate_cover_letter_for_vacancy", _forbid_fallback)

    settings = RuntimeSettings(
        base_dir=tmp_path,
        config_path=tmp_path / "config.yaml",
        db_path=db_path,
        output_dir=tmp_path / "output",
        logs_dir=tmp_path / "logs",
        config=AppConfig(profiles=[profile]),
    )
    rescore_res = rescore_borderline_vacancies(
        settings,
        profile_id=profile.id,
        min_border=35,
        max_border=65,
        router=_MockRouter(),  # type: ignore[arg-type]
    )
    assert rescore_res["promoted_count"] == 1
    assert fallback_gen_called is False
    rescored_row = db.get_vacancy_by_id(vid)
    assert rescored_row is not None
    assert rescored_row["score"] == 82
    assert rescored_row["audit_verdict"] == "clean"
    assert rescored_row["cover_letter"] == ""
    assert rescored_row["has_test"] is True

    # Проверяем, что ручной эндпоинт POST /api/vacancies/generate-letter продолжает работать для has_test=True
    def _manual_gen(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "cover_letter": "Здравствуйте! Вручную сгенерированное письмо по нажатию кнопки.",
            "has_apply_checklist": False,
            "apply_checklist": [],
            "letter_warnings": [],
            "llm_model": "mock:manual-model",
        }

    (tmp_path / "config.yaml").write_text("version: 2\n", encoding="utf-8")
    monkeypatch.setattr("job_radar.gui_setup.generate_cover_letter_for_vacancy", _manual_gen)
    monkeypatch.setattr("job_radar.gui_setup.load_runtime_settings", lambda **kwargs: settings)
    monkeypatch.setattr("job_radar.gui_setup.LLMRouter.from_config", lambda cfg: _MockRouter())

    srv = create_setup_server(tmp_path, port=0)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        r_gen = requests.post(
            f"{base}/api/vacancies/generate-letter",
            json={"id": vid, "url": "https://hh.ru/vacancy/b1"},
            timeout=5,
        )
        assert r_gen.status_code == 200
        payload = r_gen.json()
        assert payload["ok"] is True
        assert "Вручную сгенерированное письмо" in payload["cover_letter"]
        updated_row = db.get_vacancy_by_id(vid)
        assert updated_row is not None
        assert "Вручную сгенерированное письмо" in updated_row["cover_letter"]
        assert updated_row["has_test"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_has_test_ui_ai_export_and_telegram_formatting() -> None:
    vac_test = {
        "title": "Python AI Engineer",
        "company": "QuizTech",
        "score": 84,
        "salary": "от 180 000 ₽",
        "location": "Удалённо",
        "source": "hh",
        "url": "https://hh.ru/vacancy/999",
        "has_test": True,
    }
    vac_plain = {**vac_test, "has_test": False}

    tg_line_test = format_report_vacancy_item(1, vac_test)
    tg_line_plain = format_report_vacancy_item(1, vac_plain)
    assert "📝 анкета" in tg_line_test
    assert "📝 анкета" not in tg_line_plain

    tg_card_test = format_vacancy_card(1, vac_test)
    assert "📝 Анкета" in tg_card_test

    web_dist = Path(__file__).resolve().parent.parent / "job_radar" / "web_dist"
    bundle_js = "\n".join(p.read_text(encoding="utf-8") for p in (web_dist / "assets").glob("*.js"))
    assert "Есть анкета на сайте" in bundle_js
    assert "открывается анкета работодателя" in bundle_js
    assert "- **Анкета при отклике:** Да (требуется заполнить форму на площадке)" in bundle_js
