"""Тесты полировки Отклик v4.3.0: иконка окна, рукопожатие, SSL fallback, warmup и STT."""

from __future__ import annotations

import base64
import re
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

from desktop.browser_window import NativeWebViewController
from desktop.icon_gen import APP_ICON_SIZES, ensure_app_ico_file
from desktop.single_instance import RuntimeInfo, is_running_instance_outdated
from job_radar.updater import (
    SSL_OR_NETWORK_ERROR_MSG,
    _default_fetch_json,
    check_for_updates,
    clear_update_cache,
)
from job_radar.v4_intel.interview_simulator import generate_interview_question
from job_radar.v43_simulator_api import (
    SIMULATOR_ROUTES,
    handle_sim_question,
    handle_sim_transcribe,
    handle_v43_simulator_post,
)

_FORBIDDEN_DASHES_RE = re.compile(r"[\u2013\u2014]")
_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")


def _sample_vacancy() -> dict[str, Any]:
    return {
        "id": 101,
        "profile_id": "main",
        "title": "Python Backend Developer",
        "company": "СеверКод",
        "salary": "240 000 руб.",
        "description": "Разработка API на Python, FastAPI и PostgreSQL.",
    }


def _sample_profile(target_language: str = "ru") -> dict[str, Any]:
    return {
        "id": "main",
        "name": "Основной профиль",
        "role": "Python разработчик",
        "target_language": target_language,
        "skill_tiers": {
            "hands_on_experience": ["Python", "FastAPI", "PostgreSQL"],
            "ai_assisted_stack": ["Docker"],
            "hard_no_claims": ["Go"],
        },
        "real_cases": ["Собрал сервис обработки заявок на FastAPI и PostgreSQL."],
    }


def _make_fake_response(
    status_code: int,
    *,
    json_data: dict[str, Any] | None = None,
    chunks: list[bytes] | None = None,
    headers: dict[str, str] | None = None,
) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.raise_for_status.return_value = None
    if json_data is not None:
        resp.json.return_value = json_data
    if chunks is not None:
        resp.iter_content.return_value = iter(chunks)
    resp.close.return_value = None
    return resp


def test_ensure_app_ico_file_valid_header_and_sizes(tmp_path: Path) -> None:
    ico_path = ensure_app_ico_file(tmp_path)
    assert ico_path.is_file()
    raw = ico_path.read_bytes()
    assert raw[:4] == b"\x00\x00\x01\x00"
    reserved, icon_type, count = struct.unpack_from("<HHH", raw, 0)
    assert (reserved, icon_type, count) == (0, 1, len(APP_ICON_SIZES))

    parsed_sizes: list[tuple[int, int]] = []
    for idx in range(count):
        off = 6 + idx * 16
        bw, bh, _colors, _resv, planes, bpp, size, img_off = struct.unpack_from("<BBBBHHII", raw, off)
        assert planes == 1
        assert bpp == 32
        assert size > 0
        chunk = raw[img_off : img_off + size]
        assert len(chunk) == size
        assert chunk.startswith(b"\x89PNG\r\n\x1a\n")
        parsed_sizes.append((bw or 256, bh or 256))

    assert parsed_sizes == [(16, 16), (32, 32), (48, 48), (256, 256)]

    # Повторный вызов возвращает кэшированный файл без перезаписи
    mtime_before = ico_path.stat().st_mtime_ns
    ico_again = ensure_app_ico_file(tmp_path)
    assert ico_again == ico_path
    assert ico_path.stat().st_mtime_ns == mtime_before


def test_native_controller_passes_icon_and_subscribes_shown(tmp_path: Path) -> None:
    ico_path = ensure_app_ico_file(tmp_path)

    class _Slot:
        def __init__(self) -> None:
            self.handlers: list[Any] = []

        def __iadd__(self, fn: Any) -> _Slot:
            self.handlers.append(fn)
            return self

    shown_slot = _Slot()
    closing_slot = _Slot()
    captured_start: dict[str, Any] = {}

    class _FakeWin:
        def __init__(self) -> None:
            self.title = "Отклик"
            self.events = SimpleNamespace(closing=closing_slot, shown=shown_slot)

    class _FakeWv:
        settings: dict[str, Any] = {}

        def create_window(self, *_a: Any, **_kw: Any) -> _FakeWin:
            return _FakeWin()

        def start(self, func: Any = None, gui: str = "", debug: bool = False, icon: str | None = None) -> None:
            captured_start["gui"] = gui
            captured_start["debug"] = debug
            captured_start["icon"] = icon
            if callable(func):
                func()

    ctrl = NativeWebViewController(
        "http://127.0.0.1:18765",
        icon_path=ico_path,
        webview_module=_FakeWv(),
    )
    assert ctrl.run() is True
    assert captured_start["icon"] == str(ico_path)
    assert len(shown_slot.handlers) == 1


def test_version_handshake_detects_outdated_instance(tmp_path: Path) -> None:
    info = RuntimeInfo(pid=1234, port=18765, url="http://127.0.0.1:18765", started_at="2026-01-01T00:00:00Z")

    # Совпадают и версия, и хеш -> не устарел
    assert (
        is_running_instance_outdated(
            info,
            tmp_path,
            expected_version="4.3.0",
            expected_web_hash="abc123",
            fingerprint_fn=lambda _u: {"version": "4.3.0", "web_dist_hash": "abc123"},
        )
        is False
    )
    # Отличается версия -> устарел
    assert (
        is_running_instance_outdated(
            info,
            tmp_path,
            expected_version="4.3.0",
            expected_web_hash="abc123",
            fingerprint_fn=lambda _u: {"version": "4.2.0", "web_dist_hash": "abc123"},
        )
        is True
    )
    # Изменился хеш web_dist/index.html -> устарел
    assert (
        is_running_instance_outdated(
            info,
            tmp_path,
            expected_version="4.3.0",
            expected_web_hash="new_hash",
            fingerprint_fn=lambda _u: {"version": "4.3.0", "web_dist_hash": "old_hash"},
        )
        is True
    )


def test_updater_ssl_fallback_uses_system_store_never_verify_false(tmp_path: Path) -> None:
    clear_update_cache()
    calls: list[dict[str, Any]] = []
    payload_bytes = (
        b'{"tag_name": "v4.4.0", "html_url": "https://github.com/owl-builds/job-radar/releases/tag/v4.4.0", '
        b'"body": "Release", "assets": []}'
    )

    def _fake_get(self: Any, url: str, **kwargs: Any) -> Any:
        calls.append({"url": url, **kwargs})
        assert kwargs.get("verify") is not False
        if len(calls) == 1:
            raise requests.exceptions.SSLError("CERTIFICATE_VERIFY_FAILED: unable to get issuer certificate")
        return _make_fake_response(200, chunks=[payload_bytes])

    with patch.object(requests.Session, "get", _fake_get):
        data = _default_fetch_json(
            "https://api.github.com/repos/owl-builds/job-radar/releases/latest",
            {"User-Agent": "Otklik-Updater/4.3.0"},
            6.0,
        )

    assert data["tag_name"] == "v4.4.0"
    assert len(calls) == 2
    assert isinstance(calls[0]["verify"], str)  # certifi bundle path
    assert calls[1]["verify"] is True  # system store adapter, never verify=False


def test_updater_error_message_is_clean_russian(tmp_path: Path) -> None:
    clear_update_cache()

    def _ssl_fail(_url: str, _headers: dict[str, str], _timeout: float) -> dict[str, Any]:
        raise requests.exceptions.SSLError(
            "<urlopen error [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed (_ssl.c:1000)>"
        )

    st = check_for_updates(tmp_path, force=True, current_version="4.3.0", fetch_fn=_ssl_fail)
    assert st["ok"] is False
    assert st["error"] == SSL_OR_NETWORK_ERROR_MSG
    assert "<urlopen error" not in st["error"]
    assert "CERTIFICATE_VERIFY_FAILED" not in st["error"]
    assert "_ssl.c" not in st["error"]
    assert not _FORBIDDEN_DASHES_RE.search(st["error"])
    assert not _EMOJI_RE.search(st["error"])


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_interview_simulator_warmup_mode(lang: str) -> None:
    vac = _sample_vacancy()
    prof = _sample_profile(target_language=lang)
    history: list[str] = []
    seen: set[str] = set()
    for _ in range(4):
        res = generate_interview_question(vac, prof, mode="warmup", history=history)
        assert res["ok"] is True
        assert res["mode"] == "warmup"
        assert res["question_id"].startswith("q_warmup_")
        assert res["question_id"] not in seen
        assert not _FORBIDDEN_DASHES_RE.search(res["question"])
        assert not _EMOJI_RE.search(res["question"])
        seen.add(res["question_id"])
        history.append(res["question"])

    body, status = handle_sim_question(
        None,
        {"active_profile_id": "main", "profiles": [prof]},
        {"mode": "warmup", "vacancy": vac, "history": []},
    )
    assert status == 200
    assert body["mode"] == "warmup"


def test_transcribe_endpoint_groq_gemini_fallback_and_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "/api/v4/interview-sim/transcribe" in SIMULATOR_ROUTES
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    audio_b64 = base64.b64encode(b"fake-audio-bytes-123").decode("ascii")

    # 1. Без ключей -> 400 с понятным русским сообщением
    err_body, err_status = handle_sim_transcribe(
        {"audio_b64": audio_b64, "mime_type": "audio/webm", "language": "ru"},
        base_dir=tmp_path,
    )
    assert err_status == 400
    assert err_body["ok"] is False
    assert err_body["error"] == "Подключите ключ Gemini или Groq для распознавания голоса"

    # 2. Превышение лимита 8 МБ -> 400
    too_big = base64.b64encode(b"0" * (8 * 1024 * 1024 + 1)).decode("ascii")
    big_body, big_status = handle_sim_transcribe(
        {"audio_b64": too_big, "mime_type": "audio/webm"},
        base_dir=tmp_path,
    )
    assert big_status == 400
    assert "8 МБ" in big_body["error"]

    # 3. Ветка Groq (whisper-large-v3-turbo)
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_key")
    monkeypatch.setenv("GEMINI_API_KEY", "gm_test_key")

    def _fake_groq_ok(url: str, **kwargs: Any) -> MagicMock:
        assert "api.groq.com" in url
        assert kwargs["data"]["model"] == "whisper-large-v3-turbo"
        assert kwargs["data"]["language"] == "ru"
        return _make_fake_response(200, json_data={"text": "Привет, я работал с Python."})

    with patch("job_radar.v43_simulator_api.requests.post", side_effect=_fake_groq_ok):
        res_groq = handle_v43_simulator_post(
            "/api/v4/interview-sim/transcribe",
            {"audio_b64": audio_b64, "mime_type": "audio/webm;codecs=opus", "language": "ru"},
            base_dir=tmp_path,
        )
    assert res_groq is not None
    body_g, status_g = res_groq
    assert status_g == 200
    assert body_g == {"ok": True, "text": "Привет, я работал с Python.", "provider": "groq"}

    # 4. Ветка Gemini fallback при ошибке/429 от Groq
    seen_urls: list[str] = []

    def _fake_groq_429_then_gemini(url: str, **kwargs: Any) -> MagicMock:
        seen_urls.append(url)
        if "api.groq.com" in url:
            return _make_fake_response(429, json_data={"error": "rate limit"})
        assert "gemini-3.5-flash-lite" in url
        inline = kwargs["json"]["contents"][0]["parts"][1]["inlineData"]
        assert inline["mimeType"] == "audio/webm"
        assert inline["data"] == audio_b64
        return _make_fake_response(
            200,
            json_data={
                "candidates": [
                    {"content": {"parts": [{"text": "Расшифровка через Gemini."}]}}
                ]
            },
        )

    with patch("job_radar.v43_simulator_api.requests.post", side_effect=_fake_groq_429_then_gemini):
        body_fb, status_fb = handle_sim_transcribe(
            {"audio_b64": audio_b64, "mime_type": "audio/webm", "language": "ru"},
            base_dir=tmp_path,
        )
    assert status_fb == 200
    assert body_fb == {"ok": True, "text": "Расшифровка через Gemini.", "provider": "gemini"}
    assert len(seen_urls) == 2

    # 5. Только GEMINI_API_KEY (без GROQ_API_KEY)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with patch("job_radar.v43_simulator_api.requests.post", side_effect=_fake_groq_429_then_gemini):
        body_gm, status_gm = handle_sim_transcribe(
            {"audio_b64": audio_b64, "mime_type": "audio/webm", "language": "ru"},
            base_dir=tmp_path,
        )
    assert status_gm == 200
    assert body_gm["provider"] == "gemini"
