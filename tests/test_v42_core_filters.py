"""Юнит-тесты Backend Core v4.2.0: фильтры рынка/KZT, род и язык писем, статусы площадок, журнал отсева и EN-источники."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from job_radar.config_schema import (
    AppConfig,
    CandidateFactSheet,
    FilterConfig,
    LLMProviderConfig,
    ProfileConfig,
    ScoringConfig,
    SourcesConfig,
)
from job_radar.db import VacancyDB
from job_radar.llm.letter_guard import (
    detect_cover_letter_violations,
    refine_cover_letter_with_editor,
    validate_and_fix_cover_letter,
)
from job_radar.llm.prompts import PromptBuilder
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.llm.scorer import TwoPhaseScorer
from job_radar.pipeline import _format_static_skip_reason, _passes_static_filters
from job_radar.sources.arbeitnow import ArbeitnowSource
from job_radar.sources.base import SourceContext, Vacancy
from job_radar.sources.hh import HHKzSource, HHSource
from job_radar.sources.jobicy import JobicySource
from job_radar.sources.registry import ensure_builtin_sources_loaded, get_source, list_registered_sources
from job_radar.sources.weworkremotely import WeWorkRemotelySource
from job_radar.v42_filters_api import (
    apply_market_preset,
    compute_source_health,
    get_rejected_vacancies,
    handle_v42_filters_get,
    handle_v42_filters_post,
    manual_import_vacancy,
    restore_rejected_vacancy,
    update_company_blacklist,
)


class _StubHttpResp:
    def __init__(self, *, status_code: int = 200, json_data: Any = None, text: str = "") -> None:
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._json = json_data
        self.text = text

    def json(self) -> Any:
        return self._json

    def raise_for_status(self) -> None:
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")


class _StubHttpClient:
    def __init__(self, *, get_fn: Any = None, json_fn: Any = None) -> None:
        self._get_fn = get_fn
        self._json_fn = json_fn
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, params: dict[str, Any] | None = None, **_kwargs: Any) -> _StubHttpResp:
        p = dict(params or {})
        self.calls.append((url, p))
        if self._get_fn is None:
            raise RuntimeError("Network disabled in unit test")
        return self._get_fn(url, p)

    def get_json(self, url: str, params: dict[str, Any] | None = None, **_kwargs: Any) -> Any:
        p = dict(params or {})
        self.calls.append((url, p))
        if self._json_fn is None:
            raise RuntimeError("Network disabled in unit test")
        return self._json_fn(url, p)


class _SeqMockProvider(BaseLLMProvider):
    def __init__(self, responses: list[str]) -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model="mock-v42", rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test-key")
        self._responses = list(responses)
        self.prompts_seen: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.prompts_seen.append((system_prompt, user_prompt))
        raw = self._responses.pop(0) if self._responses else "{}"
        return LLMCallResult(
            raw_text=raw,
            provider="mock",
            model=self.config.model,
            input_tokens=50,
            output_tokens=50,
        )


# 1. Фикс KZT и Казахстана на hh.ru + страховочный фильтр в pipeline.py
def test_hh_ru_blocks_kzt_and_kazakhstan_when_ru_market_and_allows_cis() -> None:
    api_items = [
        {
            "id": "ru_1",
            "name": "Менеджер ВЭД",
            "employer": {"name": "ООО Логистика"},
            "area": {"name": "Москва"},
            "salary": {"from": 150000, "to": 200000, "currency": "RUR", "gross": False},
            "alternate_url": "https://hh.ru/vacancy/ru_1",
            "snippet": {"requirement": "Китай, импорт", "responsibility": "Закупки"},
        },
        {
            "id": "kz_curr",
            "name": "Менеджер ВЭД (удалённо)",
            "employer": {"name": "ТОО Азия Трейд"},
            "area": {"name": "Удалённо"},
            "salary": {"from": 600000, "to": 800000, "currency": "KZT", "gross": True},
            "alternate_url": "https://hh.ru/vacancy/kz_curr",
            "snippet": {"requirement": "Импорт", "responsibility": "Поставки"},
        },
        {
            "id": "kz_city",
            "name": "Специалист по закупкам",
            "employer": {"name": "Steppe Trade"},
            "area": {"name": "Алматы"},
            "salary": None,
            "alternate_url": "https://hh.ru/vacancy/kz_city",
            "snippet": {"requirement": "Закупки", "responsibility": "Контракты"},
        },
        {
            "id": "kz_domain",
            "name": "Логист международник",
            "employer": {"name": "Nomad"},
            "area": {"name": "Удалённо"},
            "salary": None,
            "alternate_url": "https://hh.kz/vacancy/kz_domain",
            "snippet": {"requirement": "ВЭД", "responsibility": "Таможня"},
        },
    ]

    prof_ru = ProfileConfig(
        id="ved_ru",
        target_market="ru",
        search=FilterConfig(queries=["Менеджер ВЭД"]),
        sources=SourcesConfig(enabled={"hh": True, "hh_kz": False}),
    )
    client_ru = _StubHttpClient(
        get_fn=lambda _u, _p: _StubHttpResp(json_data={"items": api_items})
    )
    ctx_ru = SourceContext(profile=prof_ru, client=client_ru, hh_access_token="token")  # type: ignore[arg-type]
    items_ru, errs_ru = HHSource()._collect(ctx_ru)
    assert errs_ru == []
    assert client_ru.calls[0][1].get("area") == "113"
    assert [v.external_id for v in items_ru] == ["ru_1"]

    # Проверка SSR-режима: area=113 и отсев Астаны / KZT
    ssr_state = {
        "vacancySearchResult": {
            "vacancies": [
                {
                    "vacancyId": "ssr_ru",
                    "name": "Менеджер по закупкам",
                    "company": {"name": "Альфа"},
                    "area": {"name": "Санкт-Петербург"},
                    "compensation": {"from": 130000, "currencyCode": "RUR"},
                    "links": {"desktop": "https://hh.ru/vacancy/ssr_ru"},
                },
                {
                    "vacancyId": "ssr_kz",
                    "name": "Менеджер по закупкам",
                    "company": {"name": "Бета КЗ"},
                    "area": {"name": "Астана"},
                    "compensation": {"from": 500000, "currencyCode": "KZT"},
                    "links": {"desktop": "https://hh.ru/vacancy/ssr_kz"},
                },
            ]
        }
    }
    ssr_html = f'<html><body><template id="HH-Lux-InitialState">{json.dumps(ssr_state)}</template></body></html>'
    client_ssr = _StubHttpClient(get_fn=lambda _u, _p: _StubHttpResp(text=ssr_html))
    ctx_ssr = SourceContext(profile=prof_ru, client=client_ssr, hh_access_token="")  # type: ignore[arg-type]
    ssr_items, _ = HHSource()._collect(ctx_ssr)
    assert client_ssr.calls[0][1].get("area") == "113"
    assert [v.external_id for v in ssr_items] == ["ssr_ru"]

    # При target_market='cis' и включённом hh_kz Казахстан и KZT пропускаются
    prof_cis = ProfileConfig(
        id="ved_cis",
        target_market="cis",
        search=FilterConfig(queries=["Менеджер ВЭД"]),
        sources=SourcesConfig(enabled={"hh": True, "hh_kz": True}),
    )
    client_cis = _StubHttpClient(
        get_fn=lambda _u, _p: _StubHttpResp(json_data={"items": api_items})
    )
    ctx_cis = SourceContext(profile=prof_cis, client=client_cis, hh_access_token="token")  # type: ignore[arg-type]
    items_cis, _ = HHSource()._collect(ctx_cis)
    assert "area" not in client_cis.calls[0][1]
    assert len(items_cis) == 4

    # HHKzSource также не блокирует свои вакансии
    kz_items, _ = HHKzSource()._collect(ctx_cis)
    assert len(kz_items) == 4

    # Страховочный фильтр pipeline.py отсекает KZT на рынке ru с причиной country_currency
    leaked_kzt = Vacancy(
        source="telegram",
        external_id="tg_kz_1",
        title="Закупщик ВЭД",
        company="Trade KZ",
        url="https://t.me/ved/10",
        salary="750 000 ₸",
        salary_currency="KZT",
        location="Шымкент",
    )
    reason_ru = _passes_static_filters(leaked_kzt, prof_ru, {"RUB": 1.0, "KZT": 0.19})
    assert reason_ru == "country_currency"
    assert _format_static_skip_reason(reason_ru) == "Другая страна или валюта"
    assert _passes_static_filters(leaked_kzt, prof_cis, {"RUB": 1.0, "KZT": 0.19}) is None


# 2. Женский, мужской, нейтральный род и EN в prompts.py и letter_guard.py + запрет длинных тире
def test_gender_modes_and_english_in_prompts_and_letter_guard() -> None:
    prof_female = ProfileConfig(
        id="anna_ved",
        name="Анна",
        gender_mode="female",
        target_language="ru",
        email="anna@example.com",
    )
    pb_f = PromptBuilder(prof_female)
    sys_f = pb_f.build_standalone_letter_system_prompt()
    fu_sys_f, _ = pb_f.build_followup_prompts({"title": "Менеджер ВЭД", "company": "ИмпортПро"})
    assert "СТРОГО ЖЕНСКИЙ РОД" in sys_f
    assert "работала" in sys_f and "готова" in sys_f
    assert "СТРОГО ЖЕНСКИЙ РОД" in fu_sys_f

    # Черновик с мужскими глаголами 1-го лица, длинными тире, но 3-м лицом мужского рода про сервис
    male_draft = (
        "Здравствуйте!\n\n"
        "Я работал в сфере внешних закупок — я занимался контрактами и я вёл переговоры с фабриками. "
        "Сервис работал без сбоев, а я собрал отчётность и я смог сократить сроки доставки.\n\n"
        "Я готов подключиться к задачам – буду рад обсудить детали!\n"
        "Email: anna@example.com"
    )
    viols_f = detect_cover_letter_violations(male_draft, profile=prof_female)
    assert any("gender_mode='female'" in v for v in viols_f)

    fixed_f, warns_f = validate_and_fix_cover_letter(male_draft, profile=prof_female)
    assert "—" not in fixed_f and "–" not in fixed_f
    assert "Я работала" in fixed_f
    assert "я занималась" in fixed_f
    assert "я вела" in fixed_f
    assert "я собрала" in fixed_f
    assert "я смогла" in fixed_f
    assert "Я готова подключиться" in fixed_f
    assert "буду рада обсудить" in fixed_f
    # 3-е лицо «Сервис работал» не должно сломаться в женский род
    assert "Сервис работал" in fixed_f
    assert any("женский" in w.lower() for w in warns_f)

    # Мужской род: ловит и чинит женские глаголы 1-го лица, сохраняя 3-е лицо женского рода («система работала»)
    prof_male = ProfileConfig(id="ivan_dev", gender_mode="male", target_language="ru", email="ivan@example.com")
    female_draft = (
        "Здравствуйте!\n\n"
        "Я работала с поставщиками и я разрабатывала регламенты. Система работала стабильно.\n"
        "Готова обсудить задачи, буду рада обратной связи!\n"
        "Email: ivan@example.com"
    )
    viols_m = detect_cover_letter_violations(female_draft, profile=prof_male)
    assert any("gender_mode='male'" in v for v in viols_m)
    fixed_m, _ = validate_and_fix_cover_letter(female_draft, profile=prof_male)
    assert "Я работал" in fixed_m
    assert "я разрабатывал" in fixed_m
    assert "Система работала" in fixed_m
    assert "Готов обсудить" in fixed_m
    assert "буду рад обратной связи" in fixed_m

    # Нейтральный режим: убирает «я готов/готова» и «буду рад/рада» без дублей инфинитивов
    prof_neutral = ProfileConfig(id="neutral_p", gender_mode="neutral", target_language="ru", email="n@example.com")
    sys_n = PromptBuilder(prof_neutral).build_standalone_letter_system_prompt()
    assert "НЕЙТРАЛЬНАЯ" in sys_n and "могу подключиться" in sys_n
    neutral_draft = "Здравствуйте!\n\nЯ готова подключиться к проекту. Буду рада обсудить задачи!\nEmail: n@example.com"
    viols_n = detect_cover_letter_violations(neutral_draft, profile=prof_neutral)
    assert any("gender_mode='neutral'" in v for v in viols_n)
    fixed_n, _ = validate_and_fix_cover_letter(neutral_draft, profile=prof_neutral)
    assert "Могу подключиться к проекту" in fixed_n
    assert "С интересом обсужу задачи" in fixed_n
    assert "готов" not in fixed_n.lower()
    assert "рада" not in fixed_n.lower()

    # Английский язык (синхронизация target_language <-> language) + проход редактора
    prof_en = ProfileConfig(id="en_p", target_language="en", gender_mode="female", email="en@example.com")
    assert prof_en.language == "en"
    sys_en = PromptBuilder(prof_en).build_standalone_letter_system_prompt()
    assert "in English" in sys_en
    assert "natural business English" in sys_en
    fixed_en, _ = validate_and_fix_cover_letter(
        "Hello! I built supply workflows — 2023–2025 — glad to connect. Email: en@example.com",
        profile=prof_en,
    )
    assert "—" not in fixed_en and "–" not in fixed_en
    assert "2023-2025" in fixed_en

    # Проверка полного цикла refine_cover_letter_with_editor при gender_mode='female'
    editor_prov = _SeqMockProvider(
        [
            json.dumps(
                {
                    "cover_letter": "Здравствуйте!\n\nЯ работала с контрактами и вела поставки. Буду рада обсудить детали!\nEmail: anna@example.com",
                    "changes_made": ["исправлен род на женский"],
                },
                ensure_ascii=False,
            )
        ]
    )
    router = LLMRouter(providers=[editor_prov], retry_sleep_scale=0.0, allow_create_sibling=False)
    guard_res = refine_cover_letter_with_editor(
        male_draft,
        vacancy_title="Менеджер ВЭД",
        vacancy_company="ИмпортПро",
        vacancy_description="Закупки и логистика.",
        profile=prof_female,
        router=router,
    )
    assert guard_res.editor_passes == 1
    assert "Я работала" in guard_res.cover_letter
    assert "—" not in guard_res.cover_letter


# 3. Зачистка технарского жаргона («штраф», «бонус +», «без прямой сборки», «penalty») из причин скоринга
def test_scoring_reasons_have_no_technical_jargon_or_em_dashes() -> None:
    prof = ProfileConfig(
        id="clean_reasons",
        languages={"ru": "родной", "en": "A2 со словарём"},
        scoring=ScoringConfig(min_score=50, generate_cover_letter=False),
    )
    vac = Vacancy(
        source="hh",
        external_id="j1",
        title="Системный аналитик (English C1)",
        company=" EnterpriseCo ",
        url="https://hh.ru/vacancy/j1",
        description=(
            "Обязанности: написание ТЗ и ежедневные переговоры с иностранными заказчиками на английском (уровень C1). "
            "Требования: свободный разговорный английский C1."
        ),
        hydrated=True,
    )
    p1 = json.dumps(
        {
            "items": [
                {
                    "item_id": "0",
                    "score": 78,
                    "summary": "Системный анализ — без прямой сборки (штраф -15)",
                    "pros": "Опыт с таблицами (бонус +10 баллов)",
                    "cons": "Нужен C1 (penalty 15)",
                    "red_flags": "Смежная роль (штраф -20)",
                }
            ]
        },
        ensure_ascii=False,
    )
    p2 = json.dumps(
        {
            "verdict": "clean",
            "verdict_label": "Надёжная",
            "tldr": "Аналитика — без сборки кода (штраф -15)",
            "must_have_gaps": ["английский C1"],
            "nice_to_have_gaps": [],
            "score_breakdown": {"stack_tasks": 14, "experience_level": 16, "conditions_fit": 22, "company_clarity": 22},
            "language_gap_penalty": 18,
            "non_target_role_penalty": 15,
            "reality_check": "Работа без прямой сборки — действует штраф -15.",
            "red_flags": [],
            "honest_fit": ["Базовый опыт — штраф за язык."],
            "questions_for_hr": [],
            "grounded_facts_used": [],
            "cover_letter": "",
        },
        ensure_ascii=False,
    )
    router = LLMRouter(providers=[_SeqMockProvider([p1, p2])], retry_sleep_scale=0.0, allow_create_sibling=False)
    out = TwoPhaseScorer(router=router, profile=prof).score_vacancies([vac])[0]
    audit = json.loads(out.deep_audit_json)

    visible_blobs = [
        out.summary,
        out.pros,
        out.cons,
        out.red_flags,
        audit["tldr"],
        audit["reality_check"],
        *audit["red_flags"],
        *audit["honest_fit"],
    ]
    forbidden_tokens = ("штраф", "бонус +", "без прямой сборки", "penalty", "—", "–")
    for text in visible_blobs:
        low = text.lower()
        for bad in forbidden_tokens:
            assert bad not in low, f"Найден запрещённый технарский маркер '{bad}' в строке: {text}"
    assert "процент совпадения снижен" in out.red_flags.lower()


# 4. Все 5 статусов compute_source_health
def test_compute_source_health_all_five_states() -> None:
    assert compute_source_health(12, 3, enabled=False, last_error="") == {
        "health_code": "disabled",
        "health_label": "Выключена",
        "rejected_count": 9,
    }
    assert compute_source_health(5, 0, enabled=True, last_error="HTTP 502 Bad Gateway") == {
        "health_code": "error",
        "health_label": "Ошибка сбора",
        "rejected_count": 5,
    }
    assert compute_source_health(15, 4, enabled=True, last_error="") == {
        "health_code": "matched",
        "health_label": "Есть совпадения",
        "rejected_count": 11,
    }
    assert compute_source_health(8, 0, enabled=True, last_error="") == {
        "health_code": "no_matches",
        "health_label": "Нет подходящих",
        "rejected_count": 8,
    }
    assert compute_source_health(0, 0, enabled=True, last_error="") == {
        "health_code": "empty_ok",
        "health_label": "0 по запросу",
        "rejected_count": 0,
    }


# 5. Журнал отсеянных вакансий (get_rejected_vacancies) + возврат во Входящие (restore_rejected_vacancy)
def test_get_rejected_vacancies_and_restore_to_inbox(tmp_path: Path) -> None:
    db = VacancyDB(tmp_path / "test_rejections.db")
    prof = ProfileConfig(id="ved", name="ВЭД", scoring=ScoringConfig(min_score=65))
    db.sync_profiles([prof])

    id_kzt = db.save_skipped(
        "ved",
        {
            "source": "hh",
            "external_id": "r_kzt",
            "title": "Логист Алматы",
            "company": "Steppe",
            "salary": "600 000 KZT",
            "salary_currency": "KZT",
            "location": "Алматы",
            "url": "https://hh.kz/vacancy/1",
        },
        "Другая страна или валюта",
    )
    db.save_skipped(
        "ved",
        {
            "source": "hh",
            "external_id": "r_stop",
            "title": "Курьер со своим авто",
            "company": "БыстроДоставка",
            "url": "https://hh.ru/vacancy/2",
        },
        "Стоп-слова или чёрный список",
    )
    db.save_skipped(
        "ved",
        {
            "source": "rabota",
            "external_id": "r_dup",
            "title": "Менеджер ВЭД",
            "company": "ИмпортГрупп",
            "url": "https://rabota.ru/vacancy/3",
        },
        "Дубликат",
    )
    db.save_skipped(
        "ved",
        {
            "source": "zarplata",
            "external_id": "r_geo",
            "title": "Специалист по таможне (офис)",
            "company": "СибирьЛогистик",
            "url": "https://zarplata.ru/vacancy/4",
        },
        "Офис / не подходит формат",
    )
    id_low = db.upsert_vacancy(
        {
            "profile_id": "ved",
            "source": "hh",
            "external_id": "r_low",
            "title": "Младший оператор склада",
            "company": "СкладСервис",
            "salary": "60 000 RUB",
            "url": "https://hh.ru/vacancy/5",
            "description": "Приёмка накладных на складе.",
            "status": "scored",
            "score": 42,
            "summary": "Складской учёт без ВЭД.",
            "deep_audit_json": json.dumps({"verdict": "high_risk"}, ensure_ascii=False),
        }
    )

    rep_all = get_rejected_vacancies(db, profile_id="ved")
    assert rep_all["ok"] is True
    assert rep_all["total_rejected"] == 5
    codes = {x["code"]: x["count"] for x in rep_all["by_reason"]}
    assert codes["country_currency"] == 1
    assert codes["stop_or_blacklist"] == 1
    assert codes["duplicate"] == 1
    assert codes["wrong_format"] == 1
    assert codes["low_score"] == 1

    # Фильтр по конкретному источнику hh -> 3 карточки
    rep_hh = get_rejected_vacancies(db, source="hh", profile_id="ved")
    assert rep_hh["total_rejected"] == 3
    assert all(it["source"] == "hh" for it in rep_hh["items"])

    # До восстановления Входящие (score >= 65, audit_verdict='passed') пусты
    inbox_before = db.list_vacancies(
        profile_id="ved",
        user_status="new",
        min_score=65,
        audit_verdict="passed",
        strict_precheck=True,
    )
    assert inbox_before["items"] == []

    # Восстанавливаем и skipped-карточку, и low_score/high_risk карточку
    res1 = restore_rejected_vacancy(db, id_kzt)
    res2 = restore_rejected_vacancy(db, id_low)
    assert res1 == {"ok": True, "id": id_kzt}
    assert res2 == {"ok": True, "id": id_low}

    inbox_after = db.list_vacancies(
        profile_id="ved",
        user_status="new",
        min_score=65,
        audit_verdict="passed",
        strict_precheck=True,
    )
    restored_ids = {it["id"] for it in inbox_after["items"]}
    assert id_kzt in restored_ids
    assert id_low in restored_ids

    rep_after = get_rejected_vacancies(db, profile_id="ved")
    assert rep_after["total_rejected"] == 3


# 6. Синхронизация и обновление company_blacklist (add / remove) в YAML и БД
def test_update_company_blacklist_add_and_remove(tmp_path: Path) -> None:
    prof_mem = ProfileConfig(id="p1", company_blacklist=["ООО Спам"])
    assert prof_mem.company_blacklist == ["ООО Спам"]
    assert prof_mem.search.company_blacklist == ["ООО Спам"]
    prof_mem.company_blacklist = ["ООО Спам", "Рога и Копыта"]
    assert prof_mem.search.company_blacklist == ["ООО Спам", "Рога и Копыта"]

    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    ext_prof_path = profiles_dir / "ved.yaml"
    ext_prof_path.write_text(
        yaml.safe_dump(
            {
                "id": "ved",
                "name": "ВЭД Профиль",
                "search": {"queries": ["ВЭД"], "company_blacklist": ["СтараяКонтора"]},
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {"version": 2, "active_profile_id": "ved", "profile_files": ["profiles/ved.yaml"]},
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    db = VacancyDB(tmp_path / "bl.db")
    vid = db.upsert_vacancy(
        {
            "profile_id": "ved",
            "source": "hh",
            "external_id": "b1",
            "title": "Менеджер ВЭД",
            "company": "ООО ТоксикКорп",
            "url": "https://hh.ru/vacancy/b1",
            "status": "scored",
            "score": 82,
        }
    )

    added = update_company_blacklist(cfg_path, "add", "ТоксикКорп", profile_id="ved", db=db)
    assert added["ok"] is True
    assert added["company_blacklist"] == ["СтараяКонтора", "ТоксикКорп"]
    saved_vac = db.get_vacancy_by_id(vid)
    assert saved_vac is not None and saved_vac["status"] == "skipped"

    removed = update_company_blacklist(cfg_path, "remove", "ТоксикКорп", profile_id="ved", db=db)
    assert removed["company_blacklist"] == ["СтараяКонтора"]
    raw_after = yaml.safe_load(ext_prof_path.read_text(encoding="utf-8"))
    assert raw_after["search"]["company_blacklist"] == ["СтараяКонтора"]


# 7. Пресеты рынков и профессий apply_market_preset (не-IT, IT, СНГ, Global EN)
def test_apply_market_preset_matrix_and_persistence(tmp_path: Path) -> None:
    # Онбординг до создания config.yaml на диске (не должен падать!)
    missing_cfg = tmp_path / "not_created_yet.yaml"
    ru_ved = apply_market_preset(missing_cfg, "ru", "ru", "business_ved")
    assert ru_ved["ok"] is True
    es_ved = ru_ved["enabled_sources"]
    assert es_ved["hh"] is True and es_ved["rabota"] is True and es_ved["zarplata"] is True
    assert es_ved["habr"] is False and es_ved["geekjob"] is False and es_ved["getmatch"] is False
    assert es_ved["telegram"] is False and es_ved["telegram_channels"] is False
    assert es_ved["hh_kz"] is False
    assert es_ved["arbeitnow"] is False and es_ved["jobicy"] is False and es_ved["weworkremotely"] is False

    # ru + it -> включает и РФ, и IT-площадки, но не hh_kz и не EN
    ru_it = apply_market_preset(None, "ru", "ru", "it")
    es_it = ru_it["enabled_sources"]
    assert es_it["hh"] is True and es_it["habr"] is True and es_it["geekjob"] is True
    assert es_it["getmatch"] is True and es_it["telegram"] is True
    assert es_it["hh_kz"] is False and es_it["remotive"] is False

    # cis + creative -> включает РФ + hh_kz, без IT и без EN
    cis_cr = apply_market_preset(None, "cis", "ru", "creative")
    assert cis_cr["enabled_sources"]["hh"] is True
    assert cis_cr["enabled_sources"]["hh_kz"] is True
    assert cis_cr["enabled_sources"]["habr"] is False

    # global_en -> принудительно ставит target_language='en', включает 5 EN-площадок и выключает RU/KZ
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {"version": 2, "profiles": [{"id": "main", "name": "Main"}]},
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    glob = apply_market_preset(cfg_path, "global_en", "ru", "it", profile_id="main")
    assert glob["target_language"] == "en"
    es_glob = glob["enabled_sources"]
    for en_src in ("remotive", "remoteok", "arbeitnow", "jobicy", "weworkremotely"):
        assert es_glob[en_src] is True
    for local_src in ("hh", "hh_kz", "rabota", "zarplata", "habr", "geekjob", "getmatch", "telegram"):
        assert es_glob[local_src] is False

    reloaded = AppConfig.model_validate(yaml.safe_load(cfg_path.read_text(encoding="utf-8")))
    assert reloaded.profiles[0].target_market == "global_en"
    assert reloaded.profiles[0].target_language == "en"
    assert reloaded.profiles[0].sources.enabled["arbeitnow"] is True
    assert reloaded.profiles[0].sources.enabled["hh"] is False


# 8. Новые зарубежные EN-источники (Arbeitnow, Jobicy, WeWorkRemotely) на моках
def test_new_en_sources_mocked_and_default_disabled() -> None:
    ensure_builtin_sources_loaded()
    registered = set(list_registered_sources())
    assert {"arbeitnow", "jobicy", "weworkremotely"}.issubset(registered)
    assert get_source("arbeitnow") is not None
    assert get_source("jobicy") is not None
    assert get_source("weworkremotely") is not None

    default_sources = SourcesConfig()
    assert default_sources.enabled["arbeitnow"] is False
    assert default_sources.enabled["jobicy"] is False
    assert default_sources.enabled["weworkremotely"] is False

    prof = ProfileConfig(id="en_dev", search=FilterConfig(queries=["Python"]))
    rates = {"RUB": 1.0, "USD": 95.0, "EUR": 103.0}

    # Arbeitnow
    arb_payload = {
        "data": [
            {
                "slug": "python-backend-berlin-1",
                "company_name": "EuroTech GmbH",
                "title": "Senior Python Engineer",
                "description": "<p>Build FastAPI microservices. Salary 5000 - 6500 EUR.</p>",
                "remote": True,
                "location": "Berlin",
                "tags": ["Python", "Remote"],
                "created_at": 1760000000,
                "url": "https://www.arbeitnow.com/view/python-backend-berlin-1",
            },
            {
                "slug": "german-tax-clerk-2",
                "company_name": "Steuer AG",
                "title": "Steuerfachangestellter",
                "description": "<p>Buchhaltung in Muenchen.</p>",
                "remote": False,
                "location": "Munich",
                "tags": ["Finance"],
            },
        ]
    }
    ctx_arb = SourceContext(
        profile=prof,
        client=_StubHttpClient(json_fn=lambda _u, _p: arb_payload),  # type: ignore[arg-type]
        currency_rates=rates,
    )
    arb_res = ArbeitnowSource().fetch(ctx_arb)
    assert arb_res.errors == []
    assert len(arb_res.items) == 1
    assert arb_res.items[0].title == "Senior Python Engineer"
    assert "Remote" in arb_res.items[0].location

    # Jobicy (с конвертацией годовой вилки annualSalaryMin/Max в месячную)
    jobicy_payload = {
        "jobs": [
            {
                "id": 901,
                "jobTitle": "Python Automation Specialist",
                "companyName": "CloudFlow Inc",
                "jobGeo": "USA, Europe",
                "jobIndustry": ["Software Engineering"],
                "jobDescription": "<p>Async Python workflows and API integrations.</p>",
                "annualSalaryMin": "72000",
                "annualSalaryMax": "96000",
                "salaryCurrency": "USD",
                "pubDate": "2026-04-01 12:00:00",
                "url": "https://jobicy.com/jobs/901-python",
            }
        ]
    }
    ctx_jbc = SourceContext(
        profile=prof,
        client=_StubHttpClient(json_fn=lambda _u, _p: jobicy_payload),  # type: ignore[arg-type]
        currency_rates=rates,
    )
    jbc_res = JobicySource().fetch(ctx_jbc)
    assert jbc_res.errors == []
    assert len(jbc_res.items) == 1
    assert jbc_res.items[0].company == "CloudFlow Inc"
    assert jbc_res.items[0].salary_min_norm == 6000 * 95

    # WeWorkRemotely RSS + проверка мягкого RU->EN fallback для кириллических запросов
    wwr_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <item>
          <title>GlobalTrade Co: International Procurement &amp; Supply Chain Manager</title>
          <region>Anywhere in the World</region>
          <category>Business &amp; Operations</category>
          <pubDate>Mon, 10 Apr 2026 10:00:00 +0000</pubDate>
          <guid>https://weworkremotely.com/remote-jobs/globaltrade-procurement</guid>
          <link>https://weworkremotely.com/remote-jobs/globaltrade-procurement</link>
          <description><![CDATA[<p>Manage suppliers, import logistics, and contracts. Salary $4,000 - $5,500 USD.</p>]]></description>
        </item>
      </channel>
    </rss>"""
    prof_ru_kw = ProfileConfig(id="ved_ru_kw", search=FilterConfig(queries=["Менеджер ВЭД"]))
    ctx_wwr = SourceContext(
        profile=prof_ru_kw,
        client=_StubHttpClient(get_fn=lambda _u, _p: _StubHttpResp(text=wwr_xml)),  # type: ignore[arg-type]
        currency_rates=rates,
    )
    wwr_res = WeWorkRemotelySource().fetch(ctx_wwr)
    assert wwr_res.errors == []
    assert len(wwr_res.items) == 1
    assert wwr_res.items[0].company == "GlobalTrade Co"
    assert "Procurement" in wwr_res.items[0].title

    # Проверка устойчивости к сетевому сбою без исключений
    ctx_err = SourceContext(
        profile=prof,
        client=_StubHttpClient(),  # type: ignore[arg-type]
        currency_rates=rates,
    )
    err_res = WeWorkRemotelySource().fetch(ctx_err)
    assert err_res.items == []
    assert len(err_res.errors) == 1


# 9. Ручной импорт вакансии с LinkedIn -> попадание во Входящие + проверка HTTP-диспетчеров
def test_manual_import_linkedin_vacancy_and_http_dispatchers(tmp_path: Path) -> None:
    db = VacancyDB(tmp_path / "manual.db")
    prof = ProfileConfig(
        id="ved_track",
        name="Менеджер ВЭД",
        facts=CandidateFactSheet(confirmed_skills=["Incoterms", "Импорт", "Китай", "Таможня"]),
        search=FilterConfig(queries=["Менеджер ВЭД", "Procurement"]),
        scoring=ScoringConfig(min_score=65),
    )
    db.sync_profiles([prof])

    linkedin_paste = """Skip to main content
International Procurement Manager at SilkRoad Logistics
SilkRoad Logistics · Remote · Full-time
Over 100 applicants

We are looking for an International Procurement Manager (Импорт / Китай / Incoterms) to coordinate overseas suppliers.
Compensation: $3,500 - $4,500 per month.
Contact HR: talent@silkroad-logistics.io
"""
    imported = manual_import_vacancy(
        db,
        prof,
        {
            "url": "https://www.linkedin.com/jobs/view/99887766",
            "raw_text": linkedin_paste,
            "profile_id": "ved_track",
        },
    )
    assert imported["ok"] is True
    assert imported["vacancy_id"] > 0
    assert imported["score"] >= 65
    assert "—" not in imported["summary"]

    inbox = db.list_vacancies(
        profile_id="ved_track",
        user_status="new",
        min_score=65,
        audit_verdict="passed",
        strict_precheck=True,
    )
    assert len(inbox["items"]) == 1
    card = inbox["items"][0]
    assert card["id"] == imported["vacancy_id"]
    assert card["source"] == "linkedin"
    assert "International Procurement Manager" in card["title"]
    assert card["company"] == "SilkRoad Logistics"
    assert "talent@silkroad-logistics.io" in card["contacts"]

    # Быстрая проверка готовых HTTP-диспетчеров для v4_api.py
    resolve_db = lambda _b: (db, tmp_path / "output")  # noqa: E731
    get_res = handle_v42_filters_get(
        "/api/v4/sources/rejections?profile_id=ved_track",
        base_dir=tmp_path,
        resolve_db_fn=resolve_db,
    )
    assert get_res is not None and get_res[1] == 200 and get_res[0]["ok"] is True

    post_preset = handle_v42_filters_post(
        "/api/v4/market-preset",
        {"target_market": "ru", "target_language": "ru", "profession_domain": "business_ved"},
        base_dir=tmp_path,
        resolve_db_fn=resolve_db,
    )
    assert post_preset is not None and post_preset[1] == 200
    assert post_preset[0]["enabled_sources"]["habr"] is False
