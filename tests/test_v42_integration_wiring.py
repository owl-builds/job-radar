"""Сквозные интеграционные тесты HTTP-маршрутов v4.2.0 через реальный сервер gui_setup + v4_api."""

from __future__ import annotations

import base64
import io
import json
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

from job_radar.db import VacancyDB
from job_radar.gui_setup import create_setup_server


def _http_json(url: str, method: str = "GET", payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=15) as resp:
        status = int(resp.status)
        body = json.loads(resp.read().decode("utf-8"))
        return status, body


def test_v42_full_http_wiring_and_settings_roundtrip(tmp_path: Path) -> None:
    """Проверяет все 10 маршрутов /api/v4/*, /api/settings, /api/state и вызов notify_collection_finished."""
    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    try:
        # 1. GET /api/settings и POST /api/settings с новыми полями v4.2
        st_code, st_init = _http_json(f"{base_url}/api/settings")
        assert st_code == 200
        assert st_init["ok"] is True
        assert st_init["gender_mode"] == "auto"
        assert st_init["target_market"] == "ru"
        assert st_init["notify_desktop"] is True
        assert st_init["notify_sound"] is False

        upd_code, upd_res = _http_json(
            f"{base_url}/api/settings",
            method="POST",
            payload={
                "profile_id": "ved_track",
                "profile_name": "Менеджер ВЭД",
                "bio": "Опыт работы в закупках и ВЭД 4 года. Ответственный и коммуникабельный специалист, занималась поставками из Китая, таможенным оформлением, инвойсами и логистикой.",
                "gender_mode": "female",
                "target_market": "ru",
                "target_language": "ru",
                "profession_domain": "business_ved",
                "notify_desktop": True,
                "notify_telegram": False,
                "notify_sound": True,
                "company_blacklist": ["ООО Рога и Копыта"],
            },
        )
        assert upd_code == 200
        assert upd_res["ok"] is True
        assert upd_res["gender_mode"] == "female"
        assert upd_res["profession_domain"] == "business_ved"
        assert upd_res["notify_sound"] is True
        assert "ООО Рога и Копыта" in upd_res["company_blacklist"]
        assert isinstance(upd_res["source_health"], list)
        hh_health = next(item for item in upd_res["source_health"] if item["source"] == "hh")
        assert "health_code" in hh_health
        assert "health_label" in hh_health
        assert "rejected_count" in hh_health

        # 2. POST /api/v4/market-preset (не-IT для РФ выключает IT-площадки и hh_kz)
        mp_code, mp_res = _http_json(
            f"{base_url}/api/v4/market-preset",
            method="POST",
            payload={
                "target_market": "ru",
                "target_language": "ru",
                "profession_domain": "business_ved",
                "profile_id": "ved_track",
            },
        )
        assert mp_code == 200
        assert mp_res["ok"] is True
        assert mp_res["enabled_sources"]["hh"] is True
        assert mp_res["enabled_sources"]["habr"] is False
        assert mp_res["enabled_sources"]["hh_kz"] is False
        assert mp_res["enabled_sources"]["arbeitnow"] is False

        # 3. POST /api/v4/company-blacklist (add + remove)
        bl_code, bl_res = _http_json(
            f"{base_url}/api/v4/company-blacklist",
            method="POST",
            payload={"action": "add", "company": "TestSpamCorp", "profile_id": "ved_track"},
        )
        assert bl_code == 200
        assert "TestSpamCorp" in bl_res["company_blacklist"]

        bl_rm_code, bl_rm_res = _http_json(
            f"{base_url}/api/v4/company-blacklist",
            method="POST",
            payload={"action": "remove", "company": "TestSpamCorp", "profile_id": "ved_track"},
        )
        assert bl_rm_code == 200
        assert "TestSpamCorp" not in bl_rm_res["company_blacklist"]

        # 4. Журнал отсева GET /api/v4/sources/rejections + возврат POST /api/v4/vacancies/{id}/restore
        db = VacancyDB(tmp_path / "vacancies.db")
        skipped_id = db.upsert_vacancy(
            {
                "profile_id": "ved_track",
                "source": "hh",
                "external_id": "kz_skip_1",
                "title": "Специалист ВЭД (Алматы)",
                "company": "Kaspi Trade",
                "url": "https://hh.kz/vacancy/999111",
                "salary": "450 000 KZT",
                "salary_currency": "KZT",
                "location": "Алматы",
                "description": "Поставки и импорт.",
                "status": "skipped",
                "score": 0,
                "summary": "Другая страна или валюта",
                "feedback_reason": "country_currency: Другая страна или валюта",
            }
        )
        rej_code, rej_res = _http_json(f"{base_url}/api/v4/sources/rejections?source=hh&profile_id=ved_track")
        assert rej_code == 200
        assert rej_res["ok"] is True
        assert rej_res["total_rejected"] >= 1
        assert any(it["id"] == skipped_id and it["reason_code"] == "country_currency" for it in rej_res["items"])

        # Проверяем, что source_health в /api/state тоже видит rejected_count >= 1
        _, state_after_skip = _http_json(f"{base_url}/api/state?profile_id=ved_track")
        hh_row = next(x for x in state_after_skip["source_health"] if x["source"] == "hh")
        assert hh_row["rejected_count"] >= 1
        assert hh_row["health_code"] == "no_matches"

        rest_code, rest_res = _http_json(
            f"{base_url}/api/v4/vacancies/{skipped_id}/restore",
            method="POST",
            payload={},
        )
        assert rest_code == 200
        assert rest_res == {"ok": True, "id": skipped_id}

        _, inbox_res = _http_json(f"{base_url}/api/vacancies?min_score=matching&profile_id=ved_track")
        assert any(v["id"] == skipped_id for v in inbox_res["items"])

        # 5. POST /api/v4/vacancies/manual-import (LinkedIn / внешняя вакансия)
        imp_code, imp_res = _http_json(
            f"{base_url}/api/v4/vacancies/manual-import",
            method="POST",
            payload={
                "title": "Import Logistics Manager",
                "company": "Global Supply",
                "url": "https://www.linkedin.com/jobs/view/123456789/",
                "raw_text": "We are hiring Import Logistics Manager with customs, invoices and China supply chain experience.",
                "profile_id": "ved_track",
            },
        )
        assert imp_code == 200
        assert imp_res["ok"] is True
        assert imp_res["vacancy_id"] > 0
        assert imp_res["score"] >= 60

        # 6. Все 5 маршрутов Resume Studio v2
        aud_code, aud_res = _http_json(
            f"{base_url}/api/v4/resume-studio/audit",
            method="POST",
            payload={"profile_id": "ved_track", "use_llm": False},
        )
        assert aud_code == 200
        assert aud_res["ok"] is True
        assert isinstance(aud_res["edits"], list)
        assert "base_resume_text" in aud_res

        asm_code, asm_res = _http_json(
            f"{base_url}/api/v4/resume-studio/assemble",
            method="POST",
            payload={
                "base_resume_text": aud_res["base_resume_text"],
                "accepted_edits": aud_res["edits"],
            },
        )
        assert asm_code == 200
        assert asm_res["ok"] is True
        assert len(asm_res["assembled_text"]) > 20

        docx_code, docx_res = _http_json(
            f"{base_url}/api/v4/resume-studio/export-docx",
            method="POST",
            payload={
                "resume_text": asm_res["assembled_text"],
                "full_name": "Анна Смирнова",
                "target_role": "Менеджер ВЭД",
            },
        )
        assert docx_code == 200
        assert docx_res["ok"] is True
        assert docx_res["filename"].endswith(".docx")
        raw_docx = base64.b64decode(docx_res["content_b64"])
        with zipfile.ZipFile(io.BytesIO(raw_docx), "r") as zf:
            assert "word/document.xml" in zf.namelist()

        scr_code, scr_res = _http_json(
            f"{base_url}/api/v4/resume-studio/build-from-scratch",
            method="POST",
            payload={
                "target_role": "Специалист по закупкам и ВЭД",
                "experience_notes": "Вела переговоры с поставщиками из Китая, проверяла инвойсы и коды ТН ВЭД.",
                "skills_text": "Инкотермс 2020, 1С, Excel, контракты ВЭД",
                "languages_text": "Английский B2, Китайский A2",
                "education_text": "Экономический факультет, 2021",
                "gender_mode": "female",
                "target_language": "ru",
                "use_llm": False,
            },
        )
        assert scr_code == 200
        assert scr_res["ok"] is True
        assert "Инкотермс" in scr_res["resume_text"]

        app_code, app_res = _http_json(
            f"{base_url}/api/v4/resume-studio/apply-profile",
            method="POST",
            payload={"resume_text": scr_res["resume_text"], "profile_id": "ved_track"},
        )
        assert app_code == 200
        assert app_res["ok"] is True

        # 7. Проверка вызова notify_collection_finished в /api/run
        with (
            patch(
                "job_radar.gui_setup.run_pipeline",
                return_value={"profiles": {"ved_track": {"matched": 3, "raw": 10}}},
            ),
            patch("desktop.notifications.notify_collection_finished") as mock_notify,
        ):
            run_code, _ = _http_json(
                f"{base_url}/api/run",
                method="POST",
                payload={"profile_id": "ved_track", "dry_run": False},
            )
            assert run_code == 200
            for _ in range(30):
                _, logs_state = _http_json(f"{base_url}/api/logs")
                if not logs_state["running"]:
                    break
                time.sleep(0.05)
            mock_notify.assert_called_once_with(
                new_matches_count=3,
                notify_desktop=True,
                play_sound=True,
            )
    finally:
        srv.shutdown()
        srv.server_close()
