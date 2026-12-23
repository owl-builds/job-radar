"""Сквозные интеграционные тесты маршрутов Отклик v4.3.0 через реальный HTTP-сервер."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from job_radar.db import VacancyDB
from job_radar.gui_setup import create_setup_server


def _http_request(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict[str, Any]]:
    req_headers = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            body = json.loads(raw) if raw else {}
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), resp_headers, body
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        body = json.loads(raw) if raw else {}
        resp_headers = {k.lower(): v for k, v in exc.headers.items()}
        return int(exc.code), resp_headers, body


def test_v43_all_routes_and_clipper_cors_wiring(tmp_path: Path) -> None:
    """Проверяет подключение всех 8 маршрутов Потоков 1-3 и строгий CORS для Клиппера."""
    db_path = tmp_path / "vacancies.db"
    db = VacancyDB(db_path)
    vac_id = db.upsert_vacancy(
        {
            "profile_id": "default",
            "source": "hh",
            "external_id": "v43-wiring-1",
            "title": "Python Backend Developer",
            "company": "TechFlow",
            "salary": "250 000 руб.",
            "location": "Удаленно",
            "url": "https://hh.ru/vacancy/999001",
            "description": "Нужен опыт с Python, FastAPI, PostgreSQL и Docker.",
            "score": 82,
        }
    )
    assert vac_id > 0

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    ext_origin = "chrome-extension://abcdefghijklmnop"
    evil_origin = "https://evil.example"

    try:
        # 1. Updates: status, dismiss, apply (на tmp_path без .git, мокаем GitHub API)
        with patch(
            "job_radar.updater._default_fetch_json",
            return_value={
                "tag_name": "v4.4.0",
                "html_url": "https://github.com/owl-builds/job-radar/releases/tag/v4.4.0",
                "body": "- Новые функции",
                "assets": [
                    {
                        "name": "Otklik-v4.4.0.zip",
                        "browser_download_url": "https://github.com/owl-builds/job-radar/releases/download/v4.4.0/Otklik-v4.4.0.zip",
                        "size": 102400,
                    }
                ],
            },
        ):
            st_code, _, st_body = _http_request(f"{base_url}/api/v4/updates/status?force=1")
            assert st_code == 200
            assert st_body["ok"] is True
            assert st_body["update_available"] is True
            assert st_body["latest_version"] == "4.4.0"

            dm_code, _, dm_body = _http_request(
                f"{base_url}/api/v4/updates/dismiss",
                method="POST",
                payload={"version": "4.4.0"},
            )
            assert dm_code == 200
            assert dm_body["ok"] is True
            assert dm_body["dismissed_version"] == "4.4.0"

            (tmp_path / ".git").mkdir(exist_ok=True)
            ap_code, _, ap_body = _http_request(
                f"{base_url}/api/v4/updates/apply",
                method="POST",
                payload={},
            )
            assert ap_code == 400
            assert ap_body["reason"] == "git_repo"
            assert ap_body["block_reason"] == "git_repo"

        # 2. Clipper CORS preflight (OPTIONS) - разрешён только extension/localhost
        opt_ok_code, opt_ok_hdrs, _ = _http_request(
            f"{base_url}/api/v4/clipper/analyze",
            method="OPTIONS",
            headers={"Origin": ext_origin},
        )
        assert opt_ok_code == 204
        assert opt_ok_hdrs.get("access-control-allow-origin") == ext_origin

        opt_bad_code, opt_bad_hdrs, _ = _http_request(
            f"{base_url}/api/v4/clipper/analyze",
            method="OPTIONS",
            headers={"Origin": evil_origin},
        )
        assert opt_bad_code == 403
        assert "access-control-allow-origin" not in opt_bad_hdrs

        # 3. Clipper ping + analyze (с безопасным CORS-заголовком и без стороннего Origin)
        ping_code, ping_hdrs, ping_body = _http_request(
            f"{base_url}/api/v4/clipper/ping",
            headers={"Origin": ext_origin},
        )
        assert ping_code == 200
        assert ping_body["ok"] is True
        assert ping_body["app"] == "Otklik"
        assert ping_hdrs.get("access-control-allow-origin") == ext_origin

        an_code, an_hdrs, an_body = _http_request(
            f"{base_url}/api/v4/clipper/analyze",
            method="POST",
            headers={"Origin": ext_origin},
            payload={
                "title": "Python Backend Developer",
                "company": "TechFlow",
                "url": "https://hh.ru/vacancy/999001?utm_source=test",
                "raw_text": "Python, FastAPI, PostgreSQL, Docker.",
                "generate_letter": True,
            },
        )
        assert an_code == 200
        assert an_body["ok"] is True
        assert an_body["vacancy_id"] == vac_id
        assert an_body["already_existed"] is True
        assert an_hdrs.get("access-control-allow-origin") == ext_origin

        evil_get_code, evil_get_hdrs, _ = _http_request(
            f"{base_url}/api/v4/clipper/ping",
            headers={"Origin": evil_origin},
        )
        assert evil_get_code == 200
        assert "access-control-allow-origin" not in evil_get_hdrs

        # 4. Interview Simulator + HR Reply (оффлайн fallback)
        q_code, _, q_body = _http_request(
            f"{base_url}/api/v4/interview-sim/question",
            method="POST",
            payload={"vacancy_id": vac_id, "mode": "hr", "history": []},
        )
        assert q_code == 200
        assert q_body["ok"] is True
        assert q_body["question"]

        ev_code, _, ev_body = _http_request(
            f"{base_url}/api/v4/interview-sim/evaluate",
            method="POST",
            payload={
                "vacancy_id": vac_id,
                "mode": "hr",
                "question": q_body["question"],
                "user_answer": "Разрабатывал API на FastAPI и PostgreSQL, ускорил обработку запросов на 30%.",
            },
        )
        assert ev_code == 200
        assert ev_body["ok"] is True
        assert 1 <= int(ev_body["score_10"]) <= 10

        hr_code, _, hr_body = _http_request(
            f"{base_url}/api/v4/hr-reply/suggest",
            method="POST",
            payload={
                "vacancy_id": vac_id,
                "hr_message": "Добрый день! Удобно ли созвониться завтра и обсудить условия?",
                "user_goal": "уточнить вилку до звонка",
            },
        )
        assert hr_code == 200
        assert hr_body["ok"] is True
        assert len(hr_body["replies"]) == 3
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=5)
