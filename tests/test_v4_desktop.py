"""Автотесты настольного слоя и Windows Tray (Отклик v4.0)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import re
import struct
import sys
import threading
import time
import urllib.request
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from desktop import (
    MENU_AUTOSTART,
    MENU_EXIT,
    MENU_OPEN,
    MENU_OPEN_DATA,
    MENU_RUN_NOW,
    MENU_STATUS,
    DesktopTrayApp,
    SingleInstanceGuard,
    build_autostart_command,
    build_tray_menu_items,
    cleanup_stale_runtime,
    generate_otklik_icon,
    is_autostart_enabled,
    open_app_window,
    read_runtime_info,
    remove_runtime_info,
    run_desktop_app,
    set_autostart_enabled,
    write_runtime_info,
)
from desktop.browser_window import find_chromium_app_browser, validate_app_url
from desktop.icon_gen import BRAND_BLUE_RGB
from desktop.single_instance import get_runtime_file, probe_server_alive
from desktop.tray_app import _build_win32_bindings, truncate_utf16
from job_radar.gui_setup import create_setup_server

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_launcher_module() -> Any:
    path = REPO_ROOT / "launch_otklik.pyw"
    loader = importlib.machinery.SourceFileLoader("launch_otklik_mod", str(path))
    spec = importlib.util.spec_from_file_location("launch_otklik_mod", path, loader=loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_ico_png_frames(ico_bytes: bytes) -> list[tuple[int, int, bytes]]:
    reserved, icon_type, count = struct.unpack_from("<HHH", ico_bytes, 0)
    assert reserved == 0
    assert icon_type == 1
    assert count >= 1

    frames: list[tuple[int, int, bytes]] = []
    for idx in range(count):
        off = 6 + idx * 16
        bw, bh, colors, resv, planes, bpp, size, img_off = struct.unpack_from("<BBBBHHII", ico_bytes, off)
        assert colors == 0
        assert resv == 0
        assert planes == 1
        assert bpp == 32
        chunk = ico_bytes[img_off : img_off + size]
        assert len(chunk) == size
        frames.append((bw or 256, bh or 256, chunk))
    return frames


def _decode_png_rgba(png_bytes: bytes) -> tuple[int, int, bytearray]:
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    pos = 8
    ihdr_data = b""
    idat_parts: list[bytes] = []
    saw_iend = False

    while pos < len(png_bytes):
        length = struct.unpack_from(">I", png_bytes, pos)[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        data = png_bytes[pos + 8 : pos + 8 + length]
        expected_crc = struct.unpack_from(">I", png_bytes, pos + 8 + length)[0]
        actual_crc = zlib.crc32(data, zlib.crc32(ctype)) & 0xFFFFFFFF
        assert actual_crc == expected_crc
        pos += 12 + length
        if ctype == b"IHDR":
            ihdr_data = data
        elif ctype == b"IDAT":
            idat_parts.append(data)
        elif ctype == b"IEND":
            saw_iend = True
            break

    assert saw_iend
    w, h, bit_depth, color_type, comp, flt, interlace = struct.unpack(">IIBBBBB", ihdr_data)
    assert (bit_depth, color_type, comp, flt, interlace) == (8, 6, 0, 0, 0)
    raw = zlib.decompress(b"".join(idat_parts))
    stride = w * 4
    out = bytearray(stride * h)
    for y in range(h):
        assert raw[y * (stride + 1)] == 0
        out[y * stride : (y + 1) * stride] = raw[y * (stride + 1) + 1 : (y + 1) * (stride + 1)]
    return w, h, out


class _FakeRegKey:
    def __init__(self, store: dict[str, tuple[int, str]], writable: bool) -> None:
        self._store = store
        self._writable = writable

    def __enter__(self) -> _FakeRegKey:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class _FakeWinreg:
    HKEY_CURRENT_USER = 0x80000001
    KEY_READ = 0x20019
    KEY_SET_VALUE = 0x0002
    REG_SZ = 1

    def __init__(self) -> None:
        self.keys: dict[str, dict[str, tuple[int, str]]] = {}

    def OpenKey(self, hkey: int, subkey: str, reserved: int = 0, access: int = 0) -> _FakeRegKey:
        if subkey not in self.keys:
            raise FileNotFoundError(subkey)
        return _FakeRegKey(self.keys[subkey], bool(access & self.KEY_SET_VALUE))

    def CreateKeyEx(self, hkey: int, subkey: str, reserved: int = 0, access: int = 0) -> _FakeRegKey:
        store = self.keys.setdefault(subkey, {})
        return _FakeRegKey(store, True)

    def SetValueEx(self, key: _FakeRegKey, name: str, reserved: int, vtype: int, value: str) -> None:
        assert key._writable
        key._store[name] = (vtype, value)

    def QueryValueEx(self, key: _FakeRegKey, name: str) -> tuple[str, int]:
        if name not in key._store:
            raise FileNotFoundError(name)
        vtype, val = key._store[name]
        return val, vtype

    def DeleteValue(self, key: _FakeRegKey, name: str) -> None:
        assert key._writable
        if name not in key._store:
            raise FileNotFoundError(name)
        del key._store[name]


def test_icon_gen_valid_ico_and_png_frames(tmp_path: Path) -> None:
    ico_path = generate_otklik_icon(base_dir=tmp_path)
    assert ico_path == tmp_path / ".state" / "otklik_tray.ico"
    data = ico_path.read_bytes()
    frames = _parse_ico_png_frames(data)
    assert [(w, h) for w, h, _ in frames] == [(16, 16), (32, 32), (48, 48)]

    for w, h, png in frames:
        pw, ph, rgba = _decode_png_rgba(png)
        assert (pw, ph) == (w, h)
        # Верхняя часть скруглённого квадрата содержит фирменный синий #2563EB
        sample_idx = (2 * w + w // 2) * 4
        r, g, b, a = rgba[sample_idx : sample_idx + 4]
        assert a > 200
        assert abs(r - BRAND_BLUE_RGB[0]) <= 12
        assert abs(g - BRAND_BLUE_RGB[1]) <= 12
        assert abs(b - BRAND_BLUE_RGB[2]) <= 12


def test_icon_gen_has_white_mark_and_custom_path(tmp_path: Path) -> None:
    target = tmp_path / "custom" / "app.ico"
    out = generate_otklik_icon(target_path=target, force=True)
    assert out == target
    _, _, png32 = _parse_ico_png_frames(out.read_bytes())[1]
    _, _, rgba = _decode_png_rgba(png32)
    white_pixels = sum(
        1
        for i in range(0, len(rgba), 4)
        if rgba[i] > 235 and rgba[i + 1] > 235 and rgba[i + 2] > 235 and rgba[i + 3] > 200
    )
    assert white_pixels >= 20


def test_single_instance_reuses_live_server_without_duplicate(tmp_path: Path) -> None:
    opened_urls: list[tuple[str, bool]] = []
    ready_event = threading.Event()
    holder: dict[str, Any] = {}

    def _on_ready(app: DesktopTrayApp, info: Any) -> None:
        holder["app"] = app
        holder["info"] = info
        ready_event.set()

    worker = threading.Thread(
        target=lambda: holder.setdefault(
            "rc1",
            run_desktop_app(
                tmp_path,
                minimized=True,
                headless_no_tray=True,
                enable_telegram_poller=False,
                on_ready=_on_ready,
                open_window_fn=lambda url, prefer_tab=False: opened_urls.append((url, prefer_tab)),
            ),
        ),
        daemon=True,
    )
    worker.start()
    assert ready_event.wait(timeout=10.0)

    info = holder["info"]
    assert probe_server_alive(info.port, expected_base_dir=tmp_path, timeout=3.0)

    # Второй запуск обязан открыть уже работающий URL и завершиться с кодом 0 без второго сервера
    rc2 = run_desktop_app(
        tmp_path,
        minimized=False,
        headless_no_tray=True,
        enable_telegram_poller=False,
        open_window_fn=lambda url, prefer_tab=False: opened_urls.append((url, prefer_tab)),
    )
    assert rc2 == 0
    assert opened_urls == [(info.url, False)]

    holder["app"].request_shutdown("test_done")
    worker.join(timeout=8.0)
    assert not worker.is_alive()
    assert holder.get("rc1") == 0
    assert not get_runtime_file(tmp_path).exists()


def test_single_instance_cleans_stale_dead_pid(tmp_path: Path) -> None:
    write_runtime_info(tmp_path, 54321, pid=999999)
    assert read_runtime_info(tmp_path) is not None
    res = cleanup_stale_runtime(tmp_path, pid_alive_fn=lambda _pid: False)
    assert res is None
    assert not get_runtime_file(tmp_path).exists()


def test_single_instance_corrupted_runtime_json(tmp_path: Path) -> None:
    path = get_runtime_file(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    for bad in ("", "{broken", "\ufeff[]", '{"pid": -1, "port": 80, "url": "http://127.0.0.1:80"}'):
        path.write_text(bad, encoding="utf-8")
        assert read_runtime_info(tmp_path) is None
        assert cleanup_stale_runtime(tmp_path) is None
        assert not path.exists()


def test_single_instance_rejects_foreign_app_on_port(tmp_path: Path) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class _ForeignHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps({"service": "other", "project_root": str(tmp_path / "other")}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _ForeignHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        assert not probe_server_alive(port, expected_base_dir=tmp_path, timeout=2.0)
    finally:
        srv.shutdown()
        t.join(timeout=3.0)
        srv.server_close()


def test_single_instance_race_waits_for_runtime_json(tmp_path: Path) -> None:
    guard = SingleInstanceGuard(tmp_path)
    calls = {"n": 0}

    def _delayed_writer() -> None:
        time.sleep(0.08)
        write_runtime_info(tmp_path, 45678, pid=12345)

    t = threading.Thread(target=_delayed_writer, daemon=True)
    t.start()
    try:
        def _probe(port: int) -> bool:
            calls["n"] += 1
            return port == 45678

        info = guard.find_existing_instance(
            retries=5,
            retry_delay=0.05,
            pid_alive_fn=lambda pid: pid == 12345,
            probe_fn=_probe,
        )
        assert info is not None
        assert info.port == 45678
        assert calls["n"] == 1
    finally:
        t.join(timeout=2.0)


def test_single_instance_remove_respects_owner_pid(tmp_path: Path) -> None:
    write_runtime_info(tmp_path, 34567, pid=4242)
    assert not remove_runtime_info(tmp_path, expected_pid=9999)
    assert get_runtime_file(tmp_path).exists()
    assert remove_runtime_info(tmp_path, expected_pid=4242)
    assert not get_runtime_file(tmp_path).exists()


def test_single_instance_probe_ignores_dead_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    srv = create_setup_server(tmp_path, port=0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        assert probe_server_alive(srv.server_address[1], expected_base_dir=tmp_path, timeout=3.0)
    finally:
        srv.shutdown()
        t.join(timeout=3.0)
        srv.server_close()


def test_autostart_command_quotes_spaces_and_blocks_bad_chars(tmp_path: Path) -> None:
    spaced = tmp_path / "My Folder" / "Otklik App"
    spaced.mkdir(parents=True)
    exe = spaced / "pythonw.exe"
    cmd = build_autostart_command(spaced, pythonw_path=exe)
    assert cmd == f'"{exe.resolve()}" "{(spaced / "launch_otklik.pyw").resolve()}" --minimized'

    with pytest.raises(ValueError):
        build_autostart_command(spaced, pythonw_path=Path('bad"name.exe'))


def test_autostart_mock_winreg_lifecycle(tmp_path: Path) -> None:
    reg = _FakeWinreg()
    assert not is_autostart_enabled(tmp_path, winreg_mod=reg)
    assert set_autostart_enabled(tmp_path, True, winreg_mod=reg)
    assert is_autostart_enabled(tmp_path, winreg_mod=reg)
    assert not is_autostart_enabled(tmp_path / "other_clone", winreg_mod=reg)

    # Повторное отключение при отсутствующем ключе также безопасно и возвращает True
    assert set_autostart_enabled(tmp_path, False, winreg_mod=reg)
    assert not is_autostart_enabled(tmp_path, winreg_mod=reg)
    assert set_autostart_enabled(tmp_path, False, winreg_mod=reg)


def test_autostart_non_windows_safe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert not is_autostart_enabled(tmp_path)
    assert not set_autostart_enabled(tmp_path, True)
    assert not set_autostart_enabled(tmp_path, False)


def test_browser_window_app_mode_and_fallback(tmp_path: Path) -> None:
    edge_path = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
    env = {"ProgramFiles(x86)": "C:/Program Files (x86)"}
    found = find_chromium_app_browser(env=env, exists_fn=lambda p: p == edge_path, which_fn=lambda _n: None)
    assert found == edge_path

    captured: list[tuple[list[str], dict[str, Any]]] = []
    mode = open_app_window(
        "http://127.0.0.1:8123",
        env=env,
        exists_fn=lambda p: p == edge_path,
        which_fn=lambda _n: None,
        platform_name="win32",
        popen_fn=lambda cmd, **kw: captured.append((cmd, kw)),
        webbrowser_open_fn=lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("fallback не ожидался")),
    )
    assert mode == "app_window"
    assert captured[0][0] == [str(edge_path), "--app=http://127.0.0.1:8123"]
    assert captured[0][1].get("creationflags") == 0x08000000
    assert "shell" not in captured[0][1]

    tabs: list[str] = []
    mode_fallback = open_app_window(
        "http://127.0.0.1:8123",
        env={},
        exists_fn=lambda _p: False,
        which_fn=lambda _n: None,
        platform_name="win32",
        webbrowser_open_fn=lambda url, **_kw: (tabs.append(url) or True),
    )
    assert mode_fallback == "browser_tab"
    assert tabs == ["http://127.0.0.1:8123"]

    mode_pref_tab = open_app_window(
        "http://127.0.0.1:8123",
        prefer_tab=True,
        browser_exe=edge_path,
        webbrowser_open_fn=lambda url, **_kw: (tabs.append(url) or True),
    )
    assert mode_pref_tab == "browser_tab"
    assert len(tabs) == 2


def test_browser_window_rejects_non_local_url() -> None:
    with pytest.raises(ValueError):
        validate_app_url("file:///etc/passwd")
    with pytest.raises(ValueError):
        validate_app_url("http://example.com:8000")


def test_tray_menu_items_and_tooltip_utf16() -> None:
    items_off = build_tray_menu_items(autostart_enabled=False)
    assert [i.item_id for i in items_off] == [
        MENU_OPEN,
        MENU_RUN_NOW,
        MENU_STATUS,
        MENU_OPEN_DATA,
        MENU_AUTOSTART,
        MENU_EXIT,
    ]
    assert items_off[0].is_default is True
    assert items_off[4].is_checked is False

    items_on = build_tray_menu_items(autostart_enabled=True)
    assert items_on[4].is_checked is True

    raw = "Отклик " + ("\U0001f680" * 80)
    cut = truncate_utf16(raw, 127)
    encoded = cut.encode("utf-16-le")
    assert len(encoded) <= 127 * 2


@pytest.mark.skipif(sys.platform != "win32", reason="Проверка Win32 ABI только на Windows")
def test_win32_ctypes_64bit_signatures() -> None:
    b = _build_win32_bindings()
    ctypes = b["ctypes"]
    assert ctypes.sizeof(b["WNDCLASSEXW"]) == (80 if ctypes.sizeof(ctypes.c_void_p) == 8 else 48)
    assert ctypes.sizeof(b["NOTIFYICONDATAW"]) == (976 if ctypes.sizeof(ctypes.c_void_p) == 8 else 956)
    assert ctypes.sizeof(b["MSG"]) == (48 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
    assert b["user32"].DefWindowProcW.restype is ctypes.c_ssize_t
    assert b["user32"].CreateWindowExW.restype is b["wintypes"].HWND
    assert b["shell32"].Shell_NotifyIconW.argtypes[0] is b["wintypes"].DWORD


def test_tray_run_command_non_blocking_and_double_cleanup(tmp_path: Path) -> None:
    srv = create_setup_server(tmp_path, port=0)
    gate = threading.Event()
    called = {"run": 0, "stop": 0}

    class _FakePoller:
        def stop(self, timeout: float = 2.0) -> None:
            called["stop"] += 1

    def _fake_http(url: str, **kw: Any) -> tuple[int, dict[str, Any]]:
        if url.endswith("/api/run"):
            called["run"] += 1
            gate.wait(timeout=2.0)
            return 200, {"message": "ok"}
        return 200, {}

    app = DesktopTrayApp(
        tmp_path,
        server=srv,
        url=f"http://127.0.0.1:{srv.server_address[1]}",
        poller=_FakePoller(),
        headless_no_tray=True,
        minimized=True,
        http_json_fn=_fake_http,
    )
    t0 = time.monotonic()
    th = app.handle_menu_command(MENU_RUN_NOW)
    assert time.monotonic() - t0 < 0.25
    assert th is not None
    gate.set()
    th.join(timeout=3.0)
    assert called["run"] == 1

    # Двойной параллельный cleanup отрабатывает ровно один раз
    c1 = threading.Thread(target=app.cleanup)
    c2 = threading.Thread(target=app.cleanup)
    c1.start()
    c2.start()
    c1.join(timeout=5.0)
    c2.join(timeout=5.0)
    assert called["stop"] == 1


def test_full_headless_lifecycle_and_stop_flag(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    launcher = _load_launcher_module()
    ready = threading.Event()
    holder: dict[str, Any] = {}

    def _on_ready(app: DesktopTrayApp, info: Any) -> None:
        holder["app"] = app
        holder["info"] = info
        ready.set()

    worker = threading.Thread(
        target=lambda: holder.setdefault(
            "rc",
            run_desktop_app(
                tmp_path,
                minimized=True,
                headless_no_tray=True,
                enable_telegram_poller=False,
                on_ready=_on_ready,
            ),
        ),
        daemon=True,
    )
    worker.start()
    assert ready.wait(timeout=10.0)
    info = holder["info"]

    # Живой GET /api/state
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"{info.url}/api/state", timeout=3.0) as resp:
        assert resp.status == 200
        body = json.loads(resp.read().decode("utf-8"))
        assert "state" in body

    # Проверка --status
    assert launcher.main(["--status"], base_dir=tmp_path) == 0
    out_status = json.loads(capsys.readouterr().out.strip())
    assert out_status["running"] is True
    assert out_status["port"] == info.port

    # Проверка --stop -> мягкое завершение через POST /api/shutdown
    assert launcher.main(["--stop"], base_dir=tmp_path) == 0
    out_stop = json.loads(capsys.readouterr().out.strip())
    assert out_stop["ok"] is True
    worker.join(timeout=8.0)
    assert not worker.is_alive()
    assert holder.get("rc") == 0

    assert launcher.main(["--status"], base_dir=tmp_path) == 1
    out_after = json.loads(capsys.readouterr().out.strip())
    assert out_after["running"] is False


def test_launcher_handles_none_streams_and_no_reexec_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launcher = _load_launcher_module()
    log_file = tmp_path / "logs" / "desktop_tray.log"
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(sys, "stdin", None)

    fh = launcher.configure_windowless_streams(log_file)
    try:
        print("windowless smoke")
        sys.stderr.write("stderr smoke\n")
        sys.stderr.flush()
    finally:
        if fh is not None:
            fh.close()
    assert "windowless smoke" in log_file.read_text(encoding="utf-8")

    # Барьер от бесконечной рекурсии при делегировании в .venv
    fake_venv_pyw = tmp_path / ".venv" / "Scripts" / "pythonw.exe"
    fake_venv_pyw.parent.mkdir(parents=True)
    fake_venv_pyw.write_bytes(b"")

    assert (
        launcher.should_delegate_to_venv(
            tmp_path,
            [],
            current_executable=str(fake_venv_pyw),
            env={},
            platform_name="win32",
        )
        is None
    )
    assert (
        launcher.should_delegate_to_venv(
            tmp_path,
            ["--no-reexec"],
            current_executable="C:/Python312/pythonw.exe",
            env={},
            platform_name="win32",
        )
        is None
    )
    assert (
        launcher.should_delegate_to_venv(
            tmp_path,
            [],
            current_executable="C:/Python312/pythonw.exe",
            env={"OTKLIK_DELEGATED": "1"},
            platform_name="win32",
        )
        is None
    )
    assert (
        launcher.should_delegate_to_venv(
            tmp_path,
            [],
            current_executable="C:/Python312/pythonw.exe",
            env={},
            platform_name="win32",
        )
        == fake_venv_pyw
    )


def test_bat_ascii_only_and_safe_launch_structure() -> None:
    bat_path = REPO_ROOT / "Otklik_App.bat"
    raw = bat_path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("ascii")
    assert all(ord(ch) < 128 for ch in text)
    assert 'start ""' in text
    assert "launch_otklik.pyw" in text
    assert "requirements.txt" in text
    assert "exit /b 0" in text
    assert "APP_DIR=%~dp0" in text
    assert not re.search(r"[A-Za-z]:\\Us" + r"ers\\", text, re.IGNORECASE)


def test_privacy_and_style_hygiene_across_stream4_files() -> None:
    files = [
        REPO_ROOT / "desktop" / "__init__.py",
        REPO_ROOT / "desktop" / "icon_gen.py",
        REPO_ROOT / "desktop" / "single_instance.py",
        REPO_ROOT / "desktop" / "autostart.py",
        REPO_ROOT / "desktop" / "browser_window.py",
        REPO_ROOT / "desktop" / "tray_app.py",
        REPO_ROOT / "launch_otklik.pyw",
        REPO_ROOT / "Otklik_App.bat",
        REPO_ROOT / "tests" / "test_v4_desktop.py",
    ]
    user_path_re = re.compile(r"[A-Za-z]:[\\/]+Us" + "ers[\\/]+", re.IGNORECASE)
    todo_re = re.compile(r"\bTO" + r"DO\b")
    for path in files:
        content = path.read_text(encoding="utf-8")
        assert "\u2014" not in content, f"Найдено длинное тире в {path}"
        assert "\u2013" not in content, f"Найдено среднее тире в {path}"
        assert not user_path_re.search(content), f"Найден личный путь в {path}"
        assert not todo_re.search(content), f"Найден маркер недоделки в {path}"
        # Отсутствие суррогатно-нестандартных эмодзи (U+1F000..U+1FAFF)
        assert not any(0x1F000 <= ord(ch) <= 0x1FAFF for ch in content), f"Найдено эмодзи в {path}"


def test_launcher_main_status_respects_json_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launcher = _load_launcher_module()
    buf = SimpleNamespace(chunks=[], write=lambda s: buf.chunks.append(s), flush=lambda: None)
    monkeypatch.setattr(sys, "stdout", buf)
    rc = launcher.main(["--status"], base_dir=tmp_path)
    assert rc == 1
    parsed = json.loads("".join(buf.chunks).strip())
    assert parsed == {"running": False, "pid": None, "port": None, "url": None}
