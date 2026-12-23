"""Оффлайн-тесты расширения Отклик Клиппер (MV3) и модуля job_radar.v43_clipper_api."""

from __future__ import annotations

import json
import re
import struct
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest

from job_radar import __version__
from job_radar.config_schema import (
    AppConfig,
    CandidateFactSheet,
    FilterConfig,
    LLMProviderConfig,
    ProfileConfig,
    ScoringConfig,
)
from job_radar.db import VacancyDB
from job_radar.gui_setup import create_setup_server_preferred_port
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult
from job_radar.llm.router import LLMRouter
from job_radar.v43_clipper_api import (
    CLIPPER_PORT_POOL,
    DEFAULT_CLIPPER_PORT,
    get_clipper_cors_headers,
    handle_clipper_analyze,
    handle_clipper_ping,
    handle_v43_clipper_get,
    handle_v43_clipper_options,
    handle_v43_clipper_post,
    is_allowed_clipper_origin,
    normalize_vacancy_url,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = REPO_ROOT / "extension"


class _SeqMockProvider(BaseLLMProvider):
    def __init__(self, responses: list[str]) -> None:
        cfg = LLMProviderConfig(
            provider="openai_compatible",
            model="mock-clipper",
            rpm_limit=0,
            max_retries=1,
        )
        super().__init__(cfg, api_key="test-key")
        self._responses = list(responses)
        self.calls = 0

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        _ = system_prompt
        idx = self.calls
        self.calls += 1
        raw = self._responses[idx] if idx < len(self._responses) else "{}"
        m_id = re.search(r"ITEM_ID:\s*([^\s-]+)", user_prompt)
        if m_id and "__ITEM_ID__" in raw:
            raw = raw.replace("__ITEM_ID__", m_id.group(1).strip())
        return LLMCallResult(
            raw_text=raw,
            provider="mock",
            model=self.config.model,
            input_tokens=40,
            output_tokens=60,
        )


def _read_png_dimensions(png_path: Path) -> tuple[int, int]:
    raw = png_path.read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n", f"Невалидный заголовок PNG: {png_path}"
    assert raw[12:16] == b"IHDR", f"Отсутствует чанк IHDR: {png_path}"
    width, height = struct.unpack(">II", raw[16:24])
    return int(width), int(height)


def _assert_no_long_dashes_deep(obj: Any) -> None:
    if isinstance(obj, str):
        assert "\u2014" not in obj, f"Найдено длинное тире в строке: {obj!r}"
        assert "\u2013" not in obj, f"Найдено среднее тире в строке: {obj!r}"
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _assert_no_long_dashes_deep(k)
            _assert_no_long_dashes_deep(v)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _assert_no_long_dashes_deep(item)


def test_extension_manifest_assets_and_hygiene() -> None:
    manifest_path = EXT_DIR / "manifest.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["manifest_version"] == 3
    assert set(manifest["permissions"]) == {"activeTab", "scripting", "storage"}
    assert set(manifest["host_permissions"]) == {
        "http://127.0.0.1/*",
        "http://localhost/*",
    }
    assert "content_scripts" not in manifest

    popup_file = EXT_DIR / manifest["action"]["default_popup"]
    assert popup_file.is_file()
    assert (EXT_DIR / "popup.css").is_file()
    assert (EXT_DIR / "popup.js").is_file()
    assert (EXT_DIR / "content.js").is_file()
    assert (EXT_DIR / "README_INSTALL.md").is_file()

    for size_key in ("16", "48", "128"):
        icon_rel = manifest["icons"][size_key]
        assert manifest["action"]["default_icon"][size_key] == icon_rel
        icon_path = EXT_DIR / icon_rel
        assert icon_path.is_file()
        w, h = _read_png_dimensions(icon_path)
        assert (w, h) == (int(size_key), int(size_key))

    content_js = (EXT_DIR / "content.js").read_text(encoding="utf-8")
    for site_marker in (
        "linkedin.com",
        "hh.ru",
        "career.habr.com",
        "rabota.ru",
        "zarplata.ru",
        "remotive.com",
        "remoteok.com",
    ):
        assert site_marker in content_js
    assert "fetch(" not in content_js
    assert "XMLHttpRequest" not in content_js

    for ext_file in EXT_DIR.rglob("*"):
        if ext_file.is_file() and ext_file.suffix in {".json", ".js", ".html", ".css", ".md"}:
            txt = ext_file.read_text(encoding="utf-8")
            assert "\u2014" not in txt, f"Длинное тире в {ext_file}"
            assert "\u2013" not in txt, f"Среднее тире в {ext_file}"


def test_clipper_cors_headers_strict() -> None:
    allowed = [
        "chrome-extension://abcdefghijklmnop",
        "moz-extension://12345-67890",
        "edge-extension://edge_ext_01",
        "http://127.0.0.1:18765",
        "http://127.0.0.1",
        "http://localhost:5173",
        "http://localhost",
    ]
    for origin in allowed:
        assert is_allowed_clipper_origin(origin) is True
        hdrs = get_clipper_cors_headers(origin)
        assert hdrs["Access-Control-Allow-Origin"] == origin
        assert hdrs["Access-Control-Allow-Origin"] != "*"
        assert "POST" in hdrs["Access-Control-Allow-Methods"]
        assert hdrs["Vary"] == "Origin"

    blocked = [
        "https://evil.com",
        "http://evil.com",
        "http://127.0.0.1.evil.com:18765",
        "https://localhost:18765",
        "http://localhost:99999",
        "chrome-extension://bad/path",
        "*",
        "null",
        "",
        None,
    ]
    for origin in blocked:
        assert is_allowed_clipper_origin(origin) is False
        assert get_clipper_cors_headers(origin) == {}


def test_normalize_vacancy_url_strips_tracking() -> None:
    raw = "https://hh.ru/vacancy/123456/?utm_source=tg&hhtmFrom=vacancy_search_list&keep=1#details"
    assert normalize_vacancy_url(raw) == "https://hh.ru/vacancy/123456?keep=1"
    li = "https://www.linkedin.com/jobs/view/?currentJobId=42&trk=public_jobs&refId=abc"
    assert normalize_vacancy_url(li) == "https://www.linkedin.com/jobs/view?currentJobId=42"


def test_handle_clipper_ping(tmp_path: Path) -> None:
    res_default = handle_clipper_ping()
    assert res_default["ok"] is True
    assert res_default["app"] == "Otklik"
    assert res_default["version"] == str(__version__)
    assert res_default["active_profile"] == "default"

    cfg = AppConfig(
        active_profile_id="anna_ved",
        profiles=[
            ProfileConfig(id="anna_ved", name="Анна ВЭД", enabled=True),
        ],
    )
    res_cfg = handle_clipper_ping(cfg)
    assert res_cfg["active_profile"] == "Анна ВЭД"
    assert res_cfg["active_profile_id"] == "anna_ved"

    http_res = handle_v43_clipper_get("/api/v4/clipper/ping", base_dir=tmp_path)
    assert http_res is not None
    body, code = http_res
    assert code == HTTPStatus.OK
    assert body["ok"] is True
    assert body["app"] == "Otklik"
    assert handle_v43_clipper_get("/api/v4/other", base_dir=tmp_path) is None


def test_handle_clipper_analyze_with_llm_guard_and_dedup(tmp_path: Path) -> None:
    db = VacancyDB(tmp_path / "vacancies.db")
    profile = ProfileConfig(
        id="anna_ved",
        name="Анна",
        gender_mode="female",
        target_language="ru",
        email="anna@example.com",
        search=FilterConfig(queries=["Менеджер ВЭД"]),
        scoring=ScoringConfig(min_score=50),
        facts=CandidateFactSheet(confirmed_skills=["ВЭД", "Китай", "инвойсы"]),
    )
    cfg = AppConfig(active_profile_id="anna_ved", profiles=[profile])

    phase1_json = json.dumps(
        {
            "items": [
                {
                    "item_id": "__ITEM_ID__",
                    "score": 84,
                    "summary": "Сильное совпадение по закупкам — работа с Китаем.",
                    "pros": "Опыт ВЭД; работа с Китаем; инвойсы",
                    "cons": "Не указан график – нужно уточнить",
                    "red_flags": "",
                }
            ]
        },
        ensure_ascii=False,
    )
    phase2_json = json.dumps(
        {
            "verdict": "clean",
            "verdict_label": "Чистая",
            "tldr": "Подходящая роль менеджера ВЭД — прямой работодатель.",
            "must_have_gaps": ["Уточнить график работы"],
            "nice_to_have_gaps": [],
            "score_breakdown": {
                "role_match": 22,
                "skills_match": 22,
                "format_match": 15,
                "salary_match": 12,
                "growth_match": 13,
            },
            "red_flags": ["График стоит уточнить на созвоне"],
            "honest_fit": ["Опыт ВЭД и работа с Китаем"],
            "honest_cover_letter": (
                "Здравствуйте!\n\n"
                "Я работал с поставщиками из Китая — я вёл инвойсы и контракты. "
                "Я готов подключиться к задачам.\n\n"
                "Email: anna@example.com"
            ),
            "ats_gaps": "",
        },
        ensure_ascii=False,
    )
    # Ответ для возможного прохода редактора letter_guard (возвращаем исправленный женский род)
    editor_json = json.dumps(
        {
            "edited_cover_letter": (
                "Здравствуйте!\n\n"
                "Я работала с поставщиками из Китая, вела инвойсы и контракты. "
                "Готова подключиться к задачам.\n\n"
                "Email: anna@example.com"
            ),
            "changes_made": ["Исправлен род на женский", "Убраны длинные тире"],
        },
        ensure_ascii=False,
    )
    provider = _SeqMockProvider([phase1_json, phase2_json, editor_json, editor_json])
    router = LLMRouter(providers=[provider])

    url = "https://hh.ru/vacancy/987654?utm_source=browser"
    payload = {
        "title": "Менеджер ВЭД",
        "company": "Азия Логистик",
        "url": url,
        "salary_text": "от 150 000 руб.",
        "raw_text": "Закупки в Китае, подготовка инвойсов, работа с таможней и логистикой.",
        "generate_letter": True,
    }

    res1 = handle_clipper_analyze(db, cfg, payload, llm_router=router)
    assert res1["ok"] is True
    assert res1["already_existed"] is False
    assert res1["vacancy_id"] > 0
    assert res1["title"] == "Менеджер ВЭД"
    assert res1["company"] == "Азия Логистик"
    assert 80 <= res1["score"] <= 100
    assert res1["verdict"] == "Отличное совпадение"
    assert isinstance(res1["pros"], list) and len(res1["pros"]) >= 1
    assert isinstance(res1["cons"], list) and len(res1["cons"]) >= 1
    assert res1["cover_letter"]
    assert "работала" in res1["cover_letter"].lower() or "готова" in res1["cover_letter"].lower()
    _assert_no_long_dashes_deep(res1)

    calls_after_first = provider.calls

    # Повторный клик по тому же URL (другой трекинг-хвост) не создаёт дубль и не зовёт LLM
    payload_dup = dict(payload)
    payload_dup["url"] = "https://hh.ru/vacancy/987654?hhtmFrom=vacancy_list"
    res2 = handle_clipper_analyze(db, cfg, payload_dup, llm_router=router)
    assert res2["ok"] is True
    assert res2["already_existed"] is True
    assert res2["vacancy_id"] == res1["vacancy_id"]
    assert provider.calls == calls_after_first
    assert len(db.get_all_vacancies(profile_id="anna_ved")) == 1
    _assert_no_long_dashes_deep(res2)


def test_handle_clipper_analyze_offline_english_and_dispatchers(tmp_path: Path) -> None:
    db = VacancyDB(tmp_path / "offline.db")
    profile_en = ProfileConfig(
        id="dev_en",
        name="Alex",
        target_language="en",
        email="alex@example.com",
        search=FilterConfig(queries=["Python Engineer"]),
        scoring=ScoringConfig(min_score=55),
        facts=CandidateFactSheet(confirmed_skills=["Python", "FastAPI", "PostgreSQL"]),
    )
    cfg = AppConfig(active_profile_id="dev_en", profiles=[profile_en])

    res_en = handle_clipper_analyze(
        db,
        cfg,
        {
            "title": "Python Engineer",
            "company": "Remote Labs",
            "url": "https://remotive.com/remote-jobs/software-dev/python-engineer-1",
            "salary_text": "$4000-$5000",
            "raw_text": "We need a Python Engineer with FastAPI and PostgreSQL experience.",
            "generate_letter": True,
        },
        llm_router=None,
    )
    assert res_en["ok"] is True
    assert res_en["already_existed"] is False
    assert "Hello!" in res_en["cover_letter"]
    assert "Python Engineer" in res_en["cover_letter"]
    assert "alex@example.com" in res_en["cover_letter"]
    _assert_no_long_dashes_deep(res_en)

    res_no_letter = handle_clipper_analyze(
        db,
        cfg,
        {
            "title": "Data Analyst",
            "company": "Acme",
            "url": "https://remoteok.com/remote-jobs/data-analyst-2",
            "raw_text": "SQL, Python, BI dashboards — remote full time.",
            "generate_letter": False,
        },
        llm_router=None,
    )
    assert res_no_letter["cover_letter"] == ""
    _assert_no_long_dashes_deep(res_no_letter)

    with pytest.raises(ValueError):
        handle_clipper_analyze(db, cfg, {"title": "", "raw_text": ""}, llm_router=None)

    # HTTP-диспетчеры
    opt_ok = handle_v43_clipper_options(
        "/api/v4/clipper/analyze",
        origin="chrome-extension://xyz123",
    )
    assert opt_ok is not None and opt_ok[1] == HTTPStatus.NO_CONTENT
    assert opt_ok[0]["Access-Control-Allow-Origin"] == "chrome-extension://xyz123"

    opt_bad = handle_v43_clipper_options(
        "/api/v4/clipper/analyze",
        origin="https://evil.com",
    )
    assert opt_bad is not None and opt_bad[1] == HTTPStatus.FORBIDDEN
    assert opt_bad[0] == {}

    logs: list[str] = []
    post_res = handle_v43_clipper_post(
        "/api/v4/clipper/analyze",
        {
            "title": "Python Engineer",
            "company": "Remote Labs",
            "url": "https://remotive.com/remote-jobs/software-dev/python-engineer-1",
            "raw_text": "Duplicate check",
        },
        base_dir=tmp_path,
        resolve_db_fn=lambda _p: (db, tmp_path / "offline.db"),
        resolve_profile_router_fn=lambda _p, _pid, require_llm=False: (profile_en, None, cfg),
        append_log=logs.append,
    )
    assert post_res is not None
    body, code = post_res
    assert code == HTTPStatus.OK
    assert body["already_existed"] is True
    assert len(logs) == 1


def test_clipper_default_port_pool_and_extension_autodiscovery() -> None:
    assert DEFAULT_CLIPPER_PORT == 18765
    assert CLIPPER_PORT_POOL == (18765, 18766, 18767, 18768, 18769)

    popup_js = (EXT_DIR / "popup.js").read_text(encoding="utf-8")
    popup_html = (EXT_DIR / "popup.html").read_text(encoding="utf-8")
    install_md = (EXT_DIR / "README_INSTALL.md").read_text(encoding="utf-8")

    assert 'const DEFAULT_URL = "http://127.0.0.1:18765"' in popup_js
    assert 'AUTO_DISCOVER_PORTS = [18765, 18766, 18767, 18768, 18769, 8765]' in popup_js
    assert 'res.data.app === "Otklik"' in popup_js
    assert "storageSet({ [STORAGE_KEY_URL]: found.url })" in popup_js
    assert "http://127.0.0.1:18765" in popup_html
    assert "http://127.0.0.1:18765" in install_md
    assert "http://127.0.0.1:8765" not in popup_js
    assert "http://127.0.0.1:8765" not in popup_html
    assert "http://127.0.0.1:8765" not in install_md


def test_create_setup_server_preferred_port_pool_and_fallback(tmp_path: Path) -> None:
    import socket

    s1 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s1.bind(("127.0.0.1", 0))
    s2.bind(("127.0.0.1", 0))
    p1 = int(s1.getsockname()[1])
    p2 = int(s2.getsockname()[1])
    try:
        s1.listen(1)
        # Первый порт занят -> выбираем второй из пула
        s2.close()
        srv_second = create_setup_server_preferred_port(tmp_path, preferred_port=None, port_pool=(p1, p2))
        try:
            assert int(srv_second.server_address[1]) == p2
        finally:
            srv_second.server_close()

        # Все порты пула заняты -> откат на свободный системный порт 0
        s2_busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s2_busy.bind(("127.0.0.1", p2))
            s2_busy.listen(1)
            srv_fallback = create_setup_server_preferred_port(tmp_path, preferred_port=None, port_pool=(p1, p2))
            try:
                chosen = int(srv_fallback.server_address[1])
                assert chosen not in (0, p1, p2)
            finally:
                srv_fallback.server_close()
        finally:
            s2_busy.close()
    finally:
        s1.close()
        s2.close()
