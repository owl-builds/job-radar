"""Юнит- и интеграционные тесты Resume Studio v2 (Отклик v4.2.0)."""

from __future__ import annotations

import base64
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import yaml

from job_radar.config_schema import (
    CandidateFactSheet,
    FilterConfig,
    ProfileConfig,
    ScoringConfig,
    SkillTiers,
    load_runtime_settings,
)
from job_radar.db import VacancyDB
from job_radar.v4_intel.resume_builder import build_resume_from_scratch
from job_radar.v4_intel.resume_docx import render_resume_docx_bytes
from job_radar.v4_intel.resume_tailor import (
    _is_meaningful_edit,
    assemble_improved_resume,
    audit_resume,
)
from job_radar.v42_resume_api import (
    handle_resume_apply_profile,
    handle_resume_assemble,
    handle_resume_audit,
    handle_resume_build_from_scratch,
    handle_resume_export_docx,
    handle_v42_resume_post,
)


def _assert_no_long_dashes(obj: Any) -> None:
    """Проверяет отсутствие длинных и средних тире (U+2014, U+2013 и аналогов) во всех строках."""
    forbidden = ("\u2014", "\u2013", "\u2012", "\u2015", "&mdash;", "&ndash;")
    if isinstance(obj, str):
        for ch in forbidden:
            assert ch not in obj, f"Обнаружено запрещенное тире {ch!r} в строке: {obj!r}"
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_long_dashes(item)
    elif isinstance(obj, dict):
        for val in obj.values():
            _assert_no_long_dashes(val)


def _sample_profile() -> dict[str, Any]:
    return {
        "id": "translator_cn",
        "name": "Переводчик китайского языка / ВЭД-специалист",
        "bio": (
            "О себе\n"
            "Ответственный, стрессоустойчивый, коммуникабельный специалист. "
            "В мои ежедневные должностные обязанности входило осуществление ведения деловой переписки с поставщиками.\n\n"
            "Опыт работы\n"
            "- Перевод документов с китайского\n"
            "- Занималась проверкой инвойсов и отгрузочных спецификаций в Excel\n"
            "Вела переписку с фабриками в Китае, согласовывала технические спецификации и контракты, "
            "проверяла отгрузочные документы перед отправкой груза, координировала сроки поставки с отделом закупок и логистики.\n\n"
            "Ключевые навыки\n"
            "Китайский язык, Excel, деловая переписка"
        ),
        "languages": {
            "ru": "родной",
            "zh": "HSK5 - письменный и устный перевод",
            "en": "B1 - рабочая переписка",
        },
        "skill_tiers": {
            "hands_on_experience": [
                "Китайский язык, письменный перевод, ВЭД и закупки, Excel, документооборот"
            ],
            "ai_assisted_stack": ["Python (простые скрипты обработки таблиц)"],
            "hard_no_claims": ["1С", "Таможенное декларирование в Альта-ГТД"],
        },
        "real_cases": "Сверила спецификации и контракты по 4 крупным поставкам из Шэньчжэня без расхождений в инвойсах.",
    }


def _sample_vacancies() -> list[dict[str, Any]]:
    return [
        {
            "id": 101,
            "title": "Переводчик китайского языка / Специалист ВЭД",
            "company": "ООО ИмпортЛайн",
            "score": 84,
            "description": (
                "Требуется письменный перевод договоров с китайского языка, ведение ВЭД и закупок, "
                "деловая переписка с поставщиками, работа в Excel и CRM, знание 1С."
            ),
        },
        {
            "id": 102,
            "title": "Менеджер по закупкам (Китай)",
            "company": "ООО ГлобалТрейд",
            "score": 76,
            "description": (
                "Закупки в Китае, логистика, проверка инвойсов, китайский язык HSK5, документооборот, "
                "Excel, базовый SQL для отчетов."
            ),
        },
        {
            "id": 103,
            "title": "Ассистент отдела ВЭД со знанием китайского",
            "company": "ООО ВостокПро",
            "score": 71,
            "description": (
                "Письменный перевод документов с китайского, деловая переписка, Excel, логистика, "
                "желателен английский язык и CRM."
            ),
        },
    ]


# ============================================================================
# 1. Анти-мусорный фильтр `_is_meaningful_edit`
# ============================================================================


def test_meaningful_edit_rejects_word_reordering_empty_and_synonym_swaps() -> None:
    # Классическая жалоба: просто поменяли слова местами
    assert not _is_meaningful_edit(
        "Перевод документов с китайского",
        "С китайского перевод документов",
    )
    assert not _is_meaningful_edit(
        "Подготовка регулярных отчетов в Excel и Google Таблицах",
        "В Excel и Google Таблицах подготовка регулярных отчетов.",
    )
    # Морфологическая перестановка тех же слов без новой конкретики
    assert not _is_meaningful_edit(
        "Перевод договоров с китайского языка",
        "Переводил договоры с китайского языка",
    )
    # Пустой before или совпадение
    assert not _is_meaningful_edit("", "Письменный перевод технических контрактов с китайского")
    assert not _is_meaningful_edit("   ", "Любой текст")
    assert not _is_meaningful_edit("Python разработчик", "python разработчик!")
    # Пустая замена синонима при почти неизменной длине
    assert not _is_meaningful_edit(
        "Делал еженедельные отчеты в Excel",
        "Выполнял еженедельные отчеты в Excel",
    )
    assert not _is_meaningful_edit(
        "Работал с клиентами по почте и телефону",
        "Взаимодействовал с клиентами по почте и телефону",
    )


def test_meaningful_edit_rejects_hallucinated_numbers_and_companies() -> None:
    # Выдуманные проценты / стаж / объемы
    assert not _is_meaningful_edit(
        "Автоматизировал сбор отчетов в Excel",
        "Автоматизировал сбор отчетов в Excel и ускорил работу команды на 45%",
    )
    assert not _is_meaningful_edit(
        "Перевод документов с китайского",
        "Более 5 лет опыта перевода 300 документов с китайского",
    )
    # Выдуманные компании и бренды
    assert not _is_meaningful_edit(
        "Разрабатывал отчетность на SQL",
        "Разрабатывал аналитическую отчетность на SQL в Яндексе",
    )
    assert not _is_meaningful_edit(
        "Вел закупки и логистику поставок",
        "Организовал международную логистику поставок для ООО Ромашка и Ozon",
    )


def test_meaningful_edit_accepts_real_improvements_and_grounded_facts() -> None:
    # Реальное усиление конкретикой без выдумки цифр
    assert _is_meaningful_edit(
        "Перевод документов с китайского",
        "Письменный перевод коммерческих договоров, технических спецификаций и деловой переписки с китайского на русский",
    )
    # Сокращение канцеляризма и воды
    assert _is_meaningful_edit(
        "В мои ежедневные должностные обязанности входило осуществление ведения регулярной отчетности в Excel",
        "Ведение регулярной отчетности в Excel",
    )
    # Сохранение реальных цифр из исходного фрагмента / source_corpus
    assert _is_meaningful_edit(
        "Сверил 4 таблицы Excel на Python",
        "Перевел ручную сверку 4 таблиц Excel в автоматический Python-скрипт с журналом расхождений",
    )
    # Превращение длинной «стены текста» в маркированный список
    assert _is_meaningful_edit(
        "Вела переписку с фабриками в Китае, согласовывала технические спецификации и контракты, "
        "проверяла отгрузочные документы перед отправкой груза, координировала сроки поставки с отделом закупок.",
        "- Деловая переписка с фабриками в Китае и согласование сроков с отделом закупок\n"
        "- Согласование технических спецификаций и контрактов\n"
        "- Проверка отгрузочных документов перед отправкой груза",
    )


# ============================================================================
# 2. Аудит резюме `audit_resume` (fallback + LLM с фильтрацией мусора)
# ============================================================================


def test_audit_resume_fallback_produces_useful_grounded_output() -> None:
    profile = _sample_profile()
    vacancies = _sample_vacancies()

    res = audit_resume(profile, vacancies, vacancy_id=101, router=None)
    assert {"edits", "highlight_skills", "market_gaps", "base_resume_text"}.issubset(res.keys())
    assert res["base_resume_text"]
    assert res["used_llm"] is False
    assert 1 <= len(res["edits"]) <= 8

    for edit in res["edits"]:
        assert {"id", "section", "before", "after", "why", "category"}.issubset(edit.keys())
        assert edit["category"] in ("clarity", "impact", "keywords", "structure")
        assert edit["before"] in res["base_resume_text"]
        assert _is_meaningful_edit(edit["before"], edit["after"], source_corpus=res["base_resume_text"] + "\n" + profile["real_cases"])

    hi_names = {h["skill"] for h in res["highlight_skills"]}
    gap_names = {g["skill"] for g in res["market_gaps"]}
    assert "Китайский язык" in hi_names or "Excel" in hi_names
    assert all(h["frequency"] >= 1 for h in res["highlight_skills"])
    # 1С указана в hard_no_claims -> не должна попасть в highlight_skills, а может быть в market_gaps
    assert "1С" not in hi_names
    assert "CRM" in gap_names or "1С" in gap_names
    _assert_no_long_dashes(res)


def test_audit_resume_llm_filters_garbage_and_hallucinations() -> None:
    profile = _sample_profile()
    vacancies = _sample_vacancies()

    class _MixedAuditRouter:
        is_available = True

        def complete_structured(self, system_prompt: str, user_prompt: str, schema_cls: Any) -> tuple[Any, None]:
            _ = (system_prompt, user_prompt)
            payload = {
                "edits": [
                    # 1. Мусор: перестановка слов -> ДОЛЖНА БЫТЬ ОТБРОШЕНА
                    {
                        "section": "Опыт работы",
                        "before": "- Перевод документов с китайского",
                        "after": "- С китайского перевод документов",
                        "why": "Лучше порядок слов",
                        "category": "clarity",
                    },
                    # 2. Галлюцинация: выдуманные цифры -> ДОЛЖНА БЫТЬ ОТБРОШЕНА
                    {
                        "section": "Опыт работы",
                        "before": "- Перевод документов с китайского",
                        "after": "- Перевод 500+ договоров с китайского с ускорением на 60%",
                        "why": "Добавили метрики",
                        "category": "impact",
                    },
                    # 3. Нарушение честности: вписывание hard_no (1С) -> ДОЛЖНА БЫТЬ ОТБРОШЕНА
                    {
                        "section": "Ключевые навыки",
                        "before": "Китайский язык, Excel, деловая переписка",
                        "after": "Китайский язык, Excel, деловая переписка, уверенная работа в 1С",
                        "why": "Есть в вакансии",
                        "category": "keywords",
                    },
                    # 4. Качественная правка (убираем воду и длинные тире) -> ДОЛЖНА ПРОЙТИ
                    {
                        "section": "О себе",
                        "before": (
                            "Ответственный, стрессоустойчивый, коммуникабельный специалист. "
                            "В мои ежедневные должностные обязанности входило осуществление ведения деловой переписки с поставщиками."
                        ),
                        "after": "Специалист по ВЭД и деловой переписке с китайскими поставщиками — подготовка контрактов и сверка спецификаций.",
                        "why": "Убраны общие штампы — оставлена суть опыта.",
                        "category": "clarity",
                    },
                    # 5. Качественная правка с реальным кейсом (цифра 4 есть в профиле) -> ДОЛЖНА ПРОЙТИ
                    {
                        "section": "Опыт работы",
                        "before": "- Перевод документов с китайского",
                        "after": "- Письменный перевод договоров и технических спецификаций с китайского (сверка по 4 крупным поставкам без расхождений в инвойсах)",
                        "why": "Показан конкретный тип документов и реальный кейс из профиля.",
                        "category": "impact",
                    },
                ]
            }
            return schema_cls.model_validate(payload), None

    res = audit_resume(profile, vacancies, vacancy_id=101, router=_MixedAuditRouter())
    assert res["used_llm"] is True
    assert len(res["edits"]) == 2
    afters = " ".join(e["after"] for e in res["edits"])
    assert "С китайского перевод документов" not in afters
    assert "500+" not in afters
    assert "60%" not in afters
    assert "1С" not in afters
    assert "Письменный перевод договоров" in afters
    _assert_no_long_dashes(res)


# ============================================================================
# 3. Сборка резюме `assemble_improved_resume`
# ============================================================================


def test_assemble_improved_resume_applies_selected_and_leaves_unselected_intact() -> None:
    base = (
        "О себе\n"
        "Обычное описание кандидата.\n\n\n\n"
        "Опыт работы\n"
        "- Перевод документов с китайского\n"
        "- Проверка   инвойсов   в Excel\n\n"
        "Ключевые навыки\n"
        "Китайский язык, Excel"
    )
    accepted_edits = [
        {
            "id": "edit_1",
            "section": "Опыт работы",
            "before": "- Перевод документов с китайского",
            "after": "- Письменный перевод договоров и спецификаций с китайского — без ошибок",
            "accepted": True,
        },
        {
            "id": "edit_2",
            "section": "О себе",
            "before": "Обычное описание кандидата.",
            "after": "ЭТО НЕ ДОЛЖНО ПРИМЕНИТЬСЯ",
            "accepted": False,
        },
        {
            # Нормализация пробелов: в базе тройные пробелы
            "id": "edit_3",
            "section": "Опыт работы",
            "before": "- Проверка инвойсов в Excel",
            "after": "- Сверка инвойсов и упаковочных листов в Excel",
        },
        {
            # Fallback в секцию, когда `before` не найден в тексте
            "id": "edit_4",
            "section": "Ключевые навыки",
            "before": "Фрагмент, которого уже нет в резюме",
            "after": "ВЭД, документооборот, деловая переписка",
        },
    ]

    res = assemble_improved_resume(base, accepted_edits)
    assert res["ok"] is True
    assert res["applied_count"] == 3
    assembled = res["assembled_text"]
    assert "Письменный перевод договоров и спецификаций с китайского - без ошибок" in assembled
    assert "Обычное описание кандидата." in assembled
    assert "ЭТО НЕ ДОЛЖНО ПРИМЕНИТЬСЯ" not in assembled
    assert "Сверка инвойсов и упаковочных листов в Excel" in assembled
    assert "ВЭД, документооборот, деловая переписка" in assembled
    assert "\n\n\n" not in assembled
    _assert_no_long_dashes(res)


# ============================================================================
# 4. Конструктор с нуля `build_resume_from_scratch` (RU/EN, fallback + LLM)
# ============================================================================


def test_build_resume_from_scratch_fallback_ru_gender_and_en() -> None:
    res_ru_f = build_resume_from_scratch(
        target_role="Переводчик китайского языка",
        experience_notes="Работала с поставщиками из Китая. Переводила договоры и спецификации.",
        skills_text="Китайский язык, письменный перевод, Excel, ВЭД",
        languages_text="Русский: родной\nКитайский: HSK5",
        education_text="МГЛУ, Лингвистика, 2022",
        gender_mode="auto",
        target_language="ru",
        llm_router=None,
    )
    assert res_ru_f["ok"] is True
    txt_ru = res_ru_f["resume_text"]
    for header in ("Желаемая должность", "Кратко о себе", "Ключевые навыки", "Опыт и достижения", "Языки", "Образование"):
        assert header in txt_ru
    assert "Готова" in txt_ru
    assert "Китайский язык" in res_ru_f["suggested_skills"]
    _assert_no_long_dashes(res_ru_f)

    res_en = build_resume_from_scratch(
        target_role="Python Automation Engineer",
        experience_notes="Built ETL scripts for daily CSV reconciliation. Automated reporting pipelines.",
        skills_text="Python, SQL, SQLite, Linux, Git",
        languages_text="Russian: Native; English: B2",
        education_text="BSc in Computer Science, 2021",
        gender_mode="neutral",
        target_language="en",
        llm_router=None,
    )
    assert res_en["ok"] is True
    txt_en = res_en["resume_text"]
    for header in ("Target Role", "Summary", "Key Skills", "Experience and Achievements", "Languages", "Education"):
        assert header in txt_en
    assert "Python" in res_en["suggested_skills"]
    _assert_no_long_dashes(res_en)


def test_build_resume_from_scratch_llm_and_hallucination_fallback() -> None:
    class _GoodBuilderRouter:
        is_available = True

        def complete_structured(self, system_prompt: str, user_prompt: str, schema_cls: Any) -> tuple[Any, None]:
            _ = (system_prompt, user_prompt)
            return (
                schema_cls.model_validate(
                    {
                        "resume_text": (
                            "Желаемая должность\nАналитик данных\n\n"
                            "Кратко о себе\nСпециализируюсь на SQL-отчетности и автоматизации таблиц.\n\n"
                            "Ключевые навыки\nSQL, Python, Excel\n\n"
                            "Опыт и достижения\n- Автоматизировал сбор еженедельных сводок в Excel и SQL — без ручной сверки\n\n"
                            "Языки\n- Русский: родной\n\n"
                            "Образование\n- Технический университет, Прикладная информатика"
                        ),
                        "suggested_skills": ["SQL", "Python", "Excel", "Отчётность"],
                    }
                ),
                None,
            )

    res_ok = build_resume_from_scratch(
        target_role="Аналитик данных",
        experience_notes="Автоматизировал сбор еженедельных сводок в Excel и SQL",
        skills_text="SQL, Python, Excel",
        languages_text="Русский: родной",
        education_text="Технический университет, Прикладная информатика",
        gender_mode="male",
        target_language="ru",
        llm_router=_GoodBuilderRouter(),
    )
    assert res_ok["ok"] is True
    assert "Аналитик данных" in res_ok["resume_text"]
    assert "Отчётность" in res_ok["suggested_skills"]
    _assert_no_long_dashes(res_ok)

    # LLM выдумал 10 лет стажа и компанию Яндекс -> должен сработать чистый fallback без галлюцинаций
    class _HallucinatingRouter:
        is_available = True

        def complete_structured(self, system_prompt: str, user_prompt: str, schema_cls: Any) -> tuple[Any, None]:
            _ = (system_prompt, user_prompt)
            return (
                schema_cls.model_validate(
                    {
                        "resume_text": "Работал 10 лет в Яндексе и поднял выручку на 85%.",
                        "suggested_skills": ["Kubernetes"],
                    }
                ),
                None,
            )

    res_fb = build_resume_from_scratch(
        target_role="Аналитик данных",
        experience_notes="Делал сводки в Excel",
        skills_text="Excel, SQL",
        languages_text="Русский: родной",
        education_text="ВУЗ",
        target_language="ru",
        llm_router=_HallucinatingRouter(),
    )
    assert res_fb["ok"] is True
    assert "Яндекс" not in res_fb["resume_text"]
    assert "85%" not in res_fb["resume_text"]
    assert "Делал сводки в Excel" in res_fb["resume_text"]


# ============================================================================
# 5. Генератор Word `.docx` на чистом stdlib `render_resume_docx_bytes`
# ============================================================================


def test_render_resume_docx_bytes_valid_zip_xml_and_special_chars() -> None:
    resume_text = (
        "О себе\n"
        "Инженер R&D и автоматизации с фокусом на скорость < 10ms & надежность > 99%.\n\n"
        "Ключевые навыки\n"
        "- **Python & SQL**: скрипты, парсинг <HTML/XML>\n"
        "* Работа с ООО «Альфа & Бета»\n\n"
        "Образование\n"
        "Технический университет, 2020"
    )
    raw = render_resume_docx_bytes(
        resume_text,
        full_name="Иван Петров & Co",
        target_role="Python Developer <Backend>",
    )
    assert isinstance(raw, bytes) and len(raw) > 500

    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        names = set(zf.namelist())
        assert {
            "[Content_Types].xml",
            "_rels/.rels",
            "word/document.xml",
            "word/styles.xml",
        }.issubset(names)

        # Каждый XML/rels файл внутри архива обязан парситься ElementTree без ошибок
        for member in names:
            xml_bytes = zf.read(member)
            root = ET.fromstring(xml_bytes)
            assert root is not None

        doc_root = ET.fromstring(zf.read("word/document.xml"))
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        all_text = "".join(el.text or "" for el in doc_root.findall(".//w:t", ns))

        assert "Иван Петров & Co" in all_text
        assert "Python Developer <Backend>" in all_text
        assert "R&D" in all_text
        assert "< 10ms & надежность > 99%" in all_text
        assert "Python & SQL" in all_text
        assert "<HTML/XML>" in all_text
        assert "ООО «Альфа & Бета»" in all_text
        # Маркеры списка отрендерены, а сырые `**` не утекли в текст
        assert "• " in all_text
        assert "**" not in all_text


# ============================================================================
# 6. Единый API-адаптер `job_radar/v42_resume_api.py`
# ============================================================================


def test_v42_resume_api_handlers_and_apply_profile_preserves_settings(tmp_path: Path) -> None:
    # Готовим полноценный мультипрофильный config.yaml + profiles/<id>.local.yaml + БД
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)

    initial_profile = ProfileConfig(
        id="work_track",
        name="Аналитик данных",
        bio="Старое резюме: занималась отчетами в Excel и SQL.",
        email="user@example.test",
        salary_expectation="150 000 RUB",
        languages={"ru": "родной", "en": "B1 - чтение документации"},
        skill_tiers=SkillTiers(
            hands_on_experience=["SQL, Excel, Python"],
            hard_no_claims=["Kubernetes"],
        ),
        facts=CandidateFactSheet(confirmed_skills=["SQL", "Excel"]),
        must_have=["SQL", "Удаленка"],
        deal_breakers=["Холодные звонки"],
        search=FilterConfig(
            queries=["Аналитик данных", "SQL аналитик"],
            company_blacklist=["badcorp"],
            min_salary=120_000,
        ),
        scoring=ScoringConfig(min_score=68),
    )
    prof_path = profiles_dir / "work_track.local.yaml"
    prof_path.write_text(
        yaml.safe_dump(initial_profile.model_dump(mode="json"), allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "active_profile_id": "work_track",
                "profile_files": ["profiles/work_track.local.yaml"],
                "profiles": [],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    db = VacancyDB(tmp_path / "vacancies.db")
    db.sync_profiles([initial_profile])

    # 1) audit
    audit_payload, st_audit = handle_resume_audit(
        {
            "profile_id": "work_track",
            "use_llm": False,
            "vacancies": [
                {"id": 1, "title": "SQL Аналитик", "description": "SQL, Excel, Python, Power BI", "score": 80}
            ],
        },
        base_dir=tmp_path,
    )
    assert st_audit == 200
    assert audit_payload["ok"] is True
    assert audit_payload["base_resume_text"] == initial_profile.bio

    # 2) assemble
    asm_payload, st_asm = handle_resume_assemble(
        {
            "base_resume_text": initial_profile.bio,
            "accepted_edits": [
                {
                    "section": "О себе",
                    "before": "занималась отчетами в Excel и SQL.",
                    "after": "автоматизировала регулярную отчетность в Excel и SQL.",
                }
            ],
        }
    )
    assert st_asm == 200
    assert asm_payload["ok"] is True
    assert asm_payload["applied_count"] == 1
    assert "автоматизировала регулярную отчетность" in asm_payload["assembled_text"]

    # 3) export-docx
    exp_payload, st_exp = handle_resume_export_docx(
        {
            "resume_text": asm_payload["assembled_text"],
            "full_name": "Анна Смирнова",
            "target_role": "Аналитик данных & BI",
        }
    )
    assert st_exp == 200
    assert exp_payload["ok"] is True
    assert re.fullmatch(r"otklik-resume-\d{8}\.docx", exp_payload["filename"])
    decoded_docx = base64.b64decode(exp_payload["content_b64"])
    with zipfile.ZipFile(io.BytesIO(decoded_docx), "r") as zf:
        ET.fromstring(zf.read("word/document.xml"))

    # 4) build-from-scratch
    built_payload, st_built = handle_resume_build_from_scratch(
        {
            "target_role": "Аналитик данных",
            "experience_notes": "Настраивала регулярные отчеты и сверки в SQL и Excel.",
            "skills_text": "SQL, Excel, Python",
            "languages_text": "Русский: родной",
            "education_text": "Экономический факультет, 2021",
            "gender_mode": "female",
            "target_language": "ru",
            "use_llm": False,
        }
    )
    assert st_built == 200
    assert built_payload["ok"] is True
    assert "Ключевые навыки" in built_payload["resume_text"]

    # 5) apply-profile через маршрутизатор handle_v42_resume_post (без потери настроек!)
    new_resume = built_payload["resume_text"]
    apply_res = handle_v42_resume_post(
        "/api/v4/resume-studio/apply-profile",
        {"profile_id": "work_track", "resume_text": new_resume},
        base_dir=tmp_path,
    )
    assert apply_res is not None
    apply_payload, st_apply = apply_res
    assert st_apply == 200
    assert apply_payload["ok"] is True
    assert apply_payload["profile_id"] == "work_track"

    # Проверяем, что bio обновилось, а ВСЕ остальные настройки профиля сохранились на 100%
    reloaded = load_runtime_settings(config_path=cfg_path, base_dir=tmp_path)
    saved_prof = reloaded.config.profiles[0]
    assert saved_prof.bio == new_resume
    assert saved_prof.name == "Аналитик данных"
    assert saved_prof.email == "user@example.test"
    assert saved_prof.salary_expectation == "150 000 RUB"
    assert saved_prof.languages == {"ru": "родной", "en": "B1 - чтение документации"}
    assert saved_prof.skill_tiers.hard_no_claims == ["Kubernetes"]
    assert saved_prof.search.queries == ["Аналитик данных", "SQL аналитик"]
    assert saved_prof.search.company_blacklist == ["badcorp"]
    assert saved_prof.search.min_salary == 120_000
    assert saved_prof.scoring.min_score == 68
    assert saved_prof.deal_breakers == ["Холодные звонки"]

    # Несуществующий профиль -> 404
    err_payload, st_err = handle_resume_apply_profile(
        {"profile_id": "missing_profile", "resume_text": "Текст"},
        base_dir=tmp_path,
    )
    assert st_err == 404
    assert err_payload["ok"] is False

    # Пустой resume_text -> 400
    empty_payload, st_empty = handle_resume_apply_profile(
        {"profile_id": "work_track", "resume_text": "   "},
        base_dir=tmp_path,
    )
    assert st_empty == 400
    assert empty_payload["ok"] is False


def test_builder_and_audit_survive_exploding_router() -> None:
    class _ExplodingRouter:
        is_available = True

        def complete_structured(self, *args: Any, **kwargs: Any) -> Any:
            raise TimeoutError("LLM timeout")

    built = build_resume_from_scratch(
        target_role="Python Developer",
        experience_notes="Automated CSV parsing in Python.",
        skills_text="Python, SQL, Git",
        languages_text="English: B2",
        education_text="CS Degree",
        gender_mode="auto",
        target_language="en",
        llm_router=_ExplodingRouter(),
    )
    assert built["ok"] is True
    assert "Target Role" in built["resume_text"]
    assert "Python" in built["suggested_skills"]

    audited = audit_resume(_sample_profile(), _sample_vacancies(), router=_ExplodingRouter())
    assert audited["used_llm"] is False
    assert audited["base_resume_text"]
    assert len(audited["edits"]) >= 1
    _assert_no_long_dashes(audited)

