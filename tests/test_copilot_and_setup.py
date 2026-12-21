"""Тесты AI Copilot (импорт резюме) и интерактивного мастера подключения --setup."""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

import requests

from job_radar.config_schema import LLMProviderConfig, load_runtime_settings
from job_radar.gui_setup import (
    _HTML_PAGE,
    GuiFormState,
    create_setup_server,
    load_gui_state,
    save_gui_state,
)
from job_radar.llm.copilot import (
    analyze_resume_with_advice,
    extract_resume_bytes,
    generate_profile_from_resume,
    review_profile_with_ai,
)
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.setup_wizard import DEFAULT_GEMINI_MODEL, detect_local_tz_offset, run_setup_wizard


class _StubProvider(BaseLLMProvider):
    def __init__(self, responses: list[str]) -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model="stub", rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test")
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls.append((system_prompt, user_prompt))
        return LLMCallResult(raw_text=self._responses.pop(0), model="stub", provider="openai_compatible")


def test_resume_import_generates_valid_profile() -> None:
    router = LLMRouter(
        providers=[
            _StubProvider(
                [
                    json.dumps(
                        {
                            "id": "backend_python",
                            "name": "Backend Python",
                            "language": "ru",
                            "bio": "Опыт 4 года в Python и автоматизации",
                            "must_have": ["Python", "FastAPI"],
                            "nice_to_have": ["Docker"],
                            "deal_breakers": ["Java"],
                            "queries": ["Python разработчик"],
                            "tg_keywords": ["python", "fastapi"],
                            "stop_words_title": ["java"],
                            "min_salary": 180000,
                            "salary_currency": "RUB",
                            "remote_only": True,
                        }
                    )
                ]
            )
        ],
        retry_sleep_scale=0.0,
    )

    resume_txt = extract_resume_bytes(
        "cv.md",
        "Иван Иванов. Python разработчик, опыт 4 года, FastAPI, PostgreSQL, Docker, AI боты.".encode(),
    )
    prof, yaml_out = generate_profile_from_resume(router, resume_txt)
    assert prof.id == "backend_python"
    assert prof.search.min_salary == 180000
    assert "backend_python" in yaml_out


def test_setup_wizard_auto_detects_model_chat_id_and_tz(tmp_path: Path, monkeypatch: Any) -> None:
    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    # Мокаем Telegram API: getMe + getUpdates автоматически отдают chat_id = 777888
    def _fake_tg_get(token: str, method: str, timeout: int = 10) -> dict[str, Any]:
        if method == "getMe":
            return {"ok": True, "result": {"username": "my_radar_bot"}}
        return {
            "ok": True,
            "result": [
                {"update_id": 1, "message": {"chat": {"id": 777888, "username": "alice"}, "text": "/start"}}
            ],
        }

    sent_welcome = {"called": False}

    def _fake_post(url: str, json: dict[str, Any], timeout: int = 10) -> Any:
        sent_welcome["called"] = True
        return type("Resp", (), {"ok": True})()

    monkeypatch.setattr("job_radar.setup_wizard._tg_get", _fake_tg_get)
    monkeypatch.setattr("job_radar.setup_wizard.requests.post", _fake_post)

    answers = iter(
        [
            "1",                              # Gemini (модель НЕ спрашивается — ставится сама!)
            "AIza_fake_key_12345",            # GEMINI_API_KEY
            "123:fake_bot_token",             # TELEGRAM_BOT_TOKEN (Chat ID и TZ определяются сами!)
            "3",                              # режим 3: заполнить вручную
            "AI / Python Developer",          # роль
            "Python, боты и AI-пайплайны",    # bio
            "Python разработчик, AI инженер", # queries
            "Cursor, Claude",                 # fulltext
            "n",                              # не только удалёнка
            "Алматы, Астана",                 # allowed_office_cities
            "120000",                         # min_salary
        ]
    )

    rc = run_setup_wizard(tmp_path, input_fn=lambda _prompt: next(answers))
    assert rc == 0
    assert sent_welcome["called"] is True

    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert f"GEMINI_MODEL={DEFAULT_GEMINI_MODEL}" in env_text
    assert "TELEGRAM_CHAT_ID=777888" in env_text

    settings = load_runtime_settings(config_path=tmp_path / "config.yaml", base_dir=tmp_path)
    prof = settings.config.profiles[0]
    assert prof.name == "AI / Python Developer"
    assert prof.search.fulltext_queries == ["Cursor", "Claude"]
    assert prof.search.allowed_office_cities == ["Алматы", "Астана"]
    assert prof.search.min_salary == 120000


def test_gui_state_save_and_reload_roundtrip(tmp_path: Path) -> None:
    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    st = GuiFormState(
        provider_label="Google Gemini (бесплатно)",
        api_key="AQ_test_key_999",
        model=DEFAULT_GEMINI_MODEL,
        telegram_bot_token="111:bot_tok",
        telegram_chat_id="555444",
        tz_offset_hours=5,
        profile_id="demo_track",
        profile_name="IT / AI Automation",
        bio="Системный администратор и AI-автоматизатор.",
        queries=["Python разработчик", "Системный администратор"],
        fulltext_queries=["Cursor", "n8n"],
        stop_words_title=["1с", "java "],
        remote_only=False,
        allowed_office_cities=["Казань", "Алматы"],
        min_salary=100000,
        min_score=62,
    )

    env_p, cfg_p, prof_p = save_gui_state(tmp_path, st)
    assert env_p.exists() and cfg_p.exists() and prof_p.exists()

    reloaded = load_gui_state(tmp_path)
    assert reloaded.api_key == "AQ_test_key_999"
    assert reloaded.model == DEFAULT_GEMINI_MODEL
    assert reloaded.telegram_chat_id == "555444"
    assert reloaded.profile_id == "demo_track"
    assert reloaded.allowed_office_cities == ["Казань", "Алматы"]
    assert reloaded.min_salary == 100000
    assert reloaded.min_score == 62


def test_gui_http_server_get_and_save(tmp_path: Path) -> None:
    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        r_html = requests.get(base + "/", timeout=5)
        assert r_html.status_code == 200
        assert "Universal AI Job Radar" in r_html.text

        r_state = requests.get(base + "/api/state", timeout=5)
        assert r_state.status_code == 200
        st = r_state.json()["state"]
        st["api_key"] = "AQ_http_test"
        st["profile_id"] = "gui_test"
        st["queries"] = "Python разработчик, n8n"

        r_save = requests.post(base + "/api/save", json=st, timeout=5)
        assert r_save.status_code == 200 and r_save.json()["ok"] is True
        assert (tmp_path / ".env").exists()
        assert (tmp_path / "profiles" / "gui_test.local.yaml").exists()
    finally:
        srv.shutdown()
        srv.server_close()


def test_gui_html_and_js_syntax_and_dom_integrity(tmp_path: Path) -> None:
    match = re.search(r"<script>([\s\S]*?)</script>", _HTML_PAGE)
    assert match is not None, "В HTML-шаблоне отсутствует блок <script>"
    js_code = match.group(1)

    # Проверяем, что экранированные переводы строк не раскрыты Python в буквальные разрывы JS-строк
    assert 'join("\\n")' in js_code
    assert 'join("\n")' not in js_code

    # Все статические обращения $("id") в JS должны ссылаться на существующие id в HTML
    html_ids = set(re.findall(r'\bid="([^"]+)"', _HTML_PAGE))
    js_ids = set(re.findall(r'\$\("([^"]+)"\)', js_code))
    missing_ids = js_ids - html_ids
    assert not missing_ids, f"JS ссылается на несуществующие DOM id: {missing_ids}"

    # Все inline-обработчики onclick="fn(...)" должны быть определены в <script>
    onclick_fns = set(re.findall(r'onclick="([a-zA-Z_][a-zA-Z0-9_]*)\(', _HTML_PAGE))
    defined_fns = set(re.findall(r'(?:async\s+)?function\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(', js_code))
    missing_fns = onclick_fns - defined_fns
    assert not missing_fns, f"HTML onclick вызывает неопределённые JS-функции: {missing_fns}"

    # Отдельная кнопка #reviewBtn удалена, осталась единая кнопка #importResumeBtn и прогресс-бар
    assert 'id="reviewBtn"' not in _HTML_PAGE

    # Если установлен Node.js, проверяем полноценный синтаксис JS через `node --check`
    for required_id in (
        "custom_instructions",
        "importResumeBtn",
        "aiProgressBox",
        "autoAppliedWrap",
        "resumeRewritesWrap",
        "copyFullResumeBtn",
        "downloadFullResumeBtn",
        "aiRecommendationsPanel",
        "applyAllEditsBtn",
        "matchTgBtn",
        "expandTgBtn",
        "tgProgressBox",
        "tgDiscoverySummary",
        "t-vacs",
        "vacsBadge",
        "modeDbBtn",
        "modeDryBtn",
        "funnelBar",
        "vacMinScore",
        "vacSourceFilter",
        "vacSearchInput",
        "vacanciesList",
        "openOutputBtn",
    ):
        assert f'id="{required_id}"' in _HTML_PAGE, f"Отсутствует обязательный элемент id={required_id}"

    assert "scrollIntoView" in js_code

    node_bin = shutil.which("node")
    if node_bin:
        js_file = tmp_path / "gui_check.js"
        js_file.write_text(js_code, encoding="utf-8")
        proc = subprocess.run([node_bin, "--check", str(js_file)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"SyntaxError в клиентском JS:\n{proc.stderr}"


def test_gui_http_endpoints_state_models_tz_and_detect_chat(tmp_path: Path, monkeypatch: Any) -> None:
    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    tg_mode = {"has_updates": True}

    def _fake_tg_get(token: str, method: str, timeout: int = 10) -> dict[str, Any] | None:
        if token == "bad_token":
            return None
        if method == "getMe":
            return {"ok": True, "result": {"username": "test_radar_bot"}}
        if tg_mode["has_updates"]:
            return {
                "ok": True,
                "result": [
                    {"update_id": 10, "message": {"chat": {"id": 998877, "username": "tester"}, "text": "/start"}}
                ],
            }
        return {"ok": True, "result": []}

    sent_calls: list[dict[str, Any]] = []
    real_post = requests.post

    def _fake_post(url: str, *args: Any, **kwargs: Any) -> Any:
        if "api.telegram.org" in url:
            sent_calls.append({"url": url, "json": kwargs.get("json")})
            return type("Resp", (), {"ok": True, "status_code": 200})()
        return real_post(url, *args, **kwargs)

    monkeypatch.setattr("job_radar.gui_setup._tg_get", _fake_tg_get)
    monkeypatch.setattr("job_radar.gui_setup.requests.post", _fake_post)

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        expected_tz = detect_local_tz_offset()

        # 0. GET /: актуальный HTML, видимый model_preset, метка билда и no-cache заголовки
        r_html = requests.get(base + "/", timeout=5)
        assert r_html.status_code == 200
        assert r_html.headers.get("Cache-Control") == "no-store, no-cache, must-revalidate"
        assert r_html.headers.get("Pragma") == "no-cache"
        assert '<select id="model_preset"' in r_html.text
        assert "v2.12.0 · билд " in r_html.text
        assert "__BUILD_BADGE__" not in r_html.text
        assert "window.onerror" in r_html.text
        assert "DOMContentLoaded" in r_html.text

        # 1. GET /api/state: провайдеры, модели, дефолтная модель Gemini, локальный TZ, build_badge и no-cache
        r_state = requests.get(base + "/api/state", timeout=5)
        assert r_state.status_code == 200
        assert r_state.headers.get("Cache-Control") == "no-store, no-cache, must-revalidate"
        assert r_state.headers.get("Pragma") == "no-cache"
        payload = r_state.json()
        assert "Google Gemini (бесплатно)" in payload["providers"]
        assert "Google Gemini (бесплатно)" in payload["presets"]
        assert DEFAULT_GEMINI_MODEL in payload["models"]["Google Gemini (бесплатно)"]
        assert payload["state"]["provider_label"] == "Google Gemini (бесплатно)"
        assert payload["state"]["model"] == DEFAULT_GEMINI_MODEL
        assert payload["state"]["tz_offset_hours"] == expected_tz
        assert payload["default_tz_offset"] == expected_tz
        assert payload["build_badge"].startswith("v2.12.0 · билд ")
        assert payload["project_root"]
        assert len(payload["sources"]) == 10
        assert all(src_id != "superjob" for src_id, _ in payload["sources"])

        # 2. POST /api/detect-chat: пустой токен -> 400
        r_empty = requests.post(base + "/api/detect-chat", json={"token": ""}, timeout=5)
        assert r_empty.status_code == 400

        # 3. POST /api/detect-chat: успешное определение + тестовое сообщение
        r_ok = requests.post(base + "/api/detect-chat", json={"token": "123:good_token"}, timeout=5)
        assert r_ok.status_code == 200
        d_ok = r_ok.json()
        assert d_ok["chat_id"] == "998877"
        assert d_ok["test_sent"] is True
        assert len(sent_calls) == 1

        # 4. POST /api/detect-chat: нет /start -> понятная подсказка и ссылка на бота
        tg_mode["has_updates"] = False
        r_wait = requests.post(base + "/api/detect-chat", json={"token": "123:good_token"}, timeout=5)
        assert r_wait.status_code == 200
        d_wait = r_wait.json()
        assert d_wait["chat_id"] == ""
        assert d_wait["bot_url"] == "https://t.me/test_radar_bot"

        # 5. GET /api/logs: содержит записи об определении чата
        r_logs = requests.get(base + "/api/logs", timeout=5)
        assert r_logs.status_code == 200
        logs_joined = "\n".join(r_logs.json()["logs"])
        assert "998877" in logs_joined

        # 6. Несуществующий маршрут -> 404
        r_404 = requests.get(base + "/api/does-not-exist", timeout=5)
        assert r_404.status_code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_resume_analysis_passes_custom_instructions_and_parses_advice_and_edits() -> None:
    prov = _StubProvider(
        [
            json.dumps(
                {
                    "id": "ai_automation",
                    "name": "Python / AI Automation",
                    "language": "ru",
                    "bio": "4 года в Python, ботах и автоматизации без звонков.",
                    "must_have": ["Python", "n8n"],
                    "nice_to_have": ["Docker"],
                    "deal_breakers": ["холодные звонки", "1С"],
                    "custom_instructions": "Убрать звонки, продажи и 1С; приоритет — асинхронная удалёнка",
                    "queries": ["Python разработчик", "AI автоматизация"],
                    "fulltext_queries": ["FastAPI", "n8n", "LLM"],
                    "tg_keywords": ["python", "n8n"],
                    "stop_words_title": ["1с", "менеджер по продажам", "колл-центр"],
                    "min_salary": 150000,
                    "salary_currency": "RUB",
                    "remote_only": True,
                    "resume_advice": [
                        "Добавь измеримые метрики автоматизации (экономия часов в неделю).",
                        "Вынеси ссылки на 2-3 pet-проекта с LLM в верхнюю часть резюме.",
                    ],
                    "suggested_edits": [
                        {
                            "field": "title_exclude",
                            "label": "Стоп-слова в заголовке",
                            "mode": "append",
                            "value": "оператор call-центра, телемаркетолог",
                            "reason": "Отрежет вакансии со звонками до AI-скоринга",
                        },
                        {
                            "field": "min_score",
                            "label": "Мин. балл AI",
                            "mode": "replace",
                            "value": "68",
                            "reason": "Повысит точность отбора",
                        },
                    ],
                }
            )
        ]
    )
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    resume_txt = "Иван Иванов. Python разработчик, опыт 4 года, FastAPI, n8n, LLM-агенты, Telegram-боты, Docker."
    instr = "Убрать звонки, холодные продажи и 1С; приоритет — асинхронная удалёнка"

    res = analyze_resume_with_advice(router, resume_txt, language="ru", custom_instructions=instr)
    assert len(prov.calls) == 1
    assert instr in prov.calls[0][1]
    assert res.profile.custom_instructions == "Убрать звонки, продажи и 1С; приоритет — асинхронная удалёнка"
    assert res.profile.search.fulltext_queries == ["FastAPI", "n8n", "LLM"]
    assert len(res.resume_advice) == 2
    assert len(res.suggested_edits) == 2
    assert res.suggested_edits[0].field == "title_exclude"
    assert res.suggested_edits[0].mode == "append"
    assert res.suggested_edits[1].field == "min_score"
    assert res.suggested_edits[1].value == "68"


def test_copilot_graceful_fallback_on_partial_or_noisy_json() -> None:
    # 1. Неполный JSON при импорте резюме (без resume_advice и suggested_edits)
    prov1 = _StubProvider(
        [
            json.dumps(
                {
                    "id": "partial_prof",
                    "name": "Partial",
                    "bio": "Опыт Python",
                    "queries": ["Python"],
                }
            )
        ]
    )
    router1 = LLMRouter(providers=[prov1], retry_sleep_scale=0.0)
    res1 = analyze_resume_with_advice(
        router1,
        "Иван Иванов. Python разработчик, опыт 3 года, автоматизация процессов и скрипты.",
        custom_instructions="Без звонков",
    )
    assert res1.profile.custom_instructions == "Без звонков"
    assert res1.resume_advice == []
    assert res1.suggested_edits == []

    # 2. Шумный JSON в review_profile_with_ai (алиасы полей, списки в value, невалидные элементы)
    prov2 = _StubProvider(
        [
            json.dumps(
                {
                    "resume_advice": "Укажи конкретный стек и результаты в цифрах",
                    "suggested_edits": [
                        {"field": "unknown_field", "value": "ignored"},
                        {"field": "bio", "mode": "bad_mode", "value": "Обновлённое описание", "reason": "Чётче"},
                        {"field": "stop_words_title", "value": ["1с", "продажи"]},
                        {"field": "min_score", "value": "not-a-number"},
                        {"field": "fulltext_queries", "value": ""},
                        "broken_item",
                    ],
                }
            )
        ]
    )
    router2 = LLMRouter(providers=[prov2], retry_sleep_scale=0.0)
    rev = review_profile_with_ai(router2, {"bio": "Python dev", "custom_instructions": "Без звонков"})
    assert rev.resume_advice == ["Укажи конкретный стек и результаты в цифрах"]
    assert len(rev.suggested_edits) == 2
    assert rev.suggested_edits[0].field == "about"
    assert rev.suggested_edits[0].mode == "replace"
    assert rev.suggested_edits[0].label == "О себе"
    assert rev.suggested_edits[1].field == "title_exclude"
    assert rev.suggested_edits[1].mode == "append"
    assert rev.suggested_edits[1].value == "1с, продажи"


def test_gui_http_import_resume_ai_review_and_save_custom_instructions(
    tmp_path: Path, monkeypatch: Any
) -> None:
    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    stub_responses = [
        # 1. Ответ для /api/import-resume
        json.dumps(
            {
                "id": "resume_ai",
                "name": "Python AI",
                "language": "ru",
                "bio": "Python + LLM",
                "custom_instructions": "Без звонков и 1С",
                "queries": ["Python разработчик"],
                "fulltext_queries": ["FastAPI", "LLM"],
                "stop_words_title": ["1с", "звонки"],
                "resume_advice": ["Добавь цифры по проектам"],
                "suggested_edits": [
                    {
                        "field": "fulltext_queries",
                        "label": "Маркеры по описанию",
                        "mode": "append",
                        "value": "Cursor, Claude",
                        "reason": "Расширит выдачу AI-вакансий",
                    }
                ],
            }
        ),
        # 2. Ответ для /api/ai-review-profile
        json.dumps(
            {
                "resume_advice": ["Подсвети опыт асинхронной удалённой работы"],
                "suggested_edits": [
                    {
                        "field": "title_exclude",
                        "label": "Стоп-слова в заголовке",
                        "mode": "append",
                        "value": "колл-центр, продажи",
                        "reason": "Исключит телефонную поддержку",
                    }
                ],
            }
        ),
    ]
    stub_provider = _StubProvider(stub_responses)
    monkeypatch.setattr(
        "job_radar.gui_setup.LLMRouter.from_config",
        classmethod(lambda cls, _cfg: LLMRouter(providers=[stub_provider], retry_sleep_scale=0.0)),
    )

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"

        # 1. Сохраняем состояние с custom_instructions через /api/save и проверяем /api/state
        st = requests.get(base + "/api/state", timeout=5).json()["state"]
        st["api_key"] = "AQ_fake_key"
        st["profile_id"] = "gui_ci_test"
        st["custom_instructions"] = "Без звонков и 1С"
        r_save = requests.post(base + "/api/save", json=st, timeout=5)
        assert r_save.status_code == 200 and r_save.json()["ok"] is True

        st_reloaded = requests.get(base + "/api/state", timeout=5).json()["state"]
        assert st_reloaded["custom_instructions"] == "Без звонков и 1С"

        # 2. POST /api/import-resume с custom_instructions
        resume_bytes = (
            "Иван Иванов. Python разработчик, опыт 4 года, FastAPI, Docker, Telegram-боты, LLM, Cursor, Claude."
        ).encode()
        r_imp = requests.post(
            base + "/api/import-resume",
            json={
                "filename": "cv.txt",
                "content_b64": base64.b64encode(resume_bytes).decode("ascii"),
                "language": "ru",
                "custom_instructions": "Без звонков и 1С",
            },
            timeout=5,
        )
        assert r_imp.status_code == 200
        d_imp = r_imp.json()
        assert d_imp["profile"]["custom_instructions"] == "Без звонков и 1С"
        assert d_imp["profile"]["search"]["fulltext_queries"] == ["FastAPI", "LLM"]
        assert d_imp["resume_advice"] == ["Добавь цифры по проектам"]
        assert d_imp["suggested_edits"][0]["field"] == "fulltext_queries"

        # 3. POST /api/ai-review-profile без PDF
        r_rev = requests.post(
            base + "/api/ai-review-profile",
            json={
                "profile_name": "Python AI",
                "language": "ru",
                "bio": "Python + LLM",
                "queries": "Python разработчик",
                "fulltext_queries": "FastAPI, LLM",
                "stop_words_title": "1с",
                "custom_instructions": "Без звонков и 1С",
                "min_score": "60",
            },
            timeout=5,
        )
        assert r_rev.status_code == 200
        d_rev = r_rev.json()
        assert d_rev["resume_advice"] == ["Подсвети опыт асинхронной удалённой работы"]
        assert d_rev["suggested_edits"][0]["field"] == "title_exclude"
        assert d_rev["suggested_edits"][0]["mode"] == "append"
    finally:
        srv.shutdown()
        srv.server_close()


def test_copilot_autofills_empty_advice_and_uses_irrelevant_examples() -> None:
    prov = _StubProvider(
        [
            # 1-й вызов: разбор резюме вернул пустые resume_advice и suggested_edits
            json.dumps(
                {
                    "id": "auto_fill_prof",
                    "name": "Python AI",
                    "language": "ru",
                    "bio": "4 года в Python и автоматизации",
                    "queries": ["Python разработчик"],
                    "fulltext_queries": ["FastAPI"],
                    "stop_words_title": ["1с"],
                    "resume_advice": [],
                    "suggested_edits": [],
                }
            ),
            # 2-й вызов: автодобор через review_profile_with_ai
            json.dumps(
                {
                    "resume_advice": [
                        "Добавь цифры экономии времени от внедрённых скриптов.",
                        "Укажи ссылки на GitHub-проекты с AI-агентами.",
                    ],
                    "suggested_edits": [
                        {
                            "field": "title_exclude",
                            "label": "Стоп-слова в заголовке",
                            "mode": "append",
                            "value": "колл-центр, телемаркетинг",
                            "reason": "На основе помеченных вакансий МИМО",
                        }
                    ],
                }
            ),
        ]
    )
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    irrel = [
        {"title": "Менеджер на звонки", "company": "CallMax", "feedback_reason": "Звонки / продажи"},
    ]
    res = analyze_resume_with_advice(
        router,
        "Иван Иванов. Python разработчик, опыт 4 года, FastAPI, Docker, Telegram-боты, n8n.",
        custom_instructions="Без звонков",
        irrelevant_examples=irrel,
    )
    assert len(prov.calls) == 2
    assert "Менеджер на звонки" in prov.calls[1][1]
    assert "Звонки / продажи" in prov.calls[1][1]
    assert len(res.resume_advice) == 2
    assert len(res.suggested_edits) == 1
    assert res.suggested_edits[0].field == "title_exclude"


def test_gui_vacancies_api_dry_run_feedback_dialog_and_gemini_brief(tmp_path: Path) -> None:
    from job_radar.exporters.file_exporter import export_json

    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    # Сохраняем профиль с custom_instructions, чтобы они попали в бриф Gemini
    save_gui_state(
        tmp_path,
        GuiFormState(
            api_key="AQ_test",
            profile_id="main_track",
            profile_name="Python / AI Automation",
            bio="Опыт 5 лет в Python, Telegram-ботах и автоматизации процессов.",
            custom_instructions="Никаких звонков и холодных продаж",
            min_score=60,
        ),
    )

    # Пишем dry_run_vacancies.json через export_json (как делает pipeline при --dry-run)
    dry_path = export_json(
        [
            {
                "profile_id": "main_track",
                "source": "hh",
                "external_id": "dry_101",
                "title": "Python AI Engineer",
                "company": "NeuralOps",
                "salary": "180 000 – 220 000 RUB",
                "location": "Удалённо",
                "url": "https://hh.ru/vacancy/dry_101",
                "score": 89,
                "summary": "Автоматизация бизнес-процессов на Python и LLM",
                "pros": "Точный стек Python + LLM",
                "cons": "Нет Kubernetes в резюме",
                "red_flags": "",
                "ats_gaps": "Подсветить опыт с Docker и FastAPI",
                "contacts": "@hr_neural, hr@neuralops.dev",
                "cover_letter": "Привет! Автоматизирую процессы на Python и LLM, готов помочь с агентами.",
                "description": "Ищем Python AI Engineer для внутренних инструментов.",
            },
            {
                "profile_id": "main_track",
                "source": "telegram:jobs",
                "external_id": "dry_102",
                "title": "Специалист по обзвону клиентов",
                "company": "VoiceSales",
                "salary": "60 000 RUB",
                "location": "Удалённо",
                "url": "https://t.me/jobs/dry_102",
                "score": 42,
                "summary": "Холодные звонки по базе",
                "red_flags": "Звонки клиентам",
            },
        ],
        tmp_path / "output" / "dry_run_vacancies.json",
    )
    assert dry_path.exists()

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"

        # 1. БД пуста -> GET /api/vacancies автоматически подхватывает dry_run
        r1 = requests.get(base + "/api/vacancies", timeout=5)
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["mode"] == "dry_run"
        assert d1["has_dry_run"] is True
        assert d1["total"] == 2
        assert d1["new_matching_count"] == 1
        assert d1["items"][0]["title"] == "Python AI Engineer"

        # 2. Кликаем «Откликнулся» на dry_run карточке -> сохраняется в БД через upsert_vacancy_from_payload
        r_fb = requests.post(
            base + "/api/vacancies/feedback",
            json={
                "url": "https://hh.ru/vacancy/dry_101",
                "user_status": "applied",
                "vacancy": d1["items"][0],
                "mode": "dry_run",
            },
            timeout=5,
        )
        assert r_fb.status_code == 200
        d_fb = r_fb.json()
        assert d_fb["ok"] is True
        assert d_fb["vacancy"]["user_status"] == "applied"
        assert d_fb["vacancy"]["applied_at"]
        assert d_fb["counts"]["applied"] == 1

        # 3. Помечаем вторую вакансию как «Мимо» с причиной
        r_ir = requests.post(
            base + "/api/vacancies/feedback",
            json={
                "url": "https://t.me/jobs/dry_102",
                "user_status": "irrelevant",
                "feedback_reason": "Звонки / продажи",
                "mode": "dry_run",
            },
            timeout=5,
        )
        assert r_ir.status_code == 200
        assert r_ir.json()["vacancy"]["feedback_reason"] == "Звонки / продажи"

        # 4. Сохраняем диалог и заметки
        r_dlg = requests.post(
            base + "/api/vacancies/dialog",
            json={
                "url": "https://hh.ru/vacancy/dry_101",
                "dialog_log": "--- 15.12 15:00 ---\nHR: Приглашаем на техническое интервью.",
                "user_notes": "Уточнить формат оплаты и часовой пояс команды",
            },
            timeout=5,
        )
        assert r_dlg.status_code == 200
        assert "техническое интервью" in r_dlg.json()["vacancy"]["dialog_log"]

        # 5. Проверяем, что dry_run подмерживает статусы и диалоги из БД по URL
        r_dry = requests.get(base + "/api/vacancies?mode=dry_run", timeout=5)
        assert r_dry.status_code == 200
        dry_by_url = {x["url"]: x for x in r_dry.json()["items"]}
        assert dry_by_url["https://hh.ru/vacancy/dry_101"]["user_status"] == "applied"
        assert "техническое интервью" in dry_by_url["https://hh.ru/vacancy/dry_101"]["dialog_log"]
        assert dry_by_url["https://t.me/jobs/dry_102"]["user_status"] == "irrelevant"
        assert dry_by_url["https://t.me/jobs/dry_102"]["feedback_reason"] == "Звонки / продажи"

        # 6. Фильтр в режиме БД
        r_db = requests.get(base + "/api/vacancies?mode=db&user_status=applied&min_score=75", timeout=5)
        assert r_db.status_code == 200
        assert len(r_db.json()["items"]) == 1
        assert r_db.json()["items"][0]["title"] == "Python AI Engineer"

        # 7. Экспорт Markdown-брифа для Gemini
        r_gem = requests.post(
            base + "/api/vacancies/export-gemini",
            json={"url": "https://hh.ru/vacancy/dry_101"},
            timeout=5,
        )
        assert r_gem.status_code == 200
        gem = r_gem.json()
        assert gem["ok"] is True
        assert gem["filename"].endswith(".md")
        md = gem["markdown"]
        assert "Python / AI Automation" in md
        assert "Никаких звонков и холодных продаж" in md
        assert "Python AI Engineer" in md
        assert "@hr_neural" in md
        assert "Подсветить опыт с Docker и FastAPI" in md
        assert "Автоматизирую процессы на Python и LLM" in md
        assert "Уточнить формат оплаты" in md
        assert "Приглашаем на техническое интервью" in md
        assert "Инструкция для Gemini" in md
    finally:
        srv.shutdown()
        srv.server_close()


def test_gui_tabs_launch_layout_and_default_matching_filter() -> None:
    # 1. Вкладка 3 переименована в «3. Запуск»
    assert '>3. Запуск</button>' in _HTML_PAGE
    assert '>3. Источники и каналы</button>' not in _HTML_PAGE

    # 2. Кнопки запуска и #logBox находятся внутри вкладки 3 (<section id="t-src">)
    m_src = re.search(r'<section id="t-src"[\s\S]*?</section>', _HTML_PAGE)
    assert m_src is not None
    src_html = m_src.group(0)
    assert 'id="dryBtn"' in src_html
    assert "Тест (5 подходящих, dry-run)" in src_html
    assert 'id="runBtn"' in src_html
    assert 'id="logBox"' in src_html

    # 3. В подвале осталась только панель #saveActionsBar, скрываемая на вкладке 4
    assert 'id="saveActionsBar"' in _HTML_PAGE
    assert 'saveBar.classList.toggle("hidden", b.dataset.t === "vacs")' in _HTML_PAGE

    # 4. Дефолтный фильтр на вкладке 4 — «Подходящие (>= min_score)», а «Показать все» в списке
    assert 'id="vacMinScoreMatchingOpt" value="matching" selected' in _HTML_PAGE
    assert "Показать все (вкл. отсеянные)" in _HTML_PAGE


def test_gui_deep_check_and_apply_letter_endpoints(tmp_path: Path, monkeypatch: Any) -> None:
    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    st = GuiFormState(
        api_key="AQ_audit_test",
        profile_id="audit_prof",
        profile_name="IT / Python Automation",
        bio="~3 года в ИТ-инфраструктуре, пишу Python-скрипты и Telegram-ботов.",
        custom_instructions="Без звонков и холодных продаж",
        min_score=65,
    )
    save_gui_state(tmp_path, st)

    output_dir = tmp_path / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    dry_items = [
        {
            "profile_id": "audit_prof",
            "source": "hh",
            "external_id": "sus_1",
            "title": "AI-архитектор до 300 000 ₽",
            "company": "Mystery Digital",
            "salary": "до 300 000 RUB",
            "location": "Удалённо",
            "url": "https://hh.ru/vacancy/sus_1",
            "score": 76,
            "is_match": True,
            "summary": "Обещают 300к за автоматизацию.",
            "description": "Короткое мутное описание без стека, но с оплатой до 300к.",
            "cover_letter": "Старое письмо с выдуманным опытом.",
        },
        {
            "profile_id": "audit_prof",
            "source": "hh",
            "external_id": "low_2",
            "title": "Java Senior",
            "company": "OldBank",
            "salary": "200 000 RUB",
            "location": "Офис",
            "url": "https://hh.ru/vacancy/low_2",
            "score": 20,
            "is_match": False,
            "summary": "Чужой стек.",
            "description": "Java Spring.",
            "cover_letter": "",
        },
    ]
    (output_dir / "dry_run_vacancies.json").write_text(
        json.dumps(dry_items, ensure_ascii=False),
        encoding="utf-8",
    )

    audit_stub_json = json.dumps(
        {
            "verdict": "high_risk",
            "verdict_label": "Высокий риск",
            "reality_check": "Высокая верхняя вилка при полном отсутствии технических требований — похоже на арбитраж или скрытые продажи.",
            "red_flags": ["Вилка «до 300 000 ₽» без фикса", "Нет описания реального стека"],
            "honest_fit": ["Опыт автоматизации на Python есть", "Коммерческий опыт с enterprise LLM не подтверждён"],
            "questions_for_hr": ["Какой гарантированный фикс на испытательном сроке?", "Кто технический руководитель проекта?"],
            "honest_cover_letter": "Заинтересовали задачи автоматизации. За плечами ~3 года в ИТ-инфраструктуре и практика с Python-скриптами и Telegram-ботами. Буду рад уточнить реальный стек и формат задач.",
        },
        ensure_ascii=False,
    )
    stub_router = LLMRouter(providers=[_StubProvider([audit_stub_json])], retry_sleep_scale=0.0)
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

        # 1. Фильтр min_score=matching отсеивает мусор (< 65) и показывает только 1 подходящую
        r_match = requests.get(base + "/api/vacancies?mode=dry_run&min_score=matching", timeout=5)
        assert r_match.status_code == 200
        d_match = r_match.json()
        assert len(d_match["items"]) == 1
        assert d_match["items"][0]["url"] == "https://hh.ru/vacancy/sus_1"
        assert d_match["matching_count"] == 1
        assert d_match["total"] == 2

        # 2. POST /api/vacancies/deep-check выполняет аудит и сохраняет deep_audit_json в БД
        r_chk = requests.post(
            base + "/api/vacancies/deep-check",
            json={"url": "https://hh.ru/vacancy/sus_1"},
            timeout=5,
        )
        assert r_chk.status_code == 200
        d_chk = r_chk.json()
        assert d_chk["ok"] is True
        assert d_chk["audit"]["verdict"] == "high_risk"
        assert d_chk["audit"]["verdict_label"] == "Высокий риск"
        assert d_chk["vacancy"]["id"] > 0
        assert "high_risk" in d_chk["vacancy"]["deep_audit_json"]

        # 3. При повторной загрузке dry_run сохранённый deep_audit_json подтягивается из БД
        r_reload = requests.get(base + "/api/vacancies?mode=dry_run&min_score=matching", timeout=5)
        assert r_reload.status_code == 200
        reloaded_item = r_reload.json()["items"][0]
        assert "Высокий риск" in reloaded_item["deep_audit_json"]

        # 4. POST /api/vacancies/apply-letter заменяет cover_letter в БД
        honest_letter = d_chk["audit"]["honest_cover_letter"]
        r_let = requests.post(
            base + "/api/vacancies/apply-letter",
            json={"url": "https://hh.ru/vacancy/sus_1", "cover_letter": honest_letter},
            timeout=5,
        )
        assert r_let.status_code == 200
        assert r_let.json()["vacancy"]["cover_letter"] == honest_letter

        # 5. Бриф для Gemini включает сохранённый глубокий аудит
        r_gem = requests.post(
            base + "/api/vacancies/export-gemini",
            json={"url": "https://hh.ru/vacancy/sus_1"},
            timeout=5,
        )
        assert r_gem.status_code == 200
        md = r_gem.json()["markdown"]
        assert "Глубокий аудит вакансии" in md
        assert "Высокий риск" in md
        assert "Вилка «до 300 000 ₽» без фикса" in md
        assert "Какой гарантированный фикс на испытательном сроке?" in md
    finally:
        srv.shutdown()
        srv.server_close()
