"""Комплексные автотесты стабилизации: анти-галлюцинации copilot, предсортировка pipeline и гигиена GUI."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

import requests
import yaml

from job_radar.config_schema import FilterConfig, LLMProviderConfig, ProfileConfig, load_runtime_settings
from job_radar.gui_setup import (
    _HTML_PAGE,
    GuiFormState,
    create_setup_server,
    save_gui_state,
)
from job_radar.llm.auditor import DeepAuditResponse
from job_radar.llm.copilot import (
    analyze_resume_with_advice,
    extract_text_from_resume,
    normalize_resume_text,
    review_profile_with_ai,
)
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.pipeline import prescore_vacancy, prioritize_candidates
from job_radar.sources.base import Vacancy

SYNTHETIC_RESUME_WITH_PDF_ARTIFACTS = """
Кандидат А. (обезличенное резюме)
Формат работы: удалённо, самозанятость / ГПХ.

Опыт работы (~3 года в ИТ-инфраструктуре, поддержке и автомати-\nзации отчётности):
- Поддержка пользователей, администрирование рабочих станций и 1C.
- Автоматизация отчётности на Python (Pandas, OpenPyXL).

Проектная автоматизация и внутренние утилиты:
- Парсинг сайтов и браузерная автоматизация (Selenium, Ul. Vision, BeautifulSoup).
- Разработка Telegram-ботов и локальных десктоп-утилит со сборкой в PyInstaller.
- Al-автоматизация и Al агенты: интеграции с LLM и внешними АРІ.
""".strip()


class _StubProvider(BaseLLMProvider):
    def __init__(self, responses: list[str]) -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model="stub", rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test")
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls.append((system_prompt, user_prompt))
        return LLMCallResult(raw_text=self._responses.pop(0), model="stub", provider="openai_compatible")


def test_normalize_resume_text_fixes_pdf_artifacts_without_breaking_prose(tmp_path: Path) -> None:
    raw = (
        "Опыт автомати-\nзации отчётности. Инструменты: Ul. Vision, Ul.Vision, Al-агенты, "
        "Al автоматизация, интеграция с АРІ и 1C. Обычный текст: Al Pacino stays fine in general prose."
    )
    cleaned = normalize_resume_text(raw)
    assert "автоматизации" in cleaned
    assert "UI.Vision" in cleaned
    assert "Ul. Vision" not in cleaned
    assert "Ul.Vision" not in cleaned
    assert "AI-агенты" in cleaned
    assert "AI автоматизация" in cleaned
    assert "API" in cleaned
    assert "АРІ" not in cleaned
    assert "1С" in cleaned
    assert "1C" not in cleaned
    # Не ломает обычную английскую фразу вне техконтекста
    assert "Al Pacino" in cleaned

    # Универсальная обёртка extract_text_from_resume работает и с файлом, и с байтами
    txt_file = tmp_path / "synthetic_cv.txt"
    txt_file.write_text(raw, encoding="utf-8")
    assert "UI.Vision" in extract_text_from_resume(txt_file)
    assert "AI-агенты" in extract_text_from_resume("synthetic_cv.txt", raw.encode("utf-8"))


def test_copilot_grounds_fulltext_queries_strips_hallucinations_and_enforces_forbidden_domains() -> None:
    # Мок LLM намеренно возвращает галлюцинации, широкие слова и запрещённые домены
    hallucinated_response = json.dumps(
        {
            "id": "ai_automator_python",
            "name": "Python / AI Automation",
            "language": "ru",
            "bio": (
                "~3 года в ИТ-инфраструктуре, поддержке и автоматизации отчётности + "
                "проектная автоматизация на Python/LLM (Pandas, OpenPyXL, Selenium, UI.Vision, PyInstaller). "
                "Формат: удалённо, самозанятость."
            ),
            "must_have": ["Python автоматизация", "LLM-интеграции"],
            "nice_to_have": ["Telegram-боты"],
            "deal_breakers": ["1С", "звонки", "поддержка"],
            "custom_instructions": "Убрать 1С, поддержку пользователей, звонки и холодные продажи.",
            "queries": [
                "Python автоматизация",
                "AI автоматизатор",
                "Разработчик внутренних инструментов",
                "Программист 1С",
                "Инженер технической поддержки",
                "Парсинг данных Python",
                "Разработчик Telegram ботов",
                "Специалист по автоматизации отчётности",
                "LLM интеграции",
                "Лишний восьмой запрос",
            ],
            "fulltext_queries": [
                "Python",
                "REST API",
                "AI",
                "SQL",
                "LangChain",
                "LlamaIndex",
                "CrewAI",
                "Docker",
                "PostgreSQL",
                "Asyncio",
                "1С",
                "поддержка",
                "Pandas",
                "Selenium",
                "UI.Vision",
                "PyInstaller",
                "Telegram-боты",
                "LLM",
            ],
            "tg_keywords": ["python", "llm", "1с", "поддержка", "telegram", "парсинг"],
            "stop_words_title": ["senior", "java"],
            "min_salary": 100000,
            "salary_currency": "RUB",
            "remote_only": True,
            "resume_advice": [
                "Вынеси проекты по автоматизации на Python и LLM выше блока ИТ-поддержки.",
            ],
            "suggested_edits": [
                {
                    "field": "fulltext_queries",
                    "label": "Маркеры по описанию",
                    "mode": "append",
                    "value": "LangChain, Docker, PostgreSQL, OpenPyXL, Python",
                    "reason": "Дополнит маркеры стека",
                },
                {
                    "field": "fulltext_queries",
                    "label": "Маркеры по описанию",
                    "mode": "append",
                    "value": "CrewAI, Asyncio",
                    "reason": "Только выдуманные технологии — правка должна исчезнуть полностью",
                },
                {
                    "field": "about",
                    "label": "О себе",
                    "mode": "append",
                    "value": "Коммерческий опыт с Docker и Kubernetes.",
                    "reason": "Попытка дописать отсутствующие технологии",
                },
                {
                    "field": "queries",
                    "label": "Поисковые запросы",
                    "mode": "append",
                    "value": "Специалист 1С, Инженер автоматизации",
                    "reason": "Уточнит заголовки",
                },
                {
                    "field": "min_score",
                    "label": "Мин. балл AI",
                    "mode": "replace",
                    "value": "65",
                    "reason": "Отсечёт слабые совпадения",
                },
            ],
        },
        ensure_ascii=False,
    )
    prov = _StubProvider([hallucinated_response])
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    custom_instr = "Убрать 1С, техподдержку, звонки и холодные продажи. Приоритет — асинхронная удалёнка."

    res = analyze_resume_with_advice(
        router,
        SYNTHETIC_RESUME_WITH_PDF_ARTIFACTS,
        language="ru",
        custom_instructions=custom_instr,
    )

    # 1. В промпт ушёл уже нормализованный текст без PDF-артефактов
    sent_user_prompt = prov.calls[0][1]
    assert "UI.Vision" in sent_user_prompt
    assert "AI-автоматизация" in sent_user_prompt
    assert "API" in sent_user_prompt
    assert "АРІ" not in sent_user_prompt

    # 2. Из fulltext_queries вырезаны все галлюцинации, широкие слова и запрещённые домены
    ft_lower = [x.lower() for x in res.profile.search.fulltext_queries]
    for banned in ("langchain", "llamaindex", "crewai", "docker", "postgresql", "asyncio", "python", "rest api", "ai", "sql", "1с", "поддержка"):
        assert banned not in ft_lower, f"В fulltext_queries просочился недопустимый маркер: {banned}"
    for expected in ("pandas", "selenium", "ui.vision", "pyinstaller", "telegram-боты", "llm"):
        assert expected in ft_lower, f"Реальный маркер из резюме потерян: {expected}"
    assert len(res.profile.search.fulltext_queries) <= 7

    # 3. queries <= 7 и не содержат запрещённых тем (1С / поддержка)
    assert len(res.profile.search.queries) <= 7
    assert not any("1с" in q.lower() or "поддерж" in q.lower() for q in res.profile.search.queries)

    # 4. Запрещённые темы из custom_instructions гарантированно попали в stop_words_title и убраны из tg_keywords
    sw_lower = [x.lower() for x in res.profile.search.stop_words_title]
    assert "1с" in sw_lower
    assert "поддержка" in sw_lower
    assert "звонки" in sw_lower
    assert "продажи" in sw_lower
    assert not any(k.lower() in ("1с", "поддержка") for k in res.profile.search.tg_keywords)

    # 5. suggested_edits также очищены от галлюцинаций и запрещённых тем
    ft_edits = [e for e in res.suggested_edits if e.field == "fulltext_queries"]
    assert len(ft_edits) == 1
    assert ft_edits[0].value == "OpenPyXL"
    assert not any(e.field == "about" for e in res.suggested_edits)
    q_edits = [e for e in res.suggested_edits if e.field == "queries"]
    assert len(q_edits) == 1
    assert q_edits[0].value == "Инженер автоматизации"
    assert any(e.field == "min_score" and e.value == "65" for e in res.suggested_edits)

    # 6. review_profile_with_ai также фильтрует галлюцинации в suggested_edits
    rev_prov = _StubProvider(
        [
            json.dumps(
                {
                    "resume_advice": ["Уточни метрики скриптов."],
                    "suggested_edits": [
                        {
                            "field": "fulltext_queries",
                            "label": "Маркеры по описанию",
                            "mode": "append",
                            "value": "LangChain, Docker, OpenPyXL",
                            "reason": "Тест фильтра",
                        },
                        {
                            "field": "title_exclude",
                            "label": "Стоп-слова в заголовке",
                            "mode": "append",
                            "value": "колл-центр, телемаркетинг",
                            "reason": "Отрежет звонки",
                        },
                    ],
                },
                ensure_ascii=False,
            )
        ]
    )
    rev = review_profile_with_ai(
        LLMRouter(providers=[rev_prov], retry_sleep_scale=0.0),
        {
            "profile_name": "Python Automation",
            "bio": "Автоматизация отчётности на Python: Pandas, OpenPyXL, Selenium.",
            "fulltext_queries": "Pandas, Selenium",
            "custom_instructions": "Без звонков и 1С",
        },
    )
    rev_ft = [e for e in rev.suggested_edits if e.field == "fulltext_queries"]
    assert len(rev_ft) == 1 and rev_ft[0].value == "OpenPyXL"


def test_pipeline_prescore_and_prioritize_candidates_ranks_relevance_and_balances_sources() -> None:
    profile = ProfileConfig(
        id="auto_prof",
        name="Python Automation",
        bio="Автоматизация на Python, Selenium, Pandas, LLM.",
        deal_breakers=["холодные звонки", "1С"],
        search=FilterConfig(
            queries=["Python автоматизация", "AI автоматизатор", "Разработчик внутренних инструментов"],
            fulltext_queries=["Pandas", "Selenium", "UI.Vision", "LLM", "PyInstaller"],
            tg_keywords=["python", "llm", "selenium"],
        ),
    )

    noise_tg = Vacancy(
        source="telegram:jobs",
        external_id="n1",
        title="#ищуработу Python",
        company="Не указана",
        url="https://t.me/jobs/1",
        salary="Не указана",
        description="#ищуработу #резюме Готов к проектам, подписывайтесь на канал!",
        hydrated=True,
    )
    empty_short = Vacancy(
        source="hh",
        external_id="e1",
        title="Менеджер проекта",
        company="SomeCorp",
        url="https://hh.ru/vacancy/e1",
        salary="Не указана",
        description="",
        hydrated=True,
    )
    relevant_hh_1 = Vacancy(
        source="hh",
        external_id="h1",
        title="Python автоматизация и парсинг",
        company="DataTools",
        url="https://hh.ru/vacancy/h1",
        salary="140 000 – 180 000 RUB",
        salary_min_norm=140000,
        description="Разработка внутренних инструментов на Python, Pandas, Selenium и интеграции с LLM. " * 8,
        hydrated=True,
    )
    relevant_hh_2 = Vacancy(
        source="hh",
        external_id="h2",
        title="AI автоматизатор (Python)",
        company="FlowLab",
        url="https://hh.ru/vacancy/h2",
        salary="150 000 RUB",
        salary_min_norm=150000,
        description="Автоматизация процессов: Python, LLM, UI.Vision, сборка утилит в PyInstaller. " * 8,
        hydrated=True,
    )
    relevant_habr = Vacancy(
        source="habr",
        external_id="hb1",
        title="Разработчик внутренних инструментов (Python)",
        company="ToolBox",
        url="https://career.habr.com/vacancies/hb1",
        salary="160 000 RUB",
        salary_min_norm=160000,
        description="Поддержка и развитие скриптов автоматизации на Pandas, Selenium и LLM API. " * 8,
        hydrated=True,
    )
    relevant_tg = Vacancy(
        source="telegram:job_python",
        external_id="tg1",
        title="AI автоматизатор на Python",
        company="BotStudio",
        url="https://t.me/job_python/99",
        salary="130 000 RUB",
        description="Ищем инженера по автоматизации: Python, Selenium, Pandas, LLM интеграции. " * 6,
        hydrated=True,
    )

    # Локальный скор релевантной вакансии значительно выше шума и пустой карточки
    assert prescore_vacancy(relevant_hh_1, profile) > prescore_vacancy(empty_short, profile)
    assert prescore_vacancy(empty_short, profile) > prescore_vacancy(noise_tg, profile)

    # При сортировке релевантные карточки с разных источников идут в топе, а шум — в самом конце
    many_hh = [
        Vacancy(
            source="hh",
            external_id=f"hh_extra_{i}",
            title="Python автоматизация",
            company=f"AutoCorp{i}",
            url=f"https://hh.ru/vacancy/extra_{i}",
            salary="150 000 RUB",
            salary_min_norm=150000,
            description="Автоматизация на Python, Pandas и Selenium. " * 8,
            hydrated=True,
        )
        for i in range(6)
    ]
    mixed = [noise_tg, empty_short, *many_hh, relevant_hh_1, relevant_hh_2, relevant_habr, relevant_tg]
    ordered = prioritize_candidates(mixed, profile)

    top_sources = {v.source.split(":", 1)[0] for v in ordered[:5]}
    assert {"hh", "habr", "telegram"}.issubset(top_sources), f"Нарушено разнообразие источников в топе: {top_sources}"
    # Шум и пустая карточка гарантированно вытеснены в хвост
    assert ordered[-1].external_id == "n1"
    assert ordered[-2].external_id == "e1"


def test_gui_profile_id_change_cleans_duplicates_and_preserves_config_sections(tmp_path: Path) -> None:
    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    # 1. Сохраняем первичный профиль my_track
    st1 = GuiFormState(
        api_key="AQ_test_key",
        profile_id="my_track",
        profile_name="Initial Track",
        bio="Начальный профиль",
        queries=["Python разработчик"],
    )
    _, cfg_p, prof1_p = save_gui_state(tmp_path, st1)
    assert prof1_p.name == "my_track.local.yaml" and prof1_p.exists()

    # Имитируем пользовательскую настройку в config.yaml и сторонний забытый .local.yaml
    cfg_raw = yaml.safe_load(cfg_p.read_text(encoding="utf-8"))
    cfg_raw["delivery"]["max_telegram_cards"] = 7
    cfg_p.write_text(yaml.safe_dump(cfg_raw, allow_unicode=True, sort_keys=False), encoding="utf-8")

    orphan = tmp_path / "profiles" / "orphan_old.local.yaml"
    orphan.write_text(
        yaml.safe_dump({"id": "orphan_old", "name": "Orphan", "enabled": True}, allow_unicode=True),
        encoding="utf-8",
    )

    # 2. Через HTTP /api/save меняем profile_id на ai_automator_python (как после импорта резюме)
    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        st_payload = requests.get(base + "/api/state", timeout=5).json()["state"]
        st_payload["previous_profile_id"] = "my_track"
        st_payload["profile_id"] = "ai_automator_python"
        st_payload["profile_name"] = "AI Automator Python"
        st_payload["queries"] = "Python автоматизация, AI автоматизатор"

        r_save = requests.post(base + "/api/save", json=st_payload, timeout=5)
        assert r_save.status_code == 200
        d_save = r_save.json()
        assert d_save["ok"] is True
        assert d_save["profile_id"] == "ai_automator_python"

        # Старый my_track.local.yaml удалён, новый создан
        assert not (tmp_path / "profiles" / "my_track.local.yaml").exists()
        assert (tmp_path / "profiles" / "ai_automator_python.local.yaml").exists()

        # Посторонний orphan_old.local.yaml деактивирован (enabled: false) — нет двух активных .local.yaml
        orphan_data = yaml.safe_load(orphan.read_text(encoding="utf-8"))
        assert orphan_data["enabled"] is False

        # В config.yaml ровно один активный профиль, а delivery.max_telegram_cards сохранился
        settings = load_runtime_settings(config_path=cfg_p, base_dir=tmp_path)
        assert [p.id for p in settings.config.profiles] == ["ai_automator_python"]
        assert settings.config.delivery.max_telegram_cards == 7
    finally:
        srv.shutdown()
        srv.server_close()


def test_gui_autosave_before_run_safe_dom_and_special_chars_in_vacancy_actions(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # 1. Проверяем клиентский JS: автосохранение перед /api/run, чистка fulltext_queries, отсутствие unsafe onclick/innerHTML, node --check
    match = re.search(r"<script>([\s\S]*?)</script>", _HTML_PAGE)
    assert match is not None
    js_code = match.group(1)

    run_fn_match = re.search(r"async function runRadar\([\s\S]*?\n\}", js_code)
    assert run_fn_match is not None
    run_fn = run_fn_match.group(0)
    save_pos = run_fn.find("await saveSettings(false)")
    post_pos = run_fn.find('postJson("/api/run"')
    assert 0 <= save_pos < post_pos, "runRadar должен сначала сохранить форму через saveSettings(false), затем вызывать /api/run"
    assert "if (!saved || !saved.ok)" in run_fn

    # importResume безусловно обновляет fulltext_queries (не оставляя старые дефолты при пустом списке)
    assert '$("fulltext_queries").value = (p.search && Array.isArray(p.search.fulltext_queries)' in js_code

    # В renderVacancyCard / renderDeepAuditBlock нет innerHTML с интерполяцией и инлайн onclick
    for fn_name in ("renderVacancyCard", "renderDeepAuditBlock"):
        m_fn = re.search(rf"function {fn_name}\([\s\S]*?\n\}}\n", js_code)
        assert m_fn is not None
        fn_src = m_fn.group(0)
        assert "innerHTML" not in fn_src, f"Небезопасный innerHTML найден в {fn_name}"
        assert "onclick" not in fn_src.lower(), f"Инлайн onclick найден в {fn_name}"

    # Все onclick в статическом HTML — без шаблонных подстановок
    for attr in re.findall(r'onclick="([^"]*)"', _HTML_PAGE):
        assert "${" not in attr and "{{" not in attr

    node_bin = shutil.which("node")
    if node_bin:
        js_file = tmp_path / "gui_stabilization_check.js"
        js_file.write_text(js_code, encoding="utf-8")
        proc = subprocess.run([node_bin, "--check", str(js_file)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"SyntaxError в JS:\n{proc.stderr}"

    # 2. DeepAuditResponse устойчив к null-полям от LLM
    parsed_null = DeepAuditResponse.model_validate(
        {
            "verdict": "high_risk",
            "verdict_label": None,
            "reality_check": None,
            "red_flags": ["Нет фикса"],
            "honest_cover_letter": None,
        }
    )
    assert parsed_null.verdict == "high_risk"
    assert parsed_null.honest_cover_letter == ""
    assert parsed_null.reality_check == ""

    # 3. Кнопки вкладки 4 корректно работают со спецсимволами, кавычками и HTML-тегами (dry-run -> SQLite)
    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")
    save_gui_state(
        tmp_path,
        GuiFormState(
            api_key="AQ_special_test",
            profile_id="special_prof",
            profile_name="Python Automation",
            bio="Python, Pandas, Selenium.",
            min_score=60,
        ),
    )

    tricky_title = """Python "AI" & 'Automation' <script>alert(1)</script>"""
    tricky_company = """ООО "Рога & 'Копыта'" <img src=x>"""
    tricky_url = "https://hh.ru/vacancy/special_999"
    (tmp_path / "output").mkdir(parents=True, exist_ok=True)
    (tmp_path / "output" / "dry_run_vacancies.json").write_text(
        json.dumps(
            [
                {
                    "profile_id": "special_prof",
                    "source": "hh",
                    "external_id": "special_999",
                    "title": tricky_title,
                    "company": tricky_company,
                    "salary": "150 000 RUB",
                    "location": "Удалённо",
                    "url": tricky_url,
                    "score": 84,
                    "summary": "Автоматизация \"внутренних\" процессов 'Python'",
                    "description": "Стек: Python, Pandas, Selenium.",
                    "cover_letter": "Привет! \"Тест\" и 'кавычки'.",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    audit_stub = json.dumps(
        {
            "verdict": "clean",
            "verdict_label": "Надёжная",
            "reality_check": "Задача адекватна: 'Python' и \"автоматизация\".",
            "red_flags": [],
            "honest_fit": ["Опыт с Pandas подтверждён"],
            "questions_for_hr": ["Какой стек \"внутренних\" утилит?"],
            "honest_cover_letter": "Добрый день! Работаю с \"Pandas\" и 'Selenium' <ok>.",
        },
        ensure_ascii=False,
    )
    stub_router = LLMRouter(providers=[_StubProvider([audit_stub])], retry_sleep_scale=0.0)
    monkeypatch.setattr("job_radar.gui_setup.LLMRouter.from_config", lambda _cfg: stub_router)
    monkeypatch.setattr(
        "job_radar.llm.auditor._maybe_hydrate_description",
        lambda vac, _prof, settings=None: (str(vac.get("description") or ""), False),
    )

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        r_chk = requests.post(base + "/api/vacancies/deep-check", json={"url": tricky_url}, timeout=5)
        assert r_chk.status_code == 200 and r_chk.json()["ok"] is True
        vid = r_chk.json()["vacancy"]["id"]

        # Замена письма по ID (боевой режим SQLite) со спецсимволами
        new_letter = r_chk.json()["audit"]["honest_cover_letter"]
        r_let = requests.post(
            base + "/api/vacancies/apply-letter",
            json={"id": vid, "url": tricky_url, "cover_letter": new_letter},
            timeout=5,
        )
        assert r_let.status_code == 200 and r_let.json()["vacancy"]["cover_letter"] == new_letter

        # Бриф для Gemini
        r_gem = requests.post(base + "/api/vacancies/export-gemini", json={"id": vid}, timeout=5)
        assert r_gem.status_code == 200
        assert tricky_company in r_gem.json()["markdown"]
        assert r_gem.json()["filename"].endswith(".md")
        assert '"' not in r_gem.json()["filename"] and "<" not in r_gem.json()["filename"]

        # «Мимо» с причиной, содержащей кавычки
        tricky_reason = """Скрытые "звонки" и 'продажи'"""
        r_fb = requests.post(
            base + "/api/vacancies/feedback",
            json={"id": vid, "user_status": "irrelevant", "feedback_reason": tricky_reason, "mode": "db"},
            timeout=5,
        )
        assert r_fb.status_code == 200
        assert r_fb.json()["vacancy"]["feedback_reason"] == tricky_reason
    finally:
        srv.shutdown()
        srv.server_close()
