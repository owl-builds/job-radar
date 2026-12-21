"""Автотесты продуктового релиза v12: Universal Core Rules, Anti-AI-Marker, детекторы, ремонт TG и Follow-up HR."""

from __future__ import annotations

import io
import json
import threading
import zipfile
from pathlib import Path
from typing import Any

import requests

from job_radar.config_schema import (
    FilterConfig,
    LLMProviderConfig,
    ProfileConfig,
    ScoringConfig,
)
from job_radar.db import VacancyDB
from job_radar.gui_setup import create_setup_server
from job_radar.llm.auditor import PrecheckEnrichResponse, build_deep_audit_dict
from job_radar.llm.copilot import extract_resume_bytes
from job_radar.llm.letter_guard import (
    detect_cover_letter_violations,
    detect_unauthorized_urls,
    sanitize_ai_style_markers,
    validate_and_fix_cover_letter,
)
from job_radar.llm.prompts import PromptBuilder
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.llm.scorer import TwoPhaseScorer, detect_language_gap_penalty
from job_radar.normalization import (
    detect_empty_or_spam_vacancy,
    detect_fake_remote,
    detect_freelance_and_salary_clickbait,
)
from job_radar.sources.base import Vacancy


class _SeqMockLLM(BaseLLMProvider):
    def __init__(self, responses: list[str], model: str = "mock-v12") -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model=model, rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test-key")
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls.append((system_prompt, user_prompt))
        return LLMCallResult(
            raw_text=self._responses.pop(0),
            model=self.config.model,
            provider="mock",
            input_tokens=100,
            output_tokens=80,
        )


def test_letter_guard_anti_ai_markers_typos_urls_phone_and_unsolicited_salary() -> None:
    prof = ProfileConfig(
        id="p_v12",
        name="Automation Builder",
        email="builder@example.org",
        portfolio_url="https://demo-user.github.io/",
        telegram_contact="@demo_builder",
        whatsapp_contact="+79991112233",
        salary_expectation="100 000–130 000 ₽ на руки",
        projects_bank=(
            "1. PriceCleaner (GitHub: https://github.com/demo-user/price-cleaner): "
            "веб-утилита очистки прайсов."
        ),
    )

    # 1. Длинные и средние тире (— / –) и опечатка «доводжу -> довожу» вычищаются детерминированно
    raw_ai_style = (
        "Здравствуйте!\n\n"
        "Я регулярно доводжу проекты до запуска — за 2–3 недели.\n"
        "— PriceCleaner — сервис очистки таблиц (2024—2026).\n"
        "Доводжу задачи до результата."
    )
    sanitized = sanitize_ai_style_markers(raw_ai_style)
    assert "—" not in sanitized
    assert "–" not in sanitized
    assert "доводжу" not in sanitized.lower()
    assert "довожу проекты до запуска - за 2-3 недели" in sanitized
    assert "- PriceCleaner - сервис очистки таблиц (2024-2026)." in sanitized
    assert "Довожу задачи до результата." in sanitized

    # 2. Запрет выдуманных URL репозиториев (белый список только из профиля и портфолио)
    draft_with_bad_links = (
        "Здравствуйте!\n\n"
        "Собрал PriceCleaner (https://github.com/demo-user/price-cleaner) и "
        "ещё один проект (https://github.com/demo-user/invented-super-bot).\n\n"
        "Ориентир по ЗП: 100 000–130 000 ₽ на руки\n"
        "WhatsApp: +79991112233\n"
        "Email: builder@example.org\n"
        "Telegram: @demo_builder\n"
        "Портфолио: https://demo-user.github.io/"
    )
    bad_urls = detect_unauthorized_urls(draft_with_bad_links, profile=prof)
    assert bad_urls == ["https://github.com/demo-user/invented-super-bot"]

    viols = detect_cover_letter_violations(
        draft_with_bad_links,
        vacancy_description="Ищем разработчика автоматизации. Укажите почту и портфолио.",
        profile=prof,
    )
    assert any("invented-super-bot" in v for v in viols)
    assert any("телефон" in v.lower() or "whatsapp" in v.lower() for v in viols)
    assert any("зарплат" in v.lower() or "зп" in v.lower() for v in viols)

    fixed, warnings = validate_and_fix_cover_letter(
        draft_with_bad_links,
        profile=prof,
        vacancy_description="Ищем разработчика автоматизации. Укажите почту и портфолио.",
    )
    assert "—" not in fixed and "–" not in fixed
    assert "invented-super-bot" not in fixed
    assert "https://github.com/demo-user/price-cleaner" in fixed
    assert "+79991112233" not in fixed
    assert "WhatsApp" not in fixed
    assert "Ориентир по ЗП" not in fixed
    assert "builder@example.org" in fixed
    assert "@demo_builder" in fixed
    assert "https://demo-user.github.io/" in fixed
    assert len(warnings) >= 3

    # 3. Если работодатель прямо просил телефон и ЗП -> они НЕ удаляются
    explicit_req_desc = (
        "В отклике обязательно укажите желаемую зарплату и номер телефона (WhatsApp) для быстрой связи."
    )
    fixed_allowed, _ = validate_and_fix_cover_letter(
        "Здравствуйте!\n\nОжидания по ЗП: 110 000 ₽ на руки.\nWhatsApp: +79991112233\nTelegram: @demo_builder",
        profile=prof,
        vacancy_description=explicit_req_desc,
    )
    assert "110 000" in fixed_allowed
    assert "+79991112233" in fixed_allowed


def test_fake_remote_empty_spam_freelance_and_smart_language_detectors() -> None:
    # 1. Детектор фейковой удалёнки (Anti-Bait-and-Switch)
    fake_office = detect_fake_remote(
        location="Удалённо / Москва",
        title="Python разработчик (Удалённо)",
        description="Отличная команда. Формат работы: офис 5/2 в центре Москвы рядом с метро.",
        remote_only=True,
    )
    assert fake_office is not None
    assert "Фейковая удалёнка" in fake_office

    fake_hybrid = detect_fake_remote(
        location="Удалённо",
        title="AI Automation Engineer",
        description="Требуется гибрид 3 дня в неделю в офисе компании, 2 дня из дома.",
        remote_only=True,
    )
    assert fake_hybrid is not None
    assert "Фейковая удалёнка" in fake_hybrid

    # Выбор формата с 100% удалёнкой НЕ должен давать ложного срабатывания
    legit_choice = detect_fake_remote(
        location="Москва",
        title="Python Developer",
        description="Москва. Офис, гибрид или удалённо — выбираете сами.",
        remote_only=True,
    )
    assert legit_choice is None

    # 2. Детектор пустышек, архивов и спам-воронок
    assert detect_empty_or_spam_vacancy("Python Dev", "") is not None
    assert detect_empty_or_spam_vacancy("Python Dev", "Python Dev") is not None
    assert detect_empty_or_spam_vacancy("Python Dev", "Вакансия в архиве. Приём откликов закрыт.") is not None
    assert (
        detect_empty_or_spam_vacancy(
            "Без опыта, начальный или продвинутый уровень",
            "Откликайтесь прямо сейчас, всё расскажем на созвоне!",
            salary="50 000–450 000 RUB",
            salary_min_norm=50000,
            salary_max_norm=450000,
        )
        is not None
    )

    # 3. Детектор фриланса без оклада и зарплатного кликбейта
    fl_flags = detect_freelance_and_salary_clickbait(
        title="Разработка Telegram-бота",
        company="ИП Иванов И.И.",
        salary="60 000–150 000 RUB",
        description="Разовая услуга, постоплата после демонстрации результата. 0 отзывов. На стажировке стипендия 30 000 руб до вычета.",
        salary_min_norm=60000,
        salary_max_norm=150000,
        seeks_permanent=True,
    )
    assert any("фриланс" in f.lower() or "услуга" in f.lower() for f in fl_flags)
    assert any("кликбейт" in f.lower() for f in fl_flags)

    # 4. Умный языковой фильтр без ложных срабатываний на голый тег «Английский язык»
    prof_b1 = ProfileConfig(
        id="p_lang",
        name="Automation",
        languages={"ru": "родной", "en": "B1 — чтение техдокументации с переводчиком и ИИ"},
        search=FilterConfig(remote_only=True),
        scoring=ScoringConfig(min_score=60, batch_size=5),
    )
    # Голый тег без уровня -> штраф СТРОГО 0, даже если LLM по ошибке поставила model_penalty=15!
    bare_tag_desc = (
        "Разработка парсеров и автоматизаций на Python.\n"
        "Ключевые навыки: Python, FastAPI, Git, Английский язык."
    )
    pen_bare, reason_bare = detect_language_gap_penalty(
        prof_b1,
        bare_tag_desc,
        must_have_gaps=["Английский язык"],
        model_penalty=15,
    )
    assert pen_bare == 0
    assert reason_bare == ""

    # Явное строгое требование C1 / встречи с зарубежными клиентами -> реальный штраф 15..20
    strict_en_desc = (
        "Обязанности: разработка AI-ботов и ежедневные встречи с зарубежными клиентами на английском (уровень C1)."
    )
    pen_strict, reason_strict = detect_language_gap_penalty(prof_b1, strict_en_desc, model_penalty=0)
    assert 15 <= pen_strict <= 20
    assert "английск" in reason_strict.lower()

    # 5. Интеграция в TwoPhaseScorer и build_deep_audit_dict: фейковая удалёнка < 30, пустышка/архив < 20 и НЕ clean
    vac_fake_remote = Vacancy(
        source="hh",
        external_id="fr1",
        title="Python разработчик (Удалённо)",
        company="OfficeMask",
        url="https://hh.ru/vacancy/fr1",
        location="Удалённо",
        description="Обязанности: разработка сервисов на Python. Условия: работа в офисе 5/2 в центре города.",
        hydrated=True,
    )
    vac_archived = Vacancy(
        source="hh",
        external_id="ar1",
        title="AI Engineer",
        company="OldCo",
        url="https://hh.ru/vacancy/ar1",
        location="Удалённо",
        description="Вакансия в архиве.",
        hydrated=True,
    )
    p1_raw = json.dumps(
        {
            "items": [
                {"item_id": "0", "score": 88, "summary": "Python", "pros": "Python", "cons": "", "red_flags": ""},
                {"item_id": "1", "score": 80, "summary": "AI", "pros": "AI", "cons": "", "red_flags": ""},
            ]
        },
        ensure_ascii=False,
    )
    router = LLMRouter(providers=[_SeqMockLLM([p1_raw])], retry_sleep_scale=0.0)
    outcomes = TwoPhaseScorer(router=router, profile=prof_b1).score_vacancies([vac_fake_remote, vac_archived])
    assert outcomes[0].score < 30
    assert "фейковая удалёнка" in outcomes[0].red_flags.lower()
    assert outcomes[1].score < 20
    assert outcomes[1].audit_verdict == "suspicious"

    audit_archived = build_deep_audit_dict(
        PrecheckEnrichResponse.model_validate({"verdict": "clean", "verdict_label": "Надёжная"}),
        hydrated=True,
        description_text="Вакансия в архиве.",
        vacancy_title="AI Engineer",
        profile=prof_b1,
    )
    assert audit_archived["verdict"] == "suspicious"
    assert audit_archived["verdict_label"] == "Подозрительная"


def test_repair_legacy_telegram_records_and_docx_extraction(tmp_path: Path) -> None:
    # 1. Ремонт старых битых TG-записей (хэштег в title, Telegram @ в company, фейковая ЗП из #100k и URL ID)
    db = VacancyDB(tmp_path / "tg_repair.db")
    id_8206 = db.upsert_vacancy(
        {
            "profile_id": "p1",
            "source": "tg:@job_python",
            "external_id": "job_python_8206",
            "title": "junior",
            "company": "Telegram @job_python",
            "salary": "50 000–100 000 RUB на руки",
            "salary_min_norm": 50000,
            "salary_max_norm": 100000,
            "salary_currency": "RUB",
            "location": "Удалённо / см. пост",
            "url": "https://t.me/job_python/8206",
            "description": (
                "#junior\n#100k\n#удаленка\n"
                "Вектор Диджитал\n"
                "Младший инженер по внедрению и интеграциям (Python, ИИ-агенты)\n"
                "от 50 000 до 60 000 ₽ за месяц, на руки\n"
                "Формат работы: удалённо"
            ),
            "status": "scored",
            "score": 82,
        }
    )
    id_url_sal = db.upsert_vacancy(
        {
            "profile_id": "p1",
            "source": "tg:@datajob",
            "external_id": "datajob_2884",
            "title": "AI аналитик данных",
            "company": "Telegram @datajob",
            "salary": "от 1 000 171 RUB",
            "salary_min_norm": 1000171,
            "salary_max_norm": None,
            "salary_currency": "RUB",
            "location": "Удалённо",
            "url": "https://t.me/datajob/2884",
            "description": (
                "AI аналитик данных\n"
                "Удалённо.\n"
                "Подробнее: https://example.com/vacancies/1000171"
            ),
            "status": "scored",
            "score": 70,
        }
    )

    repaired_cnt = db.repair_legacy_telegram_vacancies()
    assert repaired_cnt == 2

    v1 = db.get_vacancy_by_id(id_8206)
    assert v1 is not None
    assert "Младший инженер" in v1["title"]
    assert v1["company"] == "Вектор Диджитал"
    assert v1["salary_min_norm"] == 50000
    assert v1["salary_max_norm"] == 60000

    v2 = db.get_vacancy_by_id(id_url_sal)
    assert v2 is not None
    assert v2["salary"] == "См. пост"
    assert v2["salary_min_norm"] is None

    # Повторный прогон идемпотентен
    assert db.repair_legacy_telegram_vacancies() == 0

    # 2. Проверка поддержки .docx резюме без сторонних пакетов
    docx_buf = io.BytesIO()
    xml_body = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        "<w:p><w:r><w:t>Иван Смирнов — Python Automation Engineer</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>Навыки: Python, FastAPI, Telegram-боты, SQLite</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    with zipfile.ZipFile(docx_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", xml_body.encode("utf-8"))
    extracted = extract_resume_bytes("resume.docx", docx_buf.getvalue())
    assert "Иван Смирнов" in extracted
    assert "FastAPI" in extracted


def test_generate_followup_endpoint_grouped_statuses_and_ui_v12(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    root = Path(__file__).resolve().parent.parent
    (tmp_path / "config.example.yaml").write_text(
        (root / "config.example.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (tmp_path / "config.yaml").write_text(
        "version: 2\n"
        "active_profile_id: demo_p\n"
        "llm:\n"
        "  primary:\n"
        "    provider: openai_compatible\n"
        "    model: mock-v12\n"
        "    api_key_env: MOCK_LLM_KEY\n"
        "    base_url: http://localhost:9999/v1\n"
        "profile_files: []\n"
        "profiles:\n"
        "  - id: demo_p\n"
        "    name: Python Automation\n"
        "    email: candidate@example.org\n"
        "    telegram_contact: '@cand_tg'\n"
        "    whatsapp_contact: '+79990001122'\n"
        "    salary_expectation: '120 000 RUB'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MOCK_LLM_KEY", "test-key")

    db = VacancyDB(tmp_path / "vacancies.db")
    vid_applied = db.upsert_vacancy(
        {
            "profile_id": "demo_p",
            "source": "hh",
            "external_id": "fu_1",
            "title": "Python AI Engineer",
            "company": "ProductFlow",
            "url": "https://hh.ru/vacancy/fu_1",
            "description": "Удалённая разработка автоматизаций на Python.",
            "status": "scored",
            "score": 86,
        }
    )
    db.update_user_feedback(vid_applied, "applied")

    vid_interview = db.upsert_vacancy(
        {
            "profile_id": "demo_p",
            "source": "hh",
            "external_id": "in_1",
            "title": "Automation Developer",
            "company": "DialogCorp",
            "url": "https://hh.ru/vacancy/in_1",
            "description": "Автоматизация на Python.",
            "status": "scored",
            "score": 84,
        }
    )
    db.update_user_feedback(vid_interview, "interview")

    vid_rejected = db.upsert_vacancy(
        {
            "profile_id": "demo_p",
            "source": "hh",
            "external_id": "ar_1",
            "title": "Legacy Dev",
            "company": "OldCorp",
            "url": "https://hh.ru/vacancy/ar_1",
            "description": "Поддержка скриптов.",
            "status": "scored",
            "score": 70,
        }
    )
    db.update_user_feedback(vid_rejected, "rejected")

    followup_mock = _SeqMockLLM(
        [
            json.dumps(
                {
                    "followup_text": (
                        "Здравствуйте! Несколько дней назад откликался на позицию Python AI Engineer — "
                        "подскажите, пожалуйста, удалось ли посмотреть резюме и актуальна ли ещё вакансия? "
                        "Буду на связи в Telegram @cand_tg или по почте candidate@example.org. "
                        "WhatsApp: +79990001122"
                    )
                },
                ensure_ascii=False,
            )
        ]
    )
    monkeypatch.setattr(
        "job_radar.gui_setup.LLMRouter.from_config",
        classmethod(lambda cls, cfg: LLMRouter(providers=[followup_mock], retry_sleep_scale=0.0)),
    )

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 1. Групповые статусы Простого режима (in_progress / archive) + funnel_summary
        r_in = requests.get(f"http://127.0.0.1:{port}/api/vacancies?profile_id=demo_p&user_status=in_progress", timeout=5)
        assert r_in.status_code == 200
        d_in = r_in.json()
        assert len(d_in["items"]) == 1
        assert d_in["items"][0]["id"] == vid_interview
        assert d_in["funnel_summary"]["applied"] == 1
        assert d_in["funnel_summary"]["interview"] == 1
        assert d_in["funnel_summary"]["in_progress"] == 1
        assert d_in["funnel_summary"]["archive"] == 1

        r_arch = requests.get(f"http://127.0.0.1:{port}/api/vacancies?profile_id=demo_p&user_status=archive", timeout=5)
        assert r_arch.status_code == 200
        assert len(r_arch.json()["items"]) == 1
        assert r_arch.json()["items"][0]["id"] == vid_rejected

        # 2. Генерация follow-up HR: без длинных тире и без непрошеного телефона/WhatsApp
        r_fu = requests.post(
            f"http://127.0.0.1:{port}/api/vacancies/generate-followup",
            json={"id": vid_applied},
            timeout=5,
        )
        assert r_fu.status_code == 200
        fu_data = r_fu.json()
        assert fu_data["ok"] is True
        txt = fu_data["followup_text"]
        assert "Python AI Engineer" in txt
        assert "—" not in txt and "–" not in txt
        assert "+79990001122" not in txt
        assert "WhatsApp" not in txt
        assert "@cand_tg" in txt
    finally:
        srv.shutdown()
        srv.server_close()

    # 3. Проверяем наличие ключевых UX-элементов v3.0 в собранном бандле (без эмодзи и вырезанных блоков v2)
    web_dist = Path(__file__).resolve().parent.parent / "job_radar" / "web_dist"
    bundle_js = "\n".join(p.read_text(encoding="utf-8") for p in (web_dist / "assets").glob("*.js"))
    for token in (
        "Все новые вакансии разобраны",
        "Отменить",
        "Запомнить мой стиль",
        "Напомнить HR",
        "Обновить сведения",
        "Вы открыли вакансию. Отклик отправлен?",
        "Да, в мои отклики",
    ):
        assert token in bundle_js, f"Не найден обязательный элемент v3.0 в JS-бандле: {token}"
    assert "miniFunnelStrip" not in bundle_js
    assert "simpleOnboardingWizard" not in bundle_js


def test_no_personal_data_leaks_in_universal_core_and_example_profile() -> None:
    import re

    root = Path(__file__).resolve().parent.parent
    files_to_check = [
        root / "job_radar" / "llm" / "prompts.py",
        root / "job_radar" / "llm" / "scorer.py",
        root / "job_radar" / "llm" / "auditor.py",
        root / "job_radar" / "llm" / "letter_guard.py",
        root / "job_radar" / "normalization.py",
        root / "profiles" / "example_universal.yaml",
    ]
    leak_patterns = (
        re.compile(r"\+79\d{9}"),
        re.compile(r"[a-z0-9._%+-]+@(?:gmail\.com|yandex\.ru|mail\.ru)", re.IGNORECASE),
        re.compile(r"[cd]:\\users\\", re.IGNORECASE),
        re.compile(r"\.local\.yaml", re.IGNORECASE),
    )
    for fpath in files_to_check:
        content = fpath.read_text(encoding="utf-8")
        # В example_universal.yaml в первой строке есть комментарий-подсказка про my_track.local.yaml
        scan_text = "\n".join(
            line for line in content.splitlines() if "my_track.local.yaml" not in line
        )
        for pat in leak_patterns:
            m = pat.search(scan_text)
            assert m is None, f"Потенциальная утечка персональных данных '{m.group(0)}' в {fpath.name}"

    # Проверка, что универсальные законы v12 присутствуют в общих промптах для любого пользователя
    pb = PromptBuilder(ProfileConfig(id="any_user", name="Generic Engineer"))
    p1 = pb.build_batch_scoring_system_prompt()
    p2 = pb.build_precheck_enrich_system_prompt()
    assert "Фейковая удалёнка" in p1
    assert "Фейковая удалёнка" in p2
    assert "голый тег/навык «Английский язык»" in p1
    assert "голый тег/навык «Английский язык»" in p2
    assert "ЗАПРЕТ НА ДЛИННЫЕ И СРЕДНИЕ ТИРЕ" in p2
