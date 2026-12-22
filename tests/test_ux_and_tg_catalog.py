"""Автотесты улучшенного UX: единая AI-кнопка, фоновый прогресс, resume_rewrites и каталог Telegram-каналов."""

from __future__ import annotations

import base64
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from job_radar.config_schema import FilterConfig, LLMProviderConfig, ProfileConfig, load_runtime_settings
from job_radar.gui_setup import (
    GuiFormState,
    create_setup_server,
    load_gui_state,
    save_gui_state,
)
from job_radar.llm.copilot import analyze_resume_with_advice
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.sources.tg_catalog import (
    TELEGRAM_CHANNEL_CATALOG,
    discover_channels_for_profile,
    verify_telegram_channels,
)


class _StubProvider(BaseLLMProvider):
    def __init__(self, responses: list[str]) -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model="stub", rpm_limit=0, max_retries=1)
        super().__init__(cfg, api_key="test")
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls.append((system_prompt, user_prompt))
        return LLMCallResult(raw_text=self._responses.pop(0), model="stub", provider="openai_compatible")


def _make_tg_preview_html(title: str, post_text: str = "Вакансия удалённо, зарплата 150 000 руб.") -> str:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    return f"""
    <html><head><meta property="og:title" content="{title}" /></head><body>
      <div class="tgme_channel_info_header_title">{title}</div>
      <div class="tgme_widget_message_wrap">
        <div class="tgme_widget_message" data-post="chan/1">
          <div class="tgme_widget_message_text">{post_text}</div>
          <time datetime="{now_iso}"></time>
        </div>
      </div>
    </body></html>
    """


class _FakeTgHttpClient:
    def __init__(self, live_titles: dict[str, str], empty_pages: set[str] | None = None) -> None:
        self.live_titles = {k.lower(): v for k, v in live_titles.items()}
        self.empty_pages = {k.lower() for k in (empty_pages or set())}
        self.requested: list[str] = []

    def get(self, url: str, timeout: int = 5, headers: dict[str, str] | None = None) -> Any:
        uname = url.rstrip("/").rsplit("/", 1)[-1].lower()
        self.requested.append(uname)
        if uname in self.live_titles:
            return type("Resp", (), {"status_code": 200, "text": _make_tg_preview_html(self.live_titles[uname])})()
        if uname in self.empty_pages:
            return type(
                "Resp",
                (),
                {"status_code": 200, "text": "<html><body><div class='tgme_page_extra'>Private</div></body></html>"},
            )()
        return type("Resp", (), {"status_code": 404, "text": "Not Found"})()


def _wait_task_done(base_url: str, endpoint: str, task_id: str, timeout_sec: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last_payload: dict[str, Any] = {}
    while time.monotonic() < deadline:
        r = requests.get(f"{base_url}{endpoint}?task_id={task_id}", timeout=5)
        assert r.status_code == 200
        last_payload = r.json()
        if last_payload.get("status") in ("done", "error"):
            return last_payload
        time.sleep(0.05)
    raise AssertionError(f"Фоновая задача {task_id} не завершилась вовремя: {last_payload}")


def test_copilot_auto_applied_resume_rewrites_improved_md_and_anti_hallucination() -> None:
    resume_src = (
        "Алексей. Формат работы: удалённо, самозанятость.\n"
        "Опыт: ~3 года в ИТ-инфраструктуре и автоматизации отчётности на Python (Pandas, OpenPyXL).\n"
        "Проекты: парсинг на Selenium и BeautifulSoup, Telegram-боты, утилиты PyInstaller, интеграции LLM.\n"
        "Ранее также поддерживал 1С и рабочие станции."
    )
    stub_json = json.dumps(
        {
            "id": "python_ai_auto",
            "name": "Python / AI Automation",
            "language": "ru",
            "bio": (
                "~3 года в ИТ-инфраструктуре и автоматизации отчётности на Python (Pandas, OpenPyXL) + "
                "проекты с Selenium, BeautifulSoup, Telegram-ботами, PyInstaller и LLM."
            ),
            "must_have": ["Python автоматизация", "LLM"],
            "nice_to_have": ["Telegram-боты"],
            "deal_breakers": ["1С", "звонки", "продажи"],
            "custom_instructions": "Без 1С, звонков, продаж и техподдержки",
            "queries": ["Python автоматизация", "AI автоматизатор", "Программист 1С"],
            "fulltext_queries": ["Pandas", "OpenPyXL", "Selenium", "PyInstaller", "LangChain", "Docker", "Python"],
            "tg_keywords": ["python", "llm", "1с", "telegram"],
            "stop_words_title": ["senior", "java"],
            "remote_only": True,
            "resume_rewrites": [
                {
                    "section": "О себе",
                    "why": "Сразу акцентирует автоматизацию на Python и LLM без лишней воды.",
                    "ready_text": (
                        "Специалист по автоматизации процессов на Python и LLM (~3 года в ИТ-инфраструктуре "
                        "и автоматизации отчётности). Сократил ручной труд на 45% и экономлю 18 часов в неделю "
                        "([уточнить: напр. экономия X ч/нед]). Портфолио: [ссылка на GitHub]."
                    ),
                    "target_form_field": "about",
                },
                {
                    "section": "Проект по парсингу и ботам",
                    "why": "Выносит ключевой стек автоматизации в верхнюю часть резюме.",
                    "ready_text": (
                        "Разработал парсеры на Selenium и BeautifulSoup, Telegram-ботов и локальные утилиты "
                        "на PyInstaller с интеграцией LLM. Результат: [уточнить: сколько задач автоматизировано]."
                    ),
                    "target_form_field": "",
                },
                {
                    "section": "Фейковый блок с Docker",
                    "why": "Галлюцинация стека — должна быть отсечена фильтром.",
                    "ready_text": "Разворачивал микросервисы в Docker и Kubernetes на FastAPI.",
                    "target_form_field": "",
                },
            ],
            "improved_resume_md": (
                "# Python / AI Automation\n\n"
                "## О себе\n"
                "~3 года в ИТ-инфраструктуре и автоматизации на Python (Pandas, OpenPyXL, Selenium, LLM). "
                "Ускорил подготовку отчётов в 4 раза ([уточнить: реальное время]).\n\n"
                "## Ссылки\n- GitHub: [ссылка на GitHub]\n"
            ),
            "suggested_edits": [
                {
                    "field": "title_exclude",
                    "label": "Стоп-слова в заголовке",
                    "mode": "append",
                    "value": "1с, звонки, продажи",
                    "reason": "Дубль уже применённых стоп-слов — должен исчезнуть",
                },
                {
                    "field": "min_score",
                    "label": "Мин. балл AI",
                    "mode": "replace",
                    "value": "68",
                    "reason": "Опционально повысит точность выдачи",
                },
            ],
        },
        ensure_ascii=False,
    )
    router = LLMRouter(providers=[_StubProvider([stub_json])], retry_sleep_scale=0.0)
    res = analyze_resume_with_advice(
        router,
        resume_src,
        language="ru",
        custom_instructions="Убрать 1С, звонки, продажи и техподдержку.",
    )

    # 1. auto_applied содержит отчёт об автоматически применённых фильтрах
    auto_joined = "\n".join(res.auto_applied).lower()
    assert "исключены запрещённые темы" in auto_joined
    assert "1с" in auto_joined and "звонки" in auto_joined and "продажи" in auto_joined
    assert "удалёнка" in auto_joined

    # 2. В resume_rewrites отсечён блок с выдуманным Docker/Kubernetes, а выдуманные цифры заменены на плейсхолдер
    assert len(res.resume_rewrites) == 2
    about_rw = res.resume_rewrites[0]
    assert about_rw.section == "О себе"
    assert about_rw.target_form_field == "about"
    assert "~3 года" in about_rw.ready_text
    assert "45%" not in about_rw.ready_text
    assert "18 часов" not in about_rw.ready_text
    assert "[уточнить:" in about_rw.ready_text
    assert "[ссылка на GitHub]" in about_rw.ready_text

    # 3. improved_resume_md очищен от выдуманных «в 4 раза» и сохраняет плейсхолдеры и реальные факты
    assert "# Python / AI Automation" in res.improved_resume_md
    assert "в 4 раза" not in res.improved_resume_md
    assert "[уточнить:" in res.improved_resume_md
    assert "[ссылка на GitHub]" in res.improved_resume_md
    assert "~3 года" in res.improved_resume_md

    # 4. Очевидные дублирующие стоп-слова из custom_instructions убраны из suggested_edits; осталась только опциональная правка min_score
    assert len(res.suggested_edits) == 1
    assert res.suggested_edits[0].field == "min_score"
    assert res.suggested_edits[0].value == "68"


def test_tg_catalog_discovers_channels_for_different_professions_and_filters_dead_llm_hallucinations() -> None:
    assert "finance_accounting" in TELEGRAM_CHANNEL_CATALOG
    assert "python_backend" in TELEGRAM_CHANNEL_CATALOG
    assert "marketing_smm_content" in TELEGRAM_CHANNEL_CATALOG

    # 1. Профиль Python / AI автоматизатора + LLM с одним живым и одним выдуманным каналом
    py_profile = ProfileConfig(
        id="py_ai",
        name="Python / AI Automation",
        bio="Автоматизация на Python, Telegram-боты, LLM-агенты, парсинг Selenium.",
        search=FilterConfig(queries=["Python автоматизация", "AI автоматизатор"]),
    )
    llm_py = LLMRouter(
        providers=[
            _StubProvider(
                [
                    json.dumps(
                        {
                            "categories": ["python_backend", "ai_ml_automation"],
                            "extra_channels": ["real_ai_niche_jobs", "fake_hallucinated_channel_999"],
                        }
                    )
                ]
            )
        ],
        retry_sleep_scale=0.0,
    )
    fake_http_py = _FakeTgHttpClient(
        live_titles={
            "job_python": "Python Jobs RU",
            "bot_jobs": "Bot & Automation Jobs",
            "ai_jobs": "AI & LLM Vacancies",
            "real_ai_niche_jobs": "Real AI Niche",
        },
        empty_pages={"pyjob"},
    )

    py_res = discover_channels_for_profile(
        py_profile,
        router=llm_py,
        expand=False,
        verify=True,
        http_client=fake_http_py,
    )
    assert "python_backend" in py_res["categories"]
    assert "ai_ml_automation" in py_res["categories"]
    assert set(py_res["channels"]) == {"job_python", "bot_jobs", "ai_jobs", "real_ai_niche_jobs"}
    assert "fake_hallucinated_channel_999" in py_res["rejected"]
    assert "pyjob" in py_res["rejected"]
    assert py_res["rejected_count"] >= 2
    verified_by_name = {v["username"]: v for v in py_res["verified"]}
    assert verified_by_name["job_python"]["title"] == "Python Jobs RU"
    assert verified_by_name["job_python"]["has_recent_posts"] is True

    # 2. Профиль Бухгалтера (не-IT профессия — никаких python-каналов!)
    buh_profile = ProfileConfig(
        id="buh_remote",
        name="Главный бухгалтер (удалённо)",
        bio="Ведение бухгалтерского и налогового учёта, РСБУ, первичка, зарплата и кадры, аудит.",
        search=FilterConfig(queries=["Бухгалтер удалённо", "Главный бухгалтер"]),
    )
    fake_http_buh = _FakeTgHttpClient(
        live_titles={
            "buh_jobs": "Вакансии для бухгалтеров",
            "fin_jobs": "Финансы и учёт — работа",
            "careerspace": "Careerspace Jobs",
            "job_python": "Python Jobs RU",
        }
    )
    buh_res = discover_channels_for_profile(
        buh_profile,
        router=None,
        expand=False,
        verify=True,
        http_client=fake_http_buh,
    )
    assert "finance_accounting" in buh_res["categories"]
    assert "buh_jobs" in buh_res["channels"]
    assert "fin_jobs" in buh_res["channels"]
    assert "job_python" not in buh_res["channels"]

    # 3. Режим расширения expand=True: не повторяет existing_channels и отсеивает фейки
    llm_expand = LLMRouter(
        providers=[
            _StubProvider(
                [
                    json.dumps(
                        {
                            "categories": ["python_backend"],
                            "extra_channels": [
                                "job_python",          # уже есть -> не дублируем
                                "new_live_rpa_jobs",   # живой -> должен добавиться
                                "dead_phantom_jobs",   # 404 -> отсеется
                            ],
                        }
                    )
                ]
            )
        ],
        retry_sleep_scale=0.0,
    )
    fake_http_exp = _FakeTgHttpClient(
        live_titles={
            "new_live_rpa_jobs": "RPA & Python Jobs",
            "python_jobs": "Python Jobs Extra",
        }
    )
    exp_res = discover_channels_for_profile(
        py_profile,
        router=llm_expand,
        existing_channels=["job_python", "bot_jobs"],
        expand=True,
        verify=True,
        http_client=fake_http_exp,
    )
    assert exp_res["mode"] == "expand"
    assert "job_python" not in exp_res["channels"]
    assert "new_live_rpa_jobs" in exp_res["channels"]
    assert "dead_phantom_jobs" in exp_res["rejected"]
    assert set(exp_res["all_channels"]) >= {"job_python", "bot_jobs", "new_live_rpa_jobs"}
    assert exp_res["added_count"] == len(exp_res["channels"])

    # 4. Прямая проверка verify_telegram_channels с нормализацией @ и ссылок t.me/s/
    direct = verify_telegram_channels(
        ["@job_python", "https://t.me/s/bot_jobs", "https://t.me/nonexistent_999"],
        http_client=fake_http_py,
        max_workers=2,
    )
    assert [x["username"] for x in direct] == ["job_python", "bot_jobs"]


def test_gui_single_button_background_ai_setup_progress_and_channels_api(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # 1. Проверяем собранный бандл v3.0: загрузка резюме и подбор Telegram-каналов
    web_dist = Path(__file__).resolve().parent.parent / "job_radar" / "web_dist"
    bundle_js = "\n".join(p.read_text(encoding="utf-8") for p in (web_dist / "assets").glob("*.js"))
    assert ("Файл резюме" in bundle_js) or ("Загрузите ваше резюме" in bundle_js)
    assert "/api/ai-setup/start" in bundle_js
    assert "/api/tg-channels/start" in bundle_js
    assert "Подобрать под профиль" in bundle_js
    assert "Расширить список" in bundle_js

    src_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    save_gui_state(
        tmp_path,
        GuiFormState(
            api_key="AQ_bg_test_key",
            profile_id="initial_track",
            profile_name="Initial Track",
            bio="Опыт автоматизации на Python и Pandas.",
            queries=["Python автоматизация"],
            fulltext_queries=["Pandas"],
            custom_instructions="Без звонков и 1С",
        ),
    )

    stub_responses = [
        # 1. Вызов LLM для /api/ai-setup/start с файлом резюме
        json.dumps(
            {
                "id": "ai_auto_track",
                "name": "Python / AI Automation",
                "language": "ru",
                "bio": "3 года автоматизации отчётности на Python (Pandas, Selenium, LLM).",
                "must_have": ["Python", "LLM"],
                "queries": ["Python автоматизация", "AI автоматизатор"],
                "fulltext_queries": ["Pandas", "Selenium", "LLM"],
                "tg_keywords": ["python", "llm", "selenium"],
                "stop_words_title": ["senior", "1с"],
                "remote_only": True,
                "resume_rewrites": [
                    {
                        "section": "О себе",
                        "why": "Чёткий фокус на автоматизации",
                        "ready_text": "Автоматизация бизнес-процессов на Python (Pandas, Selenium, LLM). [ссылка на GitHub]",
                        "target_form_field": "about",
                    }
                ],
                "improved_resume_md": "# Python / AI Automation\n\n## О себе\nPython, Pandas, Selenium, LLM. [ссылка на GitHub]\n",
                "suggested_edits": [
                    {
                        "field": "min_score",
                        "label": "Мин. балл AI",
                        "mode": "replace",
                        "value": "70",
                        "reason": "Более точный отбор",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        # 2. Вызов LLM для /api/ai-setup/start без файла резюме (докрутка текущей формы)
        json.dumps(
            {
                "resume_rewrites": [
                    {
                        "section": "Ключевые проекты",
                        "why": "Показывает практику автоматизации",
                        "ready_text": "Скрипты автоматизации на Python, Pandas, Selenium и LLM. Эффект: [уточнить: ч/нед].",
                        "target_form_field": "",
                    }
                ],
                "improved_resume_md": "# Обновлённое резюме\n\nPython, Pandas, Selenium, LLM.\n",
                "suggested_edits": [],
            },
            ensure_ascii=False,
        ),
    ]
    stub_provider = _StubProvider(stub_responses)
    monkeypatch.setattr(
        "job_radar.gui_setup.LLMRouter.from_config",
        classmethod(lambda cls, _cfg: LLMRouter(providers=[stub_provider], retry_sleep_scale=0.0)),
    )

    # Мокаем живой подбор TG-каналов внутри gui_setup, чтобы не ходить в сеть
    def _fake_discover(
        profile: Any,
        router: Any = None,
        existing_channels: list[str] | None = None,
        expand: bool = False,
        verify: bool = True,
        progress_cb: Any = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        if progress_cb:
            progress_cb(1, 2, "job_python", True)
            progress_cb(2, 2, "dead_fake", False)
        if expand:
            existing = list(existing_channels or [])
            new_ch = ["extra_live_py"]
            return {
                "mode": "expand",
                "channels": new_ch,
                "all_channels": existing + [c for c in new_ch if c not in existing],
                "verified": [{"username": "extra_live_py", "title": "Extra Python Jobs", "has_recent_posts": True}],
                "rejected": ["dead_fake"],
                "categories": ["python_backend"],
                "checked_count": 2,
                "rejected_count": 1,
                "added_count": 1,
            }
        return {
            "mode": "match",
            "channels": ["job_python", "ai_jobs"],
            "all_channels": ["job_python", "ai_jobs"],
            "verified": [
                {"username": "job_python", "title": "Python Jobs", "has_recent_posts": True},
                {"username": "ai_jobs", "title": "AI Jobs", "has_recent_posts": True},
            ],
            "rejected": ["dead_fake"],
            "categories": ["python_backend", "ai_ml_automation"],
            "checked_count": 3,
            "rejected_count": 1,
            "added_count": 2,
        }

    monkeypatch.setattr("job_radar.gui_setup.discover_channels_for_profile", _fake_discover)

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"

        # 2. Фоновая настройка с файлом резюме
        resume_bytes = (
            "Кандидат. 3 года автоматизации отчётности на Python, Pandas, Selenium, LLM. Удалённо."
        ).encode()
        r_start = requests.post(
            base + "/api/ai-setup/start",
            json={
                "filename": "cv.txt",
                "content_b64": base64.b64encode(resume_bytes).decode("ascii"),
                "language": "ru",
                "custom_instructions": "Без звонков и 1С",
            },
            timeout=5,
        )
        assert r_start.status_code == 200
        task_id = r_start.json()["task_id"]
        assert task_id

        done = _wait_task_done(base, "/api/ai-setup/status", task_id)
        assert done["status"] == "done", f"Ожидался status=done, получено: {done}"
        assert done["percent"] == 100
        assert len(done["steps"]) == 5
        assert all(s["state"] == "done" for s in done["steps"])

        res = done["result"]
        assert res["mode"] == "resume"
        assert res["profile"]["id"] == "ai_auto_track"
        assert res["telegram_channels"] == ["job_python", "ai_jobs"]
        assert len(res["resume_rewrites"]) == 1
        assert res["resume_rewrites"][0]["target_form_field"] == "about"
        assert "# Python / AI Automation" in res["improved_resume_md"]
        assert any("Telegram-каналов" in x for x in res["auto_applied"])

        # Автосохранение записало профиль и подобранные каналы в YAML
        reloaded = load_gui_state(tmp_path)
        assert reloaded.profile_id == "ai_auto_track"
        assert reloaded.telegram_channels == ["job_python", "ai_jobs"]
        settings = load_runtime_settings(config_path=tmp_path / "config.yaml", base_dir=tmp_path)
        assert settings.config.profiles[0].sources.telegram_channels == ["job_python", "ai_jobs"]

        # 3. Фоновая настройка БЕЗ файла резюме (анализ текущей формы)
        r_start2 = requests.post(
            base + "/api/ai-setup/start",
            json={
                "form": {
                    "profile_id": "ai_auto_track",
                    "profile_name": "Python / AI Automation",
                    "bio": "Python, Pandas, Selenium, LLM.",
                    "queries": "Python автоматизация, Программист 1С",
                    "fulltext_queries": "Pandas, Selenium, LLM",
                    "custom_instructions": "Без 1С и звонков",
                }
            },
            timeout=5,
        )
        assert r_start2.status_code == 200
        done2 = _wait_task_done(base, "/api/ai-setup/status", r_start2.json()["task_id"])
        assert done2["status"] == "done"
        assert done2["result"]["mode"] == "profile"
        assert "1с" in [w.lower() for w in done2["result"]["profile"]["search"]["stop_words_title"]]
        assert not any("1с" in q.lower() for q in done2["result"]["profile"]["search"]["queries"])
        assert len(done2["result"]["resume_rewrites"]) == 1

        # 4. Фоновый подбор и расширение Telegram-каналов (/api/tg-channels/start -> status)
        r_tg_exp = requests.post(
            base + "/api/tg-channels/start",
            json={
                "mode": "expand",
                "form": {
                    "profile_id": "ai_auto_track",
                    "profile_name": "Python / AI Automation",
                    "bio": "Python, Pandas, LLM.",
                    "telegram_channels": "job_python, ai_jobs",
                },
            },
            timeout=5,
        )
        assert r_tg_exp.status_code == 200
        tg_done = _wait_task_done(base, "/api/tg-channels/status", r_tg_exp.json()["task_id"])
        assert tg_done["status"] == "done"
        assert tg_done["percent"] == 100
        assert tg_done["result"]["telegram_channels"] == ["job_python", "ai_jobs", "extra_live_py"]
        assert tg_done["result"]["rejected_count"] == 1
        assert load_gui_state(tmp_path).telegram_channels == ["job_python", "ai_jobs", "extra_live_py"]

        # 5. Несуществующий task_id -> 404
        r_404 = requests.get(base + "/api/ai-setup/status?task_id=unknown_task", timeout=5)
        assert r_404.status_code == 404
    finally:
        srv.shutdown()
        srv.server_close()
