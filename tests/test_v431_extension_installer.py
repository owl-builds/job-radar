"""Оффлайн-тесты умного установщика расширения «Отклик Клиппер» v4.3.1 (строго на моках)."""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from job_radar import extension_installer as ext_inst
from job_radar.gui_setup import create_setup_server
from job_radar.v4_api import handle_v4_get, handle_v4_post


def _make_extension_dir(base_dir: Path) -> Path:
    ext_dir = base_dir / "extension"
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / "manifest.json").write_text(
        json.dumps(
            {
                "manifest_version": 3,
                "name": "Отклик Клиппер",
                "version": "4.3.1",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return ext_dir


def _http_json(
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
        with opener.open(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            body = json.loads(raw) if raw else {}
            return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, body
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        body = json.loads(raw) if raw else {}
        return int(exc.code), {k.lower(): v for k, v in exc.headers.items()}, body


def test_detect_chromium_browsers_and_default_sort(tmp_path: Path, monkeypatch: Any) -> None:
    _make_extension_dir(tmp_path)
    local_app = tmp_path / "LocalAppData"
    prog_files = tmp_path / "ProgramFiles"
    prog_files_x86 = tmp_path / "ProgramFilesX86"
    app_data = tmp_path / "AppData"

    chrome_exe = prog_files / "Google" / "Chrome" / "Application" / "chrome.exe"
    edge_exe = prog_files_x86 / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    brave_exe = local_app / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"
    for p in (chrome_exe, edge_exe, brave_exe):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"MZ")

    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("PROGRAMFILES", str(prog_files))
    monkeypatch.setenv("PROGRAMFILES(X86)", str(prog_files_x86))
    monkeypatch.setenv("APPDATA", str(app_data))

    # Edge указан браузером по умолчанию -> должен быть первым в списке
    with (
        patch.object(ext_inst, "_detect_default_browser_id", return_value="edge"),
        patch.object(ext_inst, "_query_app_path", return_value=None),
    ):
        browsers = ext_inst.detect_chromium_browsers(tmp_path)

    ids = [b["id"] for b in browsers]
    assert ids == ["edge", "chrome", "brave"]
    assert browsers[0]["is_default"] is True
    assert browsers[0]["extensions_url"] == "edge://extensions/"
    assert browsers[1]["is_default"] is False
    assert browsers[1]["extensions_url"] == "chrome://extensions/"
    assert browsers[2]["is_default"] is False
    assert browsers[2]["extensions_url"] == "brave://extensions/"
    for item in browsers:
        assert set(item.keys()) == {
            "id",
            "name",
            "exe_path",
            "extensions_url",
            "is_default",
            "is_installed",
        }


def test_detect_browser_via_app_paths_registry_mock(tmp_path: Path, monkeypatch: Any) -> None:
    _make_extension_dir(tmp_path)
    custom_yandex = tmp_path / "CustomYandex" / "browser.exe"
    custom_yandex.parent.mkdir(parents=True, exist_ok=True)
    custom_yandex.write_bytes(b"MZ")

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty_local"))
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "empty_pf"))
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "empty_pf86"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "empty_appdata"))

    def _fake_app_path(exe_name: str) -> Path | None:
        return custom_yandex if exe_name == "browser.exe" else None

    with (
        patch.object(ext_inst, "_detect_default_browser_id", return_value="yandex"),
        patch.object(ext_inst, "_query_app_path", side_effect=_fake_app_path),
    ):
        browsers = ext_inst.detect_chromium_browsers(tmp_path)

    assert len(browsers) == 1
    assert browsers[0]["id"] == "yandex"
    assert browsers[0]["name"] == "Яндекс.Браузер"
    assert browsers[0]["extensions_url"] == "browser://extensions/"
    assert browsers[0]["exe_path"] == str(custom_yandex)
    assert browsers[0]["is_default"] is True


def test_read_only_is_installed_preferences_checks(tmp_path: Path) -> None:
    ext_dir = _make_extension_dir(tmp_path)
    ud = tmp_path / "UserData"

    # 1. Совпадение по пути в Default/Preferences
    default_prefs = ud / "Default" / "Preferences"
    default_prefs.parent.mkdir(parents=True, exist_ok=True)
    raw_default = json.dumps(
        {
            "extensions": {
                "settings": {
                    "abc": {
                        "path": str(ext_dir),
                        "state": 1,
                    }
                }
            }
        },
        ensure_ascii=False,
    )
    default_prefs.write_text(raw_default, encoding="utf-8")
    mtime_before = default_prefs.stat().st_mtime_ns
    assert ext_inst._check_extension_installed_in_dirs([ud], ext_dir) is True
    assert default_prefs.read_text(encoding="utf-8") == raw_default
    assert default_prefs.stat().st_mtime_ns == mtime_before

    # 2. Отключённое расширение (state == 0) не считается установленным
    default_prefs.write_text(
        json.dumps({"extensions": {"settings": {"abc": {"path": str(ext_dir), "state": 0}}}}),
        encoding="utf-8",
    )
    assert ext_inst._check_extension_installed_in_dirs([ud], ext_dir) is False

    # 3. Совпадение по имени «Отклик Клиппер» в Profile 2/Preferences
    prof2_prefs = ud / "Profile 2" / "Preferences"
    prof2_prefs.parent.mkdir(parents=True, exist_ok=True)
    prof2_prefs.write_text(
        json.dumps(
            {
                "extensions": {
                    "settings": {
                        "xyz": {
                            "manifest": {"name": "Отклик Клиппер"},
                            "state": 1,
                        }
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert ext_inst._check_extension_installed_in_dirs([ud], ext_dir) is True

    # 4. Битый JSON в Preferences не падает и возвращает False
    broken_ud = tmp_path / "BrokenUD"
    broken_prefs = broken_ud / "Default" / "Preferences"
    broken_prefs.parent.mkdir(parents=True, exist_ok=True)
    broken_prefs.write_text("{broken json!!!", encoding="utf-8")
    assert ext_inst._check_extension_installed_in_dirs([broken_ud], ext_dir) is False


def test_resolve_extension_dir_finds_manifest(tmp_path: Path) -> None:
    ext_dir = _make_extension_dir(tmp_path)
    assert ext_inst.resolve_extension_dir(tmp_path) == ext_dir.resolve()


def test_launch_browser_extension_install_mocks_and_errors(tmp_path: Path) -> None:
    ext_dir = _make_extension_dir(tmp_path)
    fake_browsers = [
        {
            "id": "chrome",
            "name": "Google Chrome",
            "exe_path": str(tmp_path / "chrome.exe"),
            "extensions_url": "chrome://extensions/",
            "is_default": True,
            "is_installed": False,
        }
    ]

    # 1. Успешный запуск с open_folder=True
    with (
        patch.object(ext_inst, "detect_chromium_browsers", return_value=fake_browsers),
        patch.object(ext_inst, "copy_text_to_clipboard", return_value=True) as mock_clip,
        patch.object(ext_inst.subprocess, "Popen") as mock_popen,
    ):
        res = ext_inst.launch_browser_extension_install("chrome", base_dir=tmp_path, open_folder=True)

    assert res["ok"] is True
    assert res["browser_name"] == "Google Chrome"
    assert res["extensions_url"] == "chrome://extensions/"
    assert res["extension_path"] == str(ext_dir.resolve())
    assert res["clipboard_copied"] is True
    assert res["folder_opened"] is True
    mock_clip.assert_called_once_with(str(ext_dir.resolve()))
    assert mock_popen.call_count == 2
    first_call_args, first_call_kwargs = mock_popen.call_args_list[0]
    assert first_call_args[0] == [str(tmp_path / "chrome.exe"), "chrome://extensions/"]
    assert first_call_kwargs.get("shell") is not True
    second_call_args, _ = mock_popen.call_args_list[1]
    assert second_call_args[0] == ["explorer.exe", f"/select,{ext_dir.resolve()}"]

    # 2. Запуск с open_folder=False не открывает Проводник
    with (
        patch.object(ext_inst, "detect_chromium_browsers", return_value=fake_browsers),
        patch.object(ext_inst, "copy_text_to_clipboard", return_value=True),
        patch.object(ext_inst.subprocess, "Popen") as mock_popen2,
    ):
        res_no_folder = ext_inst.launch_browser_extension_install("chrome", base_dir=tmp_path, open_folder=False)

    assert res_no_folder["ok"] is True
    assert res_no_folder["folder_opened"] is False
    assert mock_popen2.call_count == 1

    # 3. Неизвестный browser_id возвращает безопасный отказ без Popen
    with (
        patch.object(ext_inst, "detect_chromium_browsers", return_value=fake_browsers),
        patch.object(ext_inst.subprocess, "Popen") as mock_popen_bad,
    ):
        res_unknown = ext_inst.launch_browser_extension_install("unknown_browser", base_dir=tmp_path)

    assert res_unknown["ok"] is False
    assert "не найден" in str(res_unknown.get("error") or "").lower()
    mock_popen_bad.assert_not_called()

    # 4. Отсутствие extension/manifest.json возвращает безопасный отказ
    empty_dir = tmp_path / "no_ext"
    empty_dir.mkdir()
    with (
        patch.object(ext_inst, "resolve_extension_dir", return_value=empty_dir / "extension"),
        patch.object(ext_inst.subprocess, "Popen") as mock_popen_missing,
    ):
        res_missing = ext_inst.launch_browser_extension_install("chrome", base_dir=empty_dir)
        res_folder_missing = ext_inst.open_extension_folder(base_dir=empty_dir)

    assert res_missing["ok"] is False
    assert "manifest.json" in str(res_missing.get("error") or "")
    assert res_folder_missing["ok"] is False
    mock_popen_missing.assert_not_called()


def test_open_extension_folder_calls_explorer(tmp_path: Path) -> None:
    ext_dir = _make_extension_dir(tmp_path)
    with patch.object(ext_inst.subprocess, "Popen") as mock_popen:
        res = ext_inst.open_extension_folder(tmp_path)
    assert res["ok"] is True
    assert res["folder_opened"] is True
    assert res["extension_path"] == str(ext_dir.resolve())
    mock_popen.assert_called_once()
    assert mock_popen.call_args[0][0] == ["explorer.exe", f"/select,{ext_dir.resolve()}"]


def test_clipper_installer_http_api_and_loopback_guard(tmp_path: Path) -> None:
    ext_dir = _make_extension_dir(tmp_path)
    fake_browsers = [
        {
            "id": "chrome",
            "name": "Google Chrome",
            "exe_path": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            "extensions_url": "chrome://extensions/",
            "is_default": True,
            "is_installed": True,
        },
        {
            "id": "edge",
            "name": "Microsoft Edge",
            "exe_path": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            "extensions_url": "edge://extensions/",
            "is_default": False,
            "is_installed": False,
        },
    ]

    # Проверка loopback-only защиты напрямую
    get_blocked = handle_v4_get(
        "/api/v4/clipper/install-info",
        base_dir=tmp_path,
        resolve_db_fn=lambda _b: (None, tmp_path / "out"),  # type: ignore[return-value]
        resolve_profile_router_fn=lambda *_a, **_kw: (None, None, None),  # type: ignore[return-value]
        client_ip="203.0.113.10",
    )
    assert get_blocked is not None and get_blocked[1] == 403

    post_blocked = handle_v4_post(
        "/api/v4/clipper/install-launch",
        {"browser_id": "chrome"},
        base_dir=tmp_path,
        resolve_db_fn=lambda _b: (None, tmp_path / "out"),  # type: ignore[return-value]
        resolve_profile_router_fn=lambda *_a, **_kw: (None, None, None),  # type: ignore[return-value]
        client_ip="203.0.113.10",
    )
    assert post_blocked is not None and post_blocked[1] == 403

    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    try:
        with (
            patch("job_radar.v43_clipper_api.detect_chromium_browsers", return_value=fake_browsers),
            patch.object(ext_inst, "detect_chromium_browsers", return_value=fake_browsers),
            patch.object(ext_inst, "copy_text_to_clipboard", return_value=True),
            patch.object(ext_inst.subprocess, "Popen") as mock_popen,
        ):
            # 1. GET /api/v4/clipper/install-info (без CORS для расширений)
            code, hdrs, body = _http_json(
                f"{base_url}/api/v4/clipper/install-info",
                headers={"Origin": "chrome-extension://abcdefghijklmnop"},
            )
            assert code == 200
            assert "access-control-allow-origin" not in hdrs
            assert body["ok"] is True
            assert body["extension_exists"] is True
            assert body["extension_path"] == str(ext_dir.resolve())
            assert body["any_installed"] is True
            assert body["port"] == port
            assert len(body["browsers"]) == 2
            assert body["browsers"][0]["id"] == "chrome"

            # 2. POST /api/v4/clipper/install-launch (успех)
            l_code, l_hdrs, l_body = _http_json(
                f"{base_url}/api/v4/clipper/install-launch",
                method="POST",
                headers={"Origin": "chrome-extension://abcdefghijklmnop"},
                payload={"browser_id": "chrome", "open_folder": True},
            )
            assert l_code == 200
            assert "access-control-allow-origin" not in l_hdrs
            assert l_body["ok"] is True
            assert l_body["browser_name"] == "Google Chrome"
            assert l_body["clipboard_copied"] is True
            assert l_body["folder_opened"] is True
            assert mock_popen.call_count == 2

            # 3. POST /api/v4/clipper/install-launch (неизвестный браузер -> 400)
            bad_code, _, bad_body = _http_json(
                f"{base_url}/api/v4/clipper/install-launch",
                method="POST",
                payload={"browser_id": "nonexistent"},
            )
            assert bad_code == 400
            assert bad_body["ok"] is False

            # 4. POST /api/v4/clipper/open-folder (успех)
            f_code, _, f_body = _http_json(
                f"{base_url}/api/v4/clipper/open-folder",
                method="POST",
                payload={},
            )
            assert f_code == 200
            assert f_body["ok"] is True
            assert f_body["folder_opened"] is True
            assert os.path.normcase(f_body["extension_path"]) == os.path.normcase(str(ext_dir.resolve()))
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=5)
