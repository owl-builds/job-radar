"""Тесты мульти-LLM роутера (fallback) и 2-фазного батч-скорера."""

from __future__ import annotations

import json

from job_radar.config_schema import LLMProviderConfig, ProfileConfig, ScoringConfig
from job_radar.llm.prompts import PromptBuilder
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult, extract_json_text
from job_radar.llm.router import LLMRouter
from job_radar.llm.scorer import TwoPhaseScorer
from job_radar.sources.base import Vacancy


class _FakeProvider(BaseLLMProvider):
    def __init__(self, responses: list[str | Exception], name: str = "fake") -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model=name, rpm_limit=0, max_retries=2)
        super().__init__(cfg, api_key="test")
        self._responses = list(responses)
        self.calls = 0

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls += 1
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return LLMCallResult(raw_text=item, model=self.config.model, provider="openai_compatible", input_tokens=100, output_tokens=50)


def _sample_vacancies() -> list[Vacancy]:
    return [
        Vacancy(source="hh", external_id="1", title="Python AI Dev", company="A", url="https://hh.ru/1", description="Python LLM"),
        Vacancy(source="hh", external_id="2", title="Java Enterprise", company="B", url="https://hh.ru/2", description="Java Spring"),
        Vacancy(source="hh", external_id="3", title="n8n Automation", company="C", url="https://hh.ru/3", description="n8n + bots"),
    ]


def test_extract_json_text_strips_markdown_fences() -> None:
    raw = 'Вот ваш JSON:\n```json\n{"items": [{"item_id": "0", "score": 80}]}\n```\nГотово.'
    cleaned = extract_json_text(raw)
    assert json.loads(cleaned)["items"][0]["score"] == 80


def test_router_fallback_on_auth_or_rate_limit() -> None:
    failing = _FakeProvider([RuntimeError("401 Unauthorized")], name="primary")
    backup = _FakeProvider(
        [
            json.dumps(
                {
                    "items": [
                        {"item_id": "0", "score": 88, "summary": "Отлично", "pros": "Python", "cons": "—", "red_flags": ""}
                    ]
                }
            ),
            json.dumps(
                {
                    "verdict": "clean",
                    "verdict_label": "Надёжная",
                    "reality_check": "Понятная продуктовая роль.",
                    "red_flags": [],
                    "honest_fit": ["Python подтверждён"],
                    "questions_for_hr": ["Какой стек задач?"],
                    "grounded_facts_used": ["Python"],
                    "cover_letter": "Привет! Интересна роль.",
                    "ats_gaps": "Добавить Docker",
                },
                ensure_ascii=False,
            ),
        ],
        name="backup",
    )
    router = LLMRouter(providers=[failing, backup], retry_sleep_scale=0.0)
    profile = ProfileConfig(id="p1", name="Test", bio="Python dev", scoring=ScoringConfig(min_score=70, batch_size=5))
    scorer = TwoPhaseScorer(router=router, profile=profile)

    outcomes = scorer.score_vacancies([_sample_vacancies()[0]])
    assert len(outcomes) == 1
    assert outcomes[0].status == "scored"
    assert outcomes[0].score == 88
    assert outcomes[0].cover_letter == "Привет! Интересна роль."
    assert outcomes[0].ats_gaps == "Добавить Docker"
    assert outcomes[0].llm_model == "openai_compatible:backup"


def test_two_phase_batch_scoring_enriches_only_matches() -> None:
    batch_json = json.dumps(
        {
            "items": [
                {"item_id": "0", "score": 85, "summary": "AI + Python", "pros": "Стек", "cons": "—", "red_flags": ""},
                {"item_id": "1", "score": 15, "summary": "Java", "pros": "—", "cons": "Другой стек", "red_flags": ""},
                {"item_id": "2", "score": 72, "summary": "n8n боты", "pros": "Автоматизация", "cons": "—", "red_flags": "Нет вилки"},
            ]
        }
    )
    enrich_1 = json.dumps(
        {
            "verdict": "clean",
            "verdict_label": "Надёжная",
            "reality_check": "Чистая роль Python/AI.",
            "red_flags": [],
            "honest_fit": ["Python"],
            "questions_for_hr": ["Какой процесс?"],
            "grounded_facts_used": ["Python"],
            "cover_letter": "Письмо #1",
            "ats_gaps": "Подсветить LLM",
        },
        ensure_ascii=False,
    )
    enrich_2 = json.dumps(
        {
            "verdict": "clean",
            "verdict_label": "Надёжная",
            "reality_check": "Автоматизация без рисков.",
            "red_flags": [],
            "honest_fit": ["Автоматизация"],
            "questions_for_hr": ["Какая вилка?"],
            "grounded_facts_used": ["Автоматизация"],
            "cover_letter": "Письмо #2",
            "ats_gaps": "Подсветить n8n",
        },
        ensure_ascii=False,
    )

    prov = _FakeProvider([batch_json, enrich_1, enrich_2], name="batch-model")
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    profile = ProfileConfig(id="p1", name="Test", bio="Python/AI", scoring=ScoringConfig(min_score=65, batch_size=6))
    scorer = TwoPhaseScorer(router=router, profile=profile)

    outcomes = scorer.score_vacancies(_sample_vacancies())
    # 1 вызов Фазы 1 на все 3 вакансии + 2 вызова Фазы 2 (только для score >= 65) = 3 вызова всего
    assert prov.calls == 3
    assert outcomes[0].score == 85 and outcomes[0].cover_letter == "Письмо #1" and outcomes[0].audit_verdict == "clean"
    assert outcomes[1].score == 15 and outcomes[1].cover_letter == "" and outcomes[1].audit_verdict == ""
    assert outcomes[2].score == 72 and outcomes[2].cover_letter == "Письмо #2" and outcomes[2].audit_verdict == "clean"
    assert outcomes[2].red_flags == "Нет вилки"


def test_scorer_marks_ai_error_when_all_providers_fail() -> None:
    prov = _FakeProvider([RuntimeError("500 Internal"), RuntimeError("500 Internal")], name="broken")
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    profile = ProfileConfig(id="p1", name="Test", bio="Python", scoring=ScoringConfig(batch_size=1))
    scorer = TwoPhaseScorer(router=router, profile=profile)

    outcomes = scorer.score_vacancies([_sample_vacancies()[0]])
    assert outcomes[0].status == "ai_error"
    assert outcomes[0].score == 0
    assert "500" in outcomes[0].error_msg


def test_router_switches_immediately_on_404_not_found() -> None:
    dead = _FakeProvider([RuntimeError("404 NOT_FOUND: model no longer available")], name="old-model")
    alive = _FakeProvider(
        [
            json.dumps(
                {
                    "items": [
                        {"item_id": "0", "score": 80, "summary": "OK", "pros": "Python", "cons": "—", "red_flags": ""}
                    ]
                }
            )
        ],
        name="gemini-3.5-flash-lite",
    )
    router = LLMRouter(providers=[dead, alive], retry_sleep_scale=0.0)
    profile = ProfileConfig(
        id="p1",
        name="Test",
        bio="Python",
        scoring=ScoringConfig(min_score=90, batch_size=5, generate_cover_letter=False),
    )
    scorer = TwoPhaseScorer(router=router, profile=profile)

    outcomes = scorer.score_vacancies([_sample_vacancies()[0]])
    assert dead.calls == 1  # Мгновенный переход без повторных попыток на 404
    assert outcomes[0].status == "scored"
    assert outcomes[0].llm_model == "openai_compatible:gemini-3.5-flash-lite"


def test_prompt_builder_includes_custom_instructions() -> None:
    vac = _sample_vacancies()[0]

    # Без custom_instructions блок не добавляется
    prof_empty = ProfileConfig(id="p0", name="Plain", bio="Python dev")
    pb_empty = PromptBuilder(prof_empty)
    assert "Жёсткие личные ограничения и пожелания кандидата" not in pb_empty.build_batch_scoring_system_prompt()
    assert "Жёсткие личные ограничения и пожелания кандидата" not in pb_empty.build_batch_scoring_user_prompt([("0", vac)])

    # С custom_instructions блок попадает и в системный, и в пользовательский промпты
    instr = "Никаких звонков, холодных продаж и обзвона клиентов"
    prof_strict = ProfileConfig(id="p1", name="Strict", bio="Python dev", custom_instructions=instr)
    pb_strict = PromptBuilder(prof_strict)
    sys_p = pb_strict.build_batch_scoring_system_prompt()
    usr_p = pb_strict.build_batch_scoring_user_prompt([("0", vac)])

    assert "Жёсткие личные ограничения и пожелания кандидата" in sys_p
    assert instr in sys_p
    assert "red_flags" in sys_p and "cons" in sys_p

    assert "Жёсткие личные ограничения и пожелания кандидата" in usr_p
    assert instr in usr_p
    assert "red_flags" in usr_p and "cons" in usr_p


def test_prompt_builder_includes_feedback_calibration_examples() -> None:
    vac = _sample_vacancies()[0]
    prof = ProfileConfig(id="p1", name="Python AI", bio="Python + LLM")

    # Без feedback_examples блок калибровки не добавляется
    pb_none = PromptBuilder(prof)
    usr_none = pb_none.build_batch_scoring_user_prompt([("0", vac)])
    assert "Калибровка по прошлым решениям кандидата" not in usr_none

    # С позитивными и негативными примерами блок попадает в user_prompt
    fb = {
        "positive": [
            {"title": "Python AI Automation", "company": "Acme AI"},
        ],
        "negative": [
            {"title": "Оператор колл-центра", "company": "SalesTelecom", "feedback_reason": "Звонки / продажи"},
        ],
    }
    pb_fb = PromptBuilder(prof, feedback_examples=fb)
    usr_fb = pb_fb.build_batch_scoring_user_prompt([("0", vac)])
    assert "Калибровка по прошлым решениям кандидата" in usr_fb
    assert "Понравились / кандидат откликнулся" in usr_fb
    assert "Python AI Automation | Acme AI" in usr_fb
    assert "Помечены кандидатом как МИМО" in usr_fb
    assert "Оператор колл-центра | SalesTelecom | Звонки / продажи" in usr_fb
    assert "<= 30" in usr_fb and "red_flags" in usr_fb


def test_prompt_builder_cover_letter_anti_hallucination_rules() -> None:
    prof = ProfileConfig(
        id="p1",
        name="IT / Automation",
        bio="~3 года в ИТ-инфраструктуре, базовый Python для скриптов автоматизации.",
    )
    pb = PromptBuilder(prof)
    sys_p = pb.build_enrich_system_prompt()
    assert "Строгая фактическая точность (анти-галлюцинации)" in sys_p
    assert "ЗАПРЕЩЕНО придумывать" in sys_p
    assert "ЗАПРЕЩЕНО приписывать кандидату опыт" in sys_p
    assert "Готов взять на себя" in sys_p
    assert "накопил сильный опыт" in sys_p


def test_pipeline_target_matches_collects_exact_matches_and_respects_cap(tmp_path: object, monkeypatch: object) -> None:
    from pathlib import Path

    from job_radar.config_schema import AppConfig, FilterConfig, RuntimeSettings, SourcesConfig
    from job_radar.pipeline import run_pipeline
    from job_radar.sources.base import SourceFetchResult

    root = Path(str(tmp_path))
    output_dir = root / "output"
    logs_dir = root / "logs"
    output_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    # 12 смешанных вакансий: подходящие на позициях 1, 3, 4, 6, 8, 9, 11 (всего 7 >= 60)
    mixed_scores = [20, 82, 35, 74, 65, 15, 90, 40, 78, 88, 10, 95]
    raw_items = [
        Vacancy(
            source="hh",
            external_id=str(i),
            title=f"Vacancy #{i}",
            company=f"Comp{i}",
            url=f"https://hh.ru/vacancy/{i}",
            description=f"Описание вакансии #{i}",
            hydrated=True,
        )
        for i in range(len(mixed_scores))
    ]

    # Батч-размер = 4 (последовательно: батч Фазы 1 -> сразу авто-предпроверка Фазы 2 для прошедших порог):
    # Батч 1 (0..3): scores [20, 82, 35, 74] -> 2 совпадения + 2 предпроверки
    # Батч 2 (4..7): scores [65, 15, 90, 40] -> 2 совпадения + 2 предпроверки (итого 4)
    # Батч 3 (8..11): scores [78, 88, 10, 95] -> на индексе 8 набирается 5-е совпадение, стоп!
    def _clean_phase2(idx_num: int) -> str:
        return json.dumps(
            {
                "verdict": "clean",
                "verdict_label": "Надёжная",
                "reality_check": "Адекватная вакансия.",
                "red_flags": [],
                "honest_fit": ["Python"],
                "questions_for_hr": ["Какой формат работы?"],
                "grounded_facts_used": ["Python"],
                "cover_letter": f"Честное письмо #{idx_num}",
                "ats_gaps": "ATS",
            },
            ensure_ascii=False,
        )

    def _batch_resp(offset: int) -> str:
        return json.dumps(
            {
                "items": [
                    {"item_id": str(j), "score": mixed_scores[offset + j], "summary": "S", "pros": "P", "cons": "C", "red_flags": ""}
                    for j in range(4)
                ]
            }
        )

    responses = [
        _batch_resp(0),
        _clean_phase2(1),
        _clean_phase2(2),
        _batch_resp(4),
        _clean_phase2(3),
        _clean_phase2(4),
        _batch_resp(8),
        _clean_phase2(5),
    ]

    fake_prov = _FakeProvider(responses, name="target-model")
    fake_router = LLMRouter(providers=[fake_prov], retry_sleep_scale=0.0)

    profile = ProfileConfig(
        id="main",
        name="Test Target",
        bio="Python",
        search=FilterConfig(queries=["Python"]),
        scoring=ScoringConfig(min_score=60, max_ai_per_run=12, batch_size=4, generate_cover_letter=True),
        sources=SourcesConfig(enabled={"hh": True}),
    )
    settings = RuntimeSettings(
        config=AppConfig(profiles=[profile]),
        base_dir=root,
        config_path=root / "config.yaml",
        db_path=root / "vacancies.db",
        output_dir=output_dir,
        logs_dir=logs_dir,
    )

    monkeypatch.setattr("job_radar.pipeline.LLMRouter.from_config", lambda _cfg: fake_router)  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "job_radar.pipeline._collect_profile_sources",
        lambda _prof, _ctx, _w: [SourceFetchResult(source_name="hh", items=raw_items)],
    )  # type: ignore[attr-defined]

    report = run_pipeline(settings, dry_run=True, target_matches=5)
    prof_rep = report["profiles"]["main"]
    assert prof_rep["matched"] == 5
    # Остановился сразу на 9-й вакансии (индекс 8), не обрабатывая хвост батча
    assert prof_rep["checked"] == 9
    # 3 вызова Фазы 1 + 5 вызовов Фазы 2 = 8
    assert fake_prov.calls == 8

    dry_json = json.loads((output_dir / "dry_run_vacancies.json").read_text(encoding="utf-8"))
    assert len(dry_json) == 9
    matched_in_json = [x for x in dry_json if x.get("is_match") is True]
    assert len(matched_in_json) == 5
    assert all(x["score"] >= 60 and x["cover_letter"] for x in matched_in_json)

    # Проверка защитного потолка max_ai_per_run при пустом/неподходящем рынке
    cap_responses = [
        json.dumps(
            {
                "items": [
                    {"item_id": str(j), "score": 25, "summary": "Low", "pros": "—", "cons": "Мимо", "red_flags": ""}
                    for j in range(2)
                ]
            }
        )
        for _ in range(2)
    ]
    cap_prov = _FakeProvider(cap_responses, name="cap-model")
    cap_router = LLMRouter(providers=[cap_prov], retry_sleep_scale=0.0)
    profile.scoring.max_ai_per_run = 4
    profile.scoring.batch_size = 2
    monkeypatch.setattr("job_radar.pipeline.LLMRouter.from_config", lambda _cfg: cap_router)  # type: ignore[attr-defined]

    cap_report = run_pipeline(settings, dry_run=True, target_matches=5)
    assert cap_report["profiles"]["main"]["matched"] == 0
    assert cap_report["profiles"]["main"]["checked"] == 4
    assert cap_prov.calls == 2


def test_auto_precheck_strict_penalizes_suspicious_blocks_telegram_and_saves_audit(
    tmp_path: object, monkeypatch: object
) -> None:
    from pathlib import Path

    from job_radar.config_schema import AppConfig, FilterConfig, RuntimeSettings, SourcesConfig
    from job_radar.db import VacancyDB
    from job_radar.pipeline import run_pipeline
    from job_radar.sources.base import SourceFetchResult

    root = Path(str(tmp_path))
    output_dir = root / "output"
    logs_dir = root / "logs"
    output_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    vac = Vacancy(
        source="hh",
        external_id="sus95",
        title="AI Автоматизатор в веб-студию",
        company="Digital Marketing Agency",
        url="https://hh.ru/vacancy/sus95",
        description="Нужен специалист по автоматизации и общению с клиентами веб-студии.",
        hydrated=True,
    )
    phase1 = json.dumps(
        {
            "items": [
                {
                    "item_id": "0",
                    "score": 95,
                    "summary": "Автоматизация для клиентов агентства",
                    "pros": "Python",
                    "cons": "Агентство",
                    "red_flags": "",
                }
            ]
        },
        ensure_ascii=False,
    )
    phase2_suspicious = json.dumps(
        {
            "verdict": "suspicious",
            "verdict_label": "Есть сомнения",
            "reality_check": "Веб-студия с клиентскими проектами — высокий риск частых созвонов и правок.",
            "red_flags": ["Веб-студия / клиентский аутсорс с созвонами"],
            "honest_fit": ["Python есть", "Конфликт с запретом клиентских звонков"],
            "questions_for_hr": ["Есть ли регулярные созвоны с внешними заказчиками?"],
            "ats_gaps": "",
            "grounded_facts_used": ["Python"],
            "cover_letter": "Уточню формат взаимодействия без клиентских звонков.",
        },
        ensure_ascii=False,
    )

    fake_prov = _FakeProvider([phase1, phase2_suspicious], name="strict-model")
    fake_router = LLMRouter(providers=[fake_prov], retry_sleep_scale=0.0)
    profile = ProfileConfig(
        id="main",
        name="Strict Precheck",
        bio="Python automation",
        custom_instructions="Без звонков, клиентской поддержки и продаж",
        search=FilterConfig(queries=["Python"]),
        scoring=ScoringConfig(min_score=65, max_ai_per_run=10, batch_size=4, strict_precheck=True),
        sources=SourcesConfig(enabled={"hh": True}),
    )
    settings = RuntimeSettings(
        config=AppConfig(profiles=[profile]),
        base_dir=root,
        config_path=root / "config.yaml",
        db_path=root / "vacancies.db",
        output_dir=output_dir,
        logs_dir=logs_dir,
        telegram_bot_token="fake-token",
        telegram_chat_id="12345",
    )

    sent_tg_messages: list[str] = []
    monkeypatch.setattr("job_radar.pipeline.LLMRouter.from_config", lambda _cfg: fake_router)  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "job_radar.pipeline._collect_profile_sources",
        lambda _prof, _ctx, _w: [SourceFetchResult(source_name="hh", items=[vac])],
    )  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "job_radar.exporters.telegram_notifier.TelegramNotifier._send_message",
        lambda _self, text: sent_tg_messages.append(text) or True,
    )  # type: ignore[attr-defined]

    report = run_pipeline(settings, dry_run=False, target_matches=1)
    prof_rep = report["profiles"]["main"]
    assert prof_rep["matched"] == 0
    assert prof_rep["rejected_suspicious"] == 1
    assert prof_rep["sent_tg"] == 0
    assert sent_tg_messages == []

    db = VacancyDB(settings.db_path)
    saved = db.get_vacancy_by_url("https://hh.ru/vacancy/sus95")
    assert saved is not None
    # Искусственный штраф -20 за suspicious убран, но strict_precheck блокирует отправку в Telegram
    assert saved["score"] == 95
    assert saved["audit_verdict"] == "suspicious"
    assert "Есть сомнения" in saved["deep_audit_json"]
    assert "Веб-студия" in saved["red_flags"]
    assert db.get_pending_telegram("main", min_score=65, strict_precheck=True) == []
    assert db.count_pending_telegram("main", min_score=65, strict_precheck=True) == 0


def test_target_matches_refills_next_batch_after_suspicious_rejection(
    tmp_path: object, monkeypatch: object
) -> None:
    from pathlib import Path

    from job_radar.config_schema import AppConfig, FilterConfig, RuntimeSettings, SourcesConfig
    from job_radar.pipeline import run_pipeline
    from job_radar.sources.base import SourceFetchResult

    root = Path(str(tmp_path))
    output_dir = root / "output"
    logs_dir = root / "logs"
    output_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    sample_meta = [
        ("AI Автоматизатор (агентство)", "WebStudio Alpha"),
        ("Инженер автоматизации Python", "ProductLabs Beta"),
        ("Разработчик внутренних утилит", "InfraCore Gamma"),
        ("Специалист по парсингу данных", "DataTools Delta"),
    ]
    raw_items = [
        Vacancy(
            source="hh",
            external_id=f"v{i}",
            title=title,
            company=company,
            url=f"https://hh.ru/vacancy/v{i}",
            description=f"Описание вакансии {title} в компании {company}",
            hydrated=True,
        )
        for i, (title, company) in enumerate(sample_meta)
    ]

    # Батч 1 (0, 1): обе получили 90 на Фазе 1, но 0 -> suspicious (отсев), 1 -> clean (1/2)
    # Батч 2 (2, 3): 2 -> clean (2/2, СТОП — 3 даже не идёт в Фазу 2!)
    batch1 = json.dumps(
        {
            "items": [
                {"item_id": "0", "score": 92, "summary": "Агентство", "pros": "Python", "cons": "—", "red_flags": ""},
                {"item_id": "1", "score": 88, "summary": "Продукт 1", "pros": "Python", "cons": "—", "red_flags": ""},
            ]
        },
        ensure_ascii=False,
    )
    p2_sus = json.dumps(
        {
            "verdict": "suspicious",
            "verdict_label": "Есть сомнения",
            "reality_check": "Маркетинговое агентство с клиентскими правками.",
            "red_flags": ["Риск созвонов с клиентами"],
            "honest_fit": ["Python есть"],
            "questions_for_hr": ["Есть ли созвоны с клиентами?"],
            "ats_gaps": "",
            "grounded_facts_used": ["Python"],
            "cover_letter": "Письмо 0",
        },
        ensure_ascii=False,
    )
    p2_clean_1 = json.dumps(
        {
            "verdict": "clean",
            "verdict_label": "Надёжная",
            "reality_check": "Продуктовая команда, понятные задачи.",
            "red_flags": [],
            "honest_fit": ["Python есть"],
            "questions_for_hr": ["Какой трекер задач?"],
            "ats_gaps": "",
            "grounded_facts_used": ["Python"],
            "cover_letter": "Письмо 1",
        },
        ensure_ascii=False,
    )
    batch2 = json.dumps(
        {
            "items": [
                {"item_id": "0", "score": 86, "summary": "Продукт 2", "pros": "Python", "cons": "—", "red_flags": ""},
                {"item_id": "1", "score": 90, "summary": "Продукт 3", "pros": "Python", "cons": "—", "red_flags": ""},
            ]
        },
        ensure_ascii=False,
    )
    p2_clean_2 = json.dumps(
        {
            "verdict": "clean",
            "verdict_label": "Надёжная",
            "reality_check": "Внутренняя автоматизация, асинхронно.",
            "red_flags": [],
            "honest_fit": ["Python есть"],
            "questions_for_hr": ["Как устроен код-ревью?"],
            "ats_gaps": "",
            "grounded_facts_used": ["Python"],
            "cover_letter": "Письмо 2",
        },
        ensure_ascii=False,
    )

    fake_prov = _FakeProvider([batch1, p2_sus, p2_clean_1, batch2, p2_clean_2], name="refill-model")
    fake_router = LLMRouter(providers=[fake_prov], retry_sleep_scale=0.0)
    profile = ProfileConfig(
        id="main",
        name="Refill Test",
        bio="Python",
        search=FilterConfig(queries=["Python"]),
        scoring=ScoringConfig(min_score=60, max_ai_per_run=10, batch_size=2, strict_precheck=True),
        sources=SourcesConfig(enabled={"hh": True}),
    )
    settings = RuntimeSettings(
        config=AppConfig(profiles=[profile]),
        base_dir=root,
        config_path=root / "config.yaml",
        db_path=root / "vacancies.db",
        output_dir=output_dir,
        logs_dir=logs_dir,
    )

    monkeypatch.setattr("job_radar.pipeline.LLMRouter.from_config", lambda _cfg: fake_router)  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "job_radar.pipeline._collect_profile_sources",
        lambda _prof, _ctx, _w: [SourceFetchResult(source_name="hh", items=raw_items)],
    )  # type: ignore[attr-defined]

    report = run_pipeline(settings, dry_run=True, target_matches=2)
    prof_rep = report["profiles"]["main"]
    assert prof_rep["matched"] == 2
    assert prof_rep["rejected_suspicious"] == 1
    assert prof_rep["checked"] == 3  # Остановился сразу после 2-й clean (индекс 2), не проверяя 4-ю в Фазе 2
    assert fake_prov.calls == 5

    dry_json = json.loads((output_dir / "dry_run_vacancies.json").read_text(encoding="utf-8"))
    clean_matches = [x for x in dry_json if x.get("is_match") is True]
    sus_items = [x for x in dry_json if x.get("audit_verdict") == "suspicious"]
    assert len(clean_matches) == 2
    assert all(x["audit_verdict"] == "clean" for x in clean_matches)
    assert len(sus_items) == 1
    assert sus_items[0]["score"] == 92
    assert sus_items[0]["is_match"] is False


def test_auto_precheck_non_strict_allows_suspicious_but_blocks_high_risk() -> None:
    from job_radar.exporters.telegram_notifier import TelegramNotifier, format_vacancy_card

    vacs = [
        Vacancy(source="hh", external_id="s1", title="Studio Dev", company="Studio", url="https://hh.ru/s1", description="Python"),
        Vacancy(source="hh", external_id="r1", title="Scam Arb", company="Shadow", url="https://hh.ru/r1", description="До 300к без опыта"),
    ]
    batch = json.dumps(
        {
            "items": [
                {"item_id": "0", "score": 90, "summary": "Студия", "pros": "Python", "cons": "—", "red_flags": ""},
                {"item_id": "1", "score": 88, "summary": "Сомнительно", "pros": "—", "cons": "—", "red_flags": ""},
            ]
        },
        ensure_ascii=False,
    )
    p2_sus = json.dumps(
        {
            "verdict": "suspicious",
            "verdict_label": "Есть сомнения",
            "reality_check": "Есть риск созвонов с клиентами.",
            "red_flags": ["Возможны созвоны"],
            "honest_fit": ["Python есть"],
            "questions_for_hr": ["Нужны ли звонки?"],
            "ats_gaps": "",
            "grounded_facts_used": ["Python"],
            "cover_letter": "Письмо для студии",
        },
        ensure_ascii=False,
    )
    p2_risk = json.dumps(
        {
            "verdict": "high_risk",
            "verdict_label": "Высокий риск",
            "reality_check": "Серый арбитраж и фиктивная вилка.",
            "red_flags": ["Серый бизнес / нет фикса"],
            "honest_fit": ["Не подходит"],
            "questions_for_hr": ["Какой фикс?"],
            "ats_gaps": "",
            "grounded_facts_used": ["Python"],
            "cover_letter": "Письмо",
        },
        ensure_ascii=False,
    )

    prov = _FakeProvider([batch, p2_sus, p2_risk], name="nonstrict-model")
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    profile = ProfileConfig(
        id="p1",
        name="NonStrict",
        bio="Python",
        scoring=ScoringConfig(min_score=60, batch_size=5, strict_precheck=False),
    )
    scorer = TwoPhaseScorer(router=router, profile=profile)
    outcomes = scorer.score_vacancies(vacs)

    # suspicious: без параноидального штрафа -20 сохраняет свой балл 90 >= 60 и проходит при strict_precheck=False
    assert outcomes[0].audit_verdict == "suspicious"
    assert outcomes[0].score == 90
    assert scorer.last_stats["matched"] == 1
    assert scorer.last_stats["rejected_suspicious"] == 0

    # high_risk: жёстко снижен до <= 35 и заблокирован даже при strict_precheck=False
    assert outcomes[1].audit_verdict == "high_risk"
    assert outcomes[1].score <= 35
    assert scorer.last_stats["rejected_high_risk"] == 1

    # Проверяем пометку в карточке Telegram для suspicious и блокировку high_risk на уровне TelegramNotifier
    card_sus = format_vacancy_card(
        1,
        {
            "title": outcomes[0].vacancy.title,
            "company": outcomes[0].vacancy.company,
            "score": outcomes[0].score,
            "deep_audit_json": outcomes[0].deep_audit_json,
            "url": outcomes[0].vacancy.url,
        },
    )
    assert "Есть сомнения" in card_sus

    sent_payloads: list[str] = []
    notifier = TelegramNotifier("tok", "chat", retry_sleep_scale=0.0)
    notifier._send_message = lambda text: sent_payloads.append(text) or True  # type: ignore[method-assign]
    delivered = notifier.send_digest(
        profile_name="NonStrict",
        total_collected=2,
        new_analyzed=2,
        queue_total=2,
        cards_to_send=[
            {"title": "Studio Dev", "score": 70, "deep_audit_json": outcomes[0].deep_audit_json, "url": "https://hh.ru/s1"},
            {"title": "Scam Arb", "score": 85, "deep_audit_json": outcomes[1].deep_audit_json, "url": "https://hh.ru/r1"},
        ],
        min_score=60,
        strict_precheck=False,
    )
    assert len(delivered) == 1
    assert delivered[0]["title"] == "Studio Dev"
