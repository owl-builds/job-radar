"""Комплексные тесты релиза v3/v4 - ребрендинг Отклик (Otklik), web_dist, новые API и Zero-Emoji."""

from __future__ import annotations

import re
import subprocess
import threading
from pathlib import Path
from typing import Any

import requests

from job_radar import __version__
from job_radar.exporters.telegram_notifier import build_unified_report_chunks
from job_radar.gui_setup import (
    GuiFormState,
    create_setup_server,
    load_gui_state,
    save_gui_state,
)
from job_radar.tg_poller_lock import MUTEX_NAME
from job_radar.tg_poller_manager import AUTOSTART_VALUE_NAME

ROOT = Path(__file__).resolve().parent.parent


def test_v3_rebranding_and_backend_backwards_compatibility() -> None:
    assert __version__ == "4.3.0"

    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "4.3.0"' in pyproject
    assert "Отклик" in pyproject and "Otklik" in pyproject

    start_bat = (ROOT / "start_setup.bat").read_text(encoding="utf-8")
    run_bat = (ROOT / "run_radar.bat").read_text(encoding="utf-8")
    assert "Otklik v4.3.0" in start_bat
    assert "Otklik v4.3.0" in run_bat

    # Обратная совместимость критических системных имён
    assert (ROOT / "job_radar").is_dir()
    assert MUTEX_NAME == r"Local\UniversalJobRadarTgPoller"
    assert AUTOSTART_VALUE_NAME == "UniversalJobRadarTgPoller"

    # Легаси-монолит job_radar/web/ выведен из эксплуатации, собранный web_dist на месте
    assert not (ROOT / "job_radar" / "web").exists()
    web_dist = ROOT / "job_radar" / "web_dist"
    assert (web_dist / "index.html").is_file()
    assert list((web_dist / "assets").glob("*.js"))
    assert list((web_dist / "assets").glob("*.css"))

    # Новая шапка Telegram-отчёта
    chunks = build_unified_report_chunks(
        vacancies=[
            {
                "title": "Python Automation Engineer",
                "company": "Acme Tech",
                "salary": "140 000 RUB",
                "location": "Удалённо",
                "score": 88,
                "url": "https://hh.ru/vacancy/777",
            }
        ],
        profile_names=["Python / AI"],
        total_collected=20,
        total_scored=8,
        total_matched=1,
        run_mode="scheduled",
        run_time_str="12:00",
    )
    assert len(chunks) == 1
    assert "Отклик · новые вакансии" in chunks[0]["html"]


def test_web_dist_static_mime_types_spa_fallback_and_security(tmp_path: Path) -> None:
    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # 1. Корень и SPA-маршруты возвращают index.html с <title>Отклик</title>
        for route in ("/", "/inbox", "/applications", "/settings"):
            r = requests.get(f"{base}{route}", timeout=5)
            assert r.status_code == 200, f"SPA route failed: {route}"
            assert "text/html" in (r.headers.get("Content-Type") or "")
            assert "<title>Отклик</title>" in r.text

        # 2. Ассеты из web_dist/assets отдаются с корректными MIME-типами
        web_dist = ROOT / "job_radar" / "web_dist"
        js_name = next((web_dist / "assets").glob("*.js")).name
        css_name = next((web_dist / "assets").glob("*.css")).name

        r_js = requests.get(f"{base}/assets/{js_name}", timeout=5)
        assert r_js.status_code == 200
        assert "application/javascript" in (r_js.headers.get("Content-Type") or "")

        r_css = requests.get(f"{base}/assets/{css_name}", timeout=5)
        assert r_css.status_code == 200
        assert "text/css" in (r_css.headers.get("Content-Type") or "")

        # 3. Несуществующий API и отсутствующий статический файл -> 404
        assert requests.get(f"{base}/api/nonexistent-endpoint", timeout=5).status_code == 404
        assert requests.get(f"{base}/assets/missing_bundle.js", timeout=5).status_code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_v3_new_endpoints_unblacklist_scheduler_and_telegram_test(
    tmp_path: Path, monkeypatch: Any
) -> None:
    src_cfg = ROOT / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    save_gui_state(
        tmp_path,
        GuiFormState(
            api_key="test_key",
            profile_id="otklik_prof",
            profile_name="Python Automation",
            bio="Python, SQLite, автоматизация.",
            company_blacklist=["BadCorp", "SpamLLC"],
        ),
    )

    sent_tg: list[dict[str, Any]] = []
    real_post = requests.post

    def _fake_post(url: str, *args: Any, **kwargs: Any) -> Any:
        if "api.telegram.org" in url:
            sent_tg.append({"url": url, "json": kwargs.get("json")})
            return type("Resp", (), {"ok": True, "status_code": 200})()
        return real_post(url, *args, **kwargs)

    monkeypatch.setattr("job_radar.gui_setup.requests.post", _fake_post)

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # 1. POST /api/companies/unblacklist удаляет компанию из ЧС профиля
        r_unbl = requests.post(
            f"{base}/api/companies/unblacklist",
            json={"profile_id": "otklik_prof", "company": "BadCorp"},
            timeout=5,
        )
        assert r_unbl.status_code == 200
        d_unbl = r_unbl.json()
        assert d_unbl["ok"] is True
        assert "badcorp" not in [x.lower() for x in d_unbl["company_blacklist"]]
        assert "spamllc" in [x.lower() for x in d_unbl["company_blacklist"]]
        st_after = load_gui_state(tmp_path, profile_id="otklik_prof")
        assert [x.lower() for x in st_after.company_blacklist] == ["spamllc"]

        # 2. GET /api/scheduler/status возвращает корректный JSON-статус
        r_sch = requests.get(f"{base}/api/scheduler/status", timeout=5)
        assert r_sch.status_code == 200
        d_sch = r_sch.json()
        assert d_sch["ok"] is True
        assert "configured" in d_sch

        # 3. POST /api/telegram/test отправляет брендированное тестовое сообщение Отклик
        r_tg = requests.post(
            f"{base}/api/telegram/test",
            json={"token": "123:test", "chat_id": "555666"},
            timeout=5,
        )
        assert r_tg.status_code == 200
        assert r_tg.json()["ok"] is True
        assert len(sent_tg) == 1
        assert f"Отклик v{__version__}" in str(sent_tg[0]["json"]["text"])
    finally:
        srv.shutdown()
        srv.server_close()


def test_strict_zero_emoji_policy_and_v2_cut_list_in_frontend() -> None:
    emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
    frontend_dir = ROOT / "frontend"
    files = [
        frontend_dir / "index.html",
        *list((frontend_dir / "src").rglob("*.tsx")),
        *list((frontend_dir / "src").rglob("*.ts")),
    ]
    assert len(files) >= 10

    all_text = ""
    for fpath in files:
        content = fpath.read_text(encoding="utf-8")
        all_text += "\n" + content
        # Исключаем санитайзерный regex \u{1F300}-\u{1FAFF} (он в ASCII, не буквальный символ)
        match = emoji_re.search(content)
        assert match is None, f"Найден запрещённый эмодзи {match.group(0)!r} в {fpath.relative_to(ROOT)}"

    # Проверяем, что вырезаны артефакты v2, специфичные IT-заглушки и дубль кнопки сохранения профиля
    for forbidden in (
        "Простой режим",
        "Расширенный режим",
        "Диалог с HR",
        "miniFunnelStrip",
        "uiModeSimpleBtn",
        "⌘K",
        "Здоров",
        "Собираю в связке с ИИ-агентами",
        "Исключить звонки и работу с камерой",
        "Лимит ИИ за запуск",
        "Сохранить профиль",
    ):
        assert forbidden not in all_text, f"В новом UI остался запрещённый элемент: {forbidden}"

    # Проверяем пошаговую строчную структуру вкладки «Мой профиль», естественные вкладки вакансии и автосохранение
    for required in (
        "Мой профиль",
        "Предпочтения ИИ",
        "Автопилот и площадки",
        "Ключи и Telegram",
        "Автосохранение включено",
        "Шаг 1. Резюме и визитка",
        "Шаг 2. Критерии подбора",
        "Шаг 3. Опыт для писем и тонкая настройка",
        "Кратко о вакансии",
        "Полное описание",
        "О работодателе",
        "Письмо отклика",
        "Пожелания для ИИ",
    ):
        assert required in all_text, f"Отсутствует обязательный элемент спокойного UI: {required}"

    # Проверяем отсутствие длинных и средних тире в исходниках UI (кроме regex-экранирования \u2013/\u2014)
    for fpath in files:
        content = fpath.read_text(encoding="utf-8")
        assert "\u2014" not in content, f"Найдено длинное тире в {fpath.relative_to(ROOT)}"
        assert "\u2013" not in content, f"Найдено среднее тире в {fpath.relative_to(ROOT)}"

    # Старые отклонённые компоненты удалены
    for removed in (
        frontend_dir / "src" / "components" / "layout" / "Topbar.tsx",
        frontend_dir / "src" / "components" / "layout" / "CommandPalette.tsx",
        frontend_dir / "src" / "components" / "inbox" / "CompanyInspectorDrawer.tsx",
    ):
        assert not removed.exists(), f"Устаревший компонент не удалён: {removed.name}"


def test_source_health_funnel_and_inbox_zero_metrics(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone

    from job_radar.db import VacancyDB

    src_cfg = ROOT / "config.example.yaml"
    (tmp_path / "config.example.yaml").write_text(src_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    save_gui_state(
        tmp_path,
        GuiFormState(
            api_key="test_key",
            profile_id="funnel_prof",
            profile_name="AI Automation",
            bio="Python, LLM, автоматизация.",
            min_score=65,
            enabled_sources={"hh": True, "telegram": True, "habr": False},
        ),
    )

    db = VacancyDB(tmp_path / "vacancies.db")
    old_iso = (datetime.now(timezone.utc) - timedelta(days=6)).isoformat()
    vid1 = db.upsert_vacancy(
        {
            "profile_id": "funnel_prof",
            "source": "hh",
            "external_id": "1",
            "title": "AI Engineer",
            "company": "Acme",
            "salary": "150 000 RUB",
            "location": "Удалённо",
            "url": "https://hh.ru/vacancy/1",
            "description": "desc",
            "score": 85,
        }
    )
    with db._connect() as conn:
        conn.execute(
            "UPDATE vacancies SET user_status = 'applied', applied_at = ? WHERE id = ?",
            (old_iso, vid1),
        )
    db.upsert_vacancy(
        {
            "profile_id": "funnel_prof",
            "source": "tg:@job_python",
            "external_id": "2",
            "title": "Python Dev",
            "company": "Beta",
            "location": "Удалённо",
            "url": "https://t.me/job_python/2",
            "description": "desc",
            "score": 50,
        }
    )
    db.upsert_vacancy(
        {
            "profile_id": "funnel_prof",
            "source": "tg:@remoteit",
            "external_id": "3",
            "title": "Auto Eng",
            "company": "Gamma",
            "location": "Удалённо",
            "url": "https://t.me/remoteit/3",
            "description": "desc",
            "score": 75,
        }
    )

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        r_state = requests.get(f"{base}/api/state?profile_id=funnel_prof", timeout=5)
        assert r_state.status_code == 200
        sh = {item["source"]: item for item in r_state.json()["source_health"]}
        assert sh["hh"]["collected"] == 1
        assert sh["hh"]["matched"] == 1
        assert sh["hh"]["applied"] == 1
        assert sh["telegram"]["collected"] == 2
        assert sh["telegram"]["matched"] == 1
        assert sh["telegram"]["applied"] == 0

        r_vac = requests.get(f"{base}/api/vacancies?profile_id=funnel_prof&user_status=new&min_score=65", timeout=5)
        assert r_vac.status_code == 200
        vdata = r_vac.json()
        assert vdata["borderline_count"] == 1
        assert vdata["awaiting_followup_count"] == 1
        assert "last_check_at" in vdata
    finally:
        srv.shutdown()
        srv.server_close()


def test_privacy_scanner_across_tracked_repo_files() -> None:
    proc = subprocess.run(
        ["git", "ls-files"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return

    leak_patterns = (
        re.compile(r"\+79\d{9}"),
        re.compile(r"[a-z0-9._%+-]+@(?:gmail\.com|yandex\.ru|mail\.ru)", re.IGNORECASE),
        re.compile(r"[cd]:\\users\\", re.IGNORECASE),
    )
    for rel in proc.stdout.splitlines():
        fpath = ROOT / rel
        if not fpath.is_file() or fpath.suffix.lower() not in (
            ".py",
            ".ts",
            ".tsx",
            ".css",
            ".html",
            ".yaml",
            ".yml",
            ".bat",
            ".toml",
        ):
            continue
        if rel.startswith("tests/"):
            continue
        text = fpath.read_text(encoding="utf-8", errors="ignore")
        for pat in leak_patterns:
            m = pat.search(text)
            assert m is None, f"Найдена утечка приватных данных '{m.group(0)}' в отслеживаемом файле {rel}"
