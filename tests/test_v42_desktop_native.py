"""Автотесты нативного окна Windows (pywebview / WebView2) и системных уведомлений Отклик v4.2."""

from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from desktop import (
    CLEAN_EDGE_APP_FLAGS,
    MENU_OPEN,
    NATIVE_WINDOW_GUI,
    NATIVE_WINDOW_HEIGHT,
    NATIVE_WINDOW_MIN_SIZE,
    NATIVE_WINDOW_TITLE,
    NATIVE_WINDOW_WIDTH,
    DesktopTrayApp,
    NativeWebViewController,
    OtklikJsApi,
    build_chromium_app_command,
    get_ipc_window_name,
    is_webview2_runtime_available,
    notify_collection_finished,
    notify_existing_instance_show,
    open_app_window,
    open_desktop_window,
    play_notification_sound,
    register_tray_notifier,
    select_window_backend,
    send_desktop_notification,
    unregister_tray_notifier,
)
from desktop.browser_window import sanitize_download_filename
from desktop.notifications import (
    COLLECTION_FINISHED_TITLE,
    _send_powershell_toast,
    format_new_matches_message,
)
from job_radar.gui_setup import create_setup_server

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeEventSlot:
    def __init__(self) -> None:
        self.handlers: list[Any] = []

    def __iadd__(self, fn: Any) -> _FakeEventSlot:
        self.handlers.append(fn)
        return self

    def fire(self) -> list[Any]:
        return [fn() for fn in self.handlers]


class _FakeWebViewWindow:
    def __init__(self, title: str, url: str, kwargs: dict[str, Any]) -> None:
        self.title = title
        self.url = url
        self.kwargs = kwargs
        self.events = SimpleNamespace(closing=_FakeEventSlot(), closed=_FakeEventSlot())
        self.shown = not bool(kwargs.get("hidden", False))
        self.restored = 0
        self.hidden_calls = 0
        self.show_calls = 0
        self.destroyed = False
        self.on_top_history: list[bool] = []
        self._on_top = False
        self.dialog_result: Any = None
        self.dialog_calls: list[tuple[Any, dict[str, Any]]] = []
        self.dialog_error: Exception | None = None

    @property
    def on_top(self) -> bool:
        return self._on_top

    @on_top.setter
    def on_top(self, value: bool) -> None:
        self._on_top = bool(value)
        self.on_top_history.append(self._on_top)

    def show(self) -> None:
        self.shown = True
        self.show_calls += 1

    def restore(self) -> None:
        self.restored += 1

    def hide(self) -> None:
        self.shown = False
        self.hidden_calls += 1

    def destroy(self) -> None:
        self.destroyed = True

    def create_file_dialog(self, dialog_type: Any, **kwargs: Any) -> Any:
        self.dialog_calls.append((dialog_type, kwargs))
        if self.dialog_error is not None:
            raise self.dialog_error
        return self.dialog_result


class _FakeWebViewModule:
    SAVE_DIALOG = 20

    def __init__(self, *, start_error: Exception | None = None) -> None:
        self.settings: dict[str, Any] = {"ALLOW_DOWNLOADS": False}
        self.created_windows: list[_FakeWebViewWindow] = []
        self.start_calls: list[dict[str, Any]] = []
        self.start_error = start_error

    def create_window(self, title: str, url: str, **kwargs: Any) -> _FakeWebViewWindow:
        win = _FakeWebViewWindow(title, url, kwargs)
        self.created_windows.append(win)
        return win

    def start(self, func: Any = None, **kwargs: Any) -> None:
        self.start_calls.append({"func": func, **kwargs})
        if self.start_error is not None:
            raise self.start_error
        if callable(func):
            func()


class _FakeRegKey:
    def __init__(self, value: str) -> None:
        self.value = value

    def __enter__(self) -> _FakeRegKey:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class _FakeWinreg:
    HKEY_LOCAL_MACHINE = 0x80000002
    HKEY_CURRENT_USER = 0x80000001
    KEY_READ = 0x20019

    def __init__(self, values: dict[tuple[int, str], str]) -> None:
        self._values = values

    def OpenKey(self, root: int, subkey: str, reserved: int = 0, access: int = 0) -> _FakeRegKey:
        if (root, subkey) not in self._values:
            raise FileNotFoundError(subkey)
        return _FakeRegKey(self._values[(root, subkey)])

    def QueryValueEx(self, key: _FakeRegKey, name: str) -> tuple[str, int]:
        if name != "pv":
            raise FileNotFoundError(name)
        return key.value, 1


def test_window_backend_selection_and_webview2_registry() -> None:
    fake_wv = _FakeWebViewModule()
    edge_path = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
    env = {"ProgramFiles(x86)": "C:/Program Files (x86)"}

    # При наличии pywebview + WebView2 выбирается нативный режим
    assert (
        select_window_backend(
            platform_name="win32",
            webview_module=fake_wv,
            webview2_available_fn=lambda: True,
            env=env,
            exists_fn=lambda p: p == edge_path,
            which_fn=lambda _n: None,
        )
        == "pywebview"
    )

    # При ImportError pywebview -> чистый fallback на Edge --app
    def _missing_webview(_name: str) -> Any:
        raise ImportError("No module named 'webview'")

    assert (
        select_window_backend(
            platform_name="win32",
            import_fn=_missing_webview,
            webview2_available_fn=lambda: True,
            env=env,
            exists_fn=lambda p: p == edge_path,
            which_fn=lambda _n: None,
        )
        == "app_window"
    )

    # При отсутствии WebView2 Runtime -> fallback на Edge --app
    assert (
        select_window_backend(
            platform_name="win32",
            webview_module=fake_wv,
            webview2_available_fn=lambda: False,
            env=env,
            exists_fn=lambda p: p == edge_path,
            which_fn=lambda _n: None,
        )
        == "app_window"
    )

    # При prefer_tab=True -> всегда обычная вкладка браузера
    assert (
        select_window_backend(
            prefer_tab=True,
            platform_name="win32",
            webview_module=fake_wv,
            webview2_available_fn=lambda: True,
        )
        == "browser_tab"
    )

    # Проверка чтения версии WebView2 Runtime из реестра
    subkey_wow = (
        r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    )
    reg_ok = _FakeWinreg({(_FakeWinreg.HKEY_LOCAL_MACHINE, subkey_wow): "128.0.2739.79"})
    assert is_webview2_runtime_available(winreg_mod=reg_ok, platform_name="win32") is True

    reg_zero = _FakeWinreg({(_FakeWinreg.HKEY_LOCAL_MACHINE, subkey_wow): "0.0.0.0"})
    assert is_webview2_runtime_available(winreg_mod=reg_zero, platform_name="win32") is False
    assert is_webview2_runtime_available(winreg_mod=reg_ok, platform_name="linux") is False


def test_open_desktop_window_native_pywebview_settings_and_params(tmp_path: Path) -> None:
    fake_wv = _FakeWebViewModule()
    storage_dir = tmp_path / "webview2_storage"
    started_flag = {"ok": False}

    mode = open_desktop_window(
        "http://127.0.0.1:18765",
        platform_name="win32",
        webview_module=fake_wv,
        webview2_available_fn=lambda: True,
        storage_path=storage_dir,
        on_started=lambda: started_flag.__setitem__("ok", True),
    )

    assert mode == "pywebview"
    assert started_flag["ok"] is True
    assert fake_wv.settings["ALLOW_DOWNLOADS"] is True
    assert fake_wv.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] is True

    assert len(fake_wv.created_windows) == 1
    win = fake_wv.created_windows[0]
    assert win.title == NATIVE_WINDOW_TITLE == "Отклик"
    assert win.url == "http://127.0.0.1:18765"
    assert win.kwargs["width"] == NATIVE_WINDOW_WIDTH == 1440
    assert win.kwargs["height"] == NATIVE_WINDOW_HEIGHT == 900
    assert win.kwargs["min_size"] == NATIVE_WINDOW_MIN_SIZE == (1100, 720)
    assert isinstance(win.kwargs["js_api"], OtklikJsApi)

    assert len(fake_wv.start_calls) == 1
    start_call = fake_wv.start_calls[0]
    assert start_call["gui"] == NATIVE_WINDOW_GUI == "edgechromium"
    assert start_call["debug"] is False
    assert start_call["private_mode"] is False
    assert Path(start_call["storage_path"]) == storage_dir


def test_open_desktop_window_fallbacks_to_clean_edge_on_import_and_init_errors() -> None:
    edge_path = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
    env = {"ProgramFiles(x86)": "C:/Program Files (x86)"}
    expected_cmd = build_chromium_app_command(edge_path, "http://127.0.0.1:8123", clean_flags=True)
    assert "--no-first-run" in expected_cmd
    assert "--disable-extensions" in expected_cmd
    assert "--disable-sync" in expected_cmd
    assert "--disable-features=msEdgeSidebarV2,Translate" in expected_cmd
    assert tuple(expected_cmd[2:]) == CLEAN_EDGE_APP_FLAGS

    # Сценарий 1: ImportError при импорте pywebview -> откат на очищенный Edge --app
    captured_1: list[tuple[list[str], dict[str, Any]]] = []

    def _raise_import(_name: str) -> Any:
        raise ImportError("webview missing")

    mode_1 = open_desktop_window(
        "http://127.0.0.1:8123",
        platform_name="win32",
        import_fn=_raise_import,
        env=env,
        exists_fn=lambda p: p == edge_path,
        which_fn=lambda _n: None,
        popen_fn=lambda cmd, **kw: captured_1.append((cmd, kw)),
        webbrowser_open_fn=lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("browser_tab не ожидался")),
    )
    assert mode_1 == "app_window"
    assert captured_1[0][0] == expected_cmd
    assert captured_1[0][1].get("creationflags") == 0x08000000

    # Сценарий 2: Ошибка инициализации WebView2 в webview.start() -> откат на очищенный Edge --app
    broken_wv = _FakeWebViewModule(start_error=RuntimeError("WebView2 runtime crashed"))
    captured_2: list[tuple[list[str], dict[str, Any]]] = []
    mode_2 = open_desktop_window(
        "http://127.0.0.1:8123",
        platform_name="win32",
        webview_module=broken_wv,
        webview2_available_fn=lambda: True,
        env=env,
        exists_fn=lambda p: p == edge_path,
        which_fn=lambda _n: None,
        popen_fn=lambda cmd, **kw: captured_2.append((cmd, kw)),
        webbrowser_open_fn=lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("browser_tab не ожидался")),
    )
    assert mode_2 == "app_window"
    assert captured_2[0][0] == expected_cmd

    # Сценарий 3: Ни pywebview, ни Edge/Chrome нет -> откат на системный браузер
    opened_tabs: list[str] = []
    mode_3 = open_desktop_window(
        "http://127.0.0.1:8123",
        platform_name="win32",
        import_fn=_raise_import,
        env={},
        exists_fn=lambda _p: False,
        which_fn=lambda _n: None,
        webbrowser_open_fn=lambda url, **_kw: (opened_tabs.append(url) or True),
    )
    assert mode_3 == "browser_tab"
    assert opened_tabs == ["http://127.0.0.1:8123"]

    # Сценарий 4: Прямой вызов open_app_window с clean_flags=True также передаёт очищенные флаги
    captured_4: list[list[str]] = []
    mode_4 = open_app_window(
        "http://127.0.0.1:8123",
        clean_flags=True,
        platform_name="win32",
        browser_exe=edge_path,
        popen_fn=lambda cmd, **_kw: captured_4.append(cmd),
    )
    assert mode_4 == "app_window"
    assert captured_4 == [expected_cmd]


def test_native_controller_closing_minimizes_to_tray_and_restores() -> None:
    fake_wv = _FakeWebViewModule()
    closed_cb_called = {"n": 0}
    ctrl = NativeWebViewController(
        "http://127.0.0.1:8123",
        minimize_to_tray=True,
        webview_module=fake_wv,
        on_window_closed=lambda: closed_cb_called.__setitem__("n", closed_cb_called["n"] + 1),
    )

    win = _FakeWebViewWindow("Отклик", "http://127.0.0.1:8123", {})
    ctrl._window = win
    ctrl._running = True

    # Крестик окна при активном трее отменяет закрытие (False) и скрывает окно
    assert ctrl.handle_closing() is False
    deadline = time.monotonic() + 1.0
    while win.hidden_calls == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert win.hidden_calls == 1
    assert ctrl.is_hidden is True

    # Клик по трею / повторный запуск мгновенно поднимает и фокусирует окно
    assert ctrl.show_and_focus() is True
    assert win.show_calls == 1
    assert win.restored == 1
    assert win.on_top_history == [True, False]
    assert ctrl.is_hidden is False

    # Команда выхода разрешает закрытие и уничтожает окно
    ctrl.request_close()
    assert win.destroyed is True
    assert ctrl.handle_closing() is True
    assert closed_cb_called["n"] == 0


def test_js_api_save_file_dialog_cancel_and_downloads_fallback(tmp_path: Path) -> None:
    api = OtklikJsApi(downloads_dir=tmp_path / "downloads")
    win = _FakeWebViewWindow("Отклик", "http://127.0.0.1:8123", {})
    api._attach_window(win, _FakeWebViewModule())

    # 1. Сохранение .otklik-keys через диалог сохранения Windows
    target_keys = tmp_path / "chosen" / "backup.otklik-keys"
    win.dialog_result = str(target_keys)
    raw_keys = b'{"version": 1, "keys": ["demo"]}'
    b64_keys = base64.b64encode(raw_keys).decode("ascii")
    res_ok = api.save_file("backup.otklik-keys", b64_keys)
    assert res_ok["ok"] is True
    assert res_ok["cancelled"] is False
    assert Path(res_ok["path"]) == target_keys
    assert target_keys.read_bytes() == raw_keys
    assert win.dialog_calls[0][0] == _FakeWebViewModule.SAVE_DIALOG
    assert win.dialog_calls[0][1]["save_filename"] == "backup.otklik-keys"

    # 2. Отмена диалога сохранения пользователем
    win.dialog_result = None
    res_cancel = api.save_file("resume.docx", b64_keys)
    assert res_cancel == {"ok": False, "cancelled": True, "path": None}

    # 3. Fallback в Загрузки при сбое диалога + data-URI + защита от path traversal
    win.dialog_error = RuntimeError("dialog unavailable")
    docx_bytes = b"PK\x03\x04fake-docx-content"
    data_uri = (
        "data:application/vnd.openxmlformats-officedocument.wordprocessingml.document;base64,"
        + base64.b64encode(docx_bytes).decode("ascii")
    )
    res_fb1 = api.save_file("../../resume:v4?.docx", data_uri)
    assert res_fb1["ok"] is True
    assert res_fb1["fallback"] == "downloads"
    saved1 = Path(res_fb1["path"])
    assert saved1.parent == tmp_path / "downloads"
    assert saved1.name == "resume_v4_.docx"
    assert saved1.read_bytes() == docx_bytes

    # Повторное сохранение того же имени не перезаписывает первый файл
    res_fb2 = api.save_file("resume_v4_.docx", data_uri)
    assert res_fb2["ok"] is True
    saved2 = Path(res_fb2["path"])
    assert saved2.name == "resume_v4_ (1).docx"
    assert saved2.read_bytes() == docx_bytes

    # 4. Некорректный base64 возвращает структурированную ошибку без исключения
    res_bad = api.save_file("broken.docx", "!!!not-base64!!!")
    assert res_bad["ok"] is False
    assert "error" in res_bad
    assert sanitize_download_filename("   ...  ") == "download.bin"


def test_tray_app_focuses_active_native_window_and_closes_on_shutdown(tmp_path: Path) -> None:
    srv = create_setup_server(tmp_path, port=0)
    try:
        app = DesktopTrayApp(
            tmp_path,
            server=srv,
            url=f"http://127.0.0.1:{srv.server_address[1]}",
            headless_no_tray=True,
            minimized=True,
        )
        ctrl = NativeWebViewController("http://127.0.0.1:8123", webview_module=_FakeWebViewModule())
        win = _FakeWebViewWindow("Отклик", "http://127.0.0.1:8123", {})
        ctrl._window = win
        ctrl._running = True
        app._native_controller = ctrl

        # MENU_OPEN поднимает существующее нативное окно, не запуская внешний браузер
        th = app.handle_menu_command(MENU_OPEN)
        assert th is not None
        th.join(timeout=2.0)
        assert win.show_calls == 1

        # Завершение приложения закрывает нативное окно
        app.request_shutdown("test_exit")
        assert win.destroyed is True
        app.cleanup()
    finally:
        try:
            srv.server_close()
        except Exception:
            pass

    # Имя IPC-окна детерминировано и зависит от папки проекта
    assert get_ipc_window_name(tmp_path) == get_ipc_window_name(tmp_path)
    assert get_ipc_window_name(tmp_path) != get_ipc_window_name(tmp_path / "other")
    assert notify_existing_instance_show(tmp_path, platform_name="linux") is False


def test_send_desktop_notification_tray_powershell_sound_and_guards() -> None:
    calls: list[tuple[str, str, str]] = []
    sound_calls = {"n": 0}

    # 1. Канал трея в приоритете: PowerShell fallback не вызывается
    ok_tray = send_desktop_notification(
        "Отклик",
        "Найдено 5 новых вакансий",
        play_sound=True,
        platform_name="win32",
        tray_notify_fn=lambda t, m: (calls.append(("tray", t, m)) or True),
        powershell_notify_fn=lambda t, m: (calls.append(("ps", t, m)) or True),
        sound_fn=lambda: sound_calls.__setitem__("n", sound_calls["n"] + 1),
    )
    assert ok_tray is True
    assert calls == [("tray", "Отклик", "Найдено 5 новых вакансий")]
    assert sound_calls["n"] == 1

    # 2. При недоступности трея -> fallback на PowerShell Toast; при play_sound=False звука нет
    calls.clear()
    ok_ps = send_desktop_notification(
        "Отклик",
        "Найдено 3 новые вакансии",
        play_sound=False,
        platform_name="win32",
        tray_notify_fn=lambda _t, _m: False,
        powershell_notify_fn=lambda t, m: (calls.append(("ps", t, m)) or True),
        sound_fn=lambda: sound_calls.__setitem__("n", sound_calls["n"] + 1),
    )
    assert ok_ps is True
    assert calls == [("ps", "Отклик", "Найдено 3 новые вакансии")]
    assert sound_calls["n"] == 1

    # 3. Зарегистрированный глобальный tray notifier работает и чисто снимается
    reg_calls: list[tuple[str, str]] = []

    def _tray_cb(title: str, msg: str) -> bool:
        reg_calls.append((title, msg))
        return True

    register_tray_notifier(_tray_cb)
    try:
        assert (
            send_desktop_notification(
                "Отклик",
                "Проверка",
                platform_name="win32",
                allow_in_tests=True,
            )
            is True
        )
        assert reg_calls == [("Отклик", "Проверка")]
    finally:
        unregister_tray_notifier(_tray_cb)

    # 4. Безопасный no-op на не-Windows и в тестовой среде (PYTEST_CURRENT_TEST)
    assert (
        send_desktop_notification(
            "Отклик",
            "Linux",
            platform_name="linux",
            tray_notify_fn=lambda _t, _m: (_ for _ in ()).throw(AssertionError("не должно вызываться")),
        )
        is False
    )
    assert (
        send_desktop_notification(
            "Отклик",
            "Test guard",
            platform_name="win32",
            env={"PYTEST_CURRENT_TEST": "tests/test_v42_desktop_native.py::test"},
        )
        is False
    )
    assert send_desktop_notification("Отклик", "   ", platform_name="win32", allow_in_tests=True) is False


def test_powershell_toast_uses_create_no_window_and_env_escaping() -> None:
    captured: list[tuple[list[str], dict[str, Any]]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> Any:
        captured.append((cmd, kwargs))
        return SimpleNamespace(returncode=0)

    ok = _send_powershell_toast(
        'Отклик <"Test">',
        "Найдено 7 новых вакансий & бонус",
        run_fn=_fake_run,
    )
    assert ok is True
    assert len(captured) == 1
    cmd, kwargs = captured[0]
    assert cmd[0] == "powershell.exe"
    assert "-WindowStyle" in cmd and "Hidden" in cmd
    assert kwargs["creationflags"] == 0x08000000
    assert kwargs["env"]["OTKLIK_TOAST_TITLE"] == 'Отклик <"Test">'
    assert kwargs["env"]["OTKLIK_TOAST_MESSAGE"] == "Найдено 7 новых вакансий & бонус"
    # Заголовок и текст не интерполируются прямо в текст команды PowerShell
    assert "Найдено 7 новых вакансий" not in cmd[-1]


def test_play_notification_sound_is_non_blocking() -> None:
    done = threading.Event()

    def _slow_beep() -> None:
        time.sleep(0.25)
        done.set()

    t0 = time.monotonic()
    ok = play_notification_sound(platform_name="win32", sound_fn=_slow_beep, non_blocking=True)
    elapsed = time.monotonic() - t0
    assert ok is True
    assert elapsed < 0.1
    assert done.wait(timeout=2.0)


def test_notify_collection_finished_rules_and_russian_plurals() -> None:
    sent: list[tuple[str, str, bool]] = []

    def _fake_sender(title: str, message: str, play_sound: bool) -> bool:
        sent.append((title, message, play_sound))
        return True

    # При 0, отрицательных числах и bool уведомление не спамит
    assert notify_collection_finished(0, notify_desktop=True, notify_fn=_fake_sender) is False
    assert notify_collection_finished(-5, notify_desktop=True, notify_fn=_fake_sender) is False
    assert notify_collection_finished(False, notify_desktop=True, notify_fn=_fake_sender) is False
    assert sent == []

    # При notify_desktop=False молчит даже при новых вакансиях
    assert notify_collection_finished(12, notify_desktop=False, play_sound=True, notify_fn=_fake_sender) is False
    assert sent == []

    # При > 0 отправляет понятное русское сообщение и пробрасывает play_sound
    assert notify_collection_finished(5, notify_desktop=True, play_sound=True, notify_fn=_fake_sender) is True
    assert sent == [(COLLECTION_FINISHED_TITLE, "Найдено 5 новых вакансий", True)]

    assert format_new_matches_message(1) == "Найдена 1 новая вакансия"
    assert format_new_matches_message(2) == "Найдено 2 новые вакансии"
    assert format_new_matches_message(4) == "Найдено 4 новые вакансии"
    assert format_new_matches_message(5) == "Найдено 5 новых вакансий"
    assert format_new_matches_message(11) == "Найдено 11 новых вакансий"
    assert format_new_matches_message(14) == "Найдено 14 новых вакансий"
    assert format_new_matches_message(21) == "Найдена 21 новая вакансия"
    assert format_new_matches_message(23) == "Найдено 23 новые вакансии"


def test_otklik_bat_requirements_sync_syntax_and_no_unescaped_ampersand() -> None:
    bat_path = REPO_ROOT / "Otklik_App.bat"
    raw = bat_path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("ascii")
    assert all(ord(ch) < 128 for ch in text)

    # Автообновление существующего venv по requirements.txt без зависаний
    assert "requirements.txt" in text
    assert ".requirements.synced" in text
    assert "fc /b" in text
    assert "--no-input" in text
    assert 'start "" "%APP_DIR%\\.venv\\Scripts\\pythonw.exe" "%APP_DIR%\\launch_otklik.pyw" %*' in text
    assert "exit /b 0" in text

    # Проверка меток goto -> :label и баланса скобок
    labels = {m.group(1).lower() for m in re.finditer(r"(?m)^\s*:([A-Za-z0-9_]+)\s*$", text)}
    for goto_match in re.finditer(r"(?i)\bgoto\s+([A-Za-z0-9_]+)\b", text):
        target = goto_match.group(1).lower()
        assert target in labels, f"Метка :{target} не найдена в Otklik_App.bat"

    # Все вхождения '&' должны быть исключительно частью перенаправления '2>&1' (никаких неэкранированных '&')
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped_redir = re.sub(r"2>&1", "", line)
        assert "&" not in stripped_redir, f"Найден неэкранированный '&' в строке {lineno}: {line!r}"

    # Парность круглых скобок по всему файлу (вне кавычек)
    depth = 0
    for lineno, line in enumerate(text.splitlines(), start=1):
        in_quotes = False
        for ch in line:
            if ch == '"':
                in_quotes = not in_quotes
            elif not in_quotes:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    assert depth >= 0, f"Лишняя закрывающая ')' в строке {lineno}"
    assert depth == 0, "Незакрытая '(' в Otklik_App.bat"

    # requirements.txt содержит pywebview>=5.0
    reqs = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"(?m)^pywebview>=5\.0\s*$", reqs)


def test_launcher_cli_has_no_native_flag_and_safe_import() -> None:
    path = REPO_ROOT / "launch_otklik.pyw"
    loader = importlib.machinery.SourceFileLoader("launch_otklik_v42_mod", str(path))
    spec = importlib.util.spec_from_file_location("launch_otklik_v42_mod", path, loader=loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    parser = mod.build_arg_parser()
    args_default = parser.parse_args([])
    assert args_default.no_native is False
    args_fallback = parser.parse_args(["--no-native", "--minimized"])
    assert args_fallback.no_native is True
    assert args_fallback.minimized is True


def test_second_instance_wakes_native_window_via_ipc_before_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import desktop.tray_app as tray_mod
    from desktop.single_instance import RuntimeInfo

    fake_info = RuntimeInfo(
        pid=4242,
        port=18765,
        url="http://127.0.0.1:18765",
        started_at="2026-12-22T00:00:00+00:00",
    )

    class _FakeGuard:
        def __init__(self, _base_dir: Path) -> None:
            pass

        def acquire(self) -> bool:
            return False

        def find_existing_instance(self, **_kw: Any) -> RuntimeInfo:
            return fake_info

    monkeypatch.setattr(tray_mod, "SingleInstanceGuard", _FakeGuard)
    monkeypatch.setattr(
        tray_mod,
        "probe_clipper_ping",
        lambda _url, **_kw: (True, {"ok": True, "app": "Otklik", "version": "4.3.0"}),
    )
    monkeypatch.setattr(tray_mod, "is_running_instance_outdated", lambda _info, _dir: False)

    # 1. IPC ответил True -> повторное окно Edge НЕ открывается
    fallback_calls: list[tuple[str, bool, bool]] = []
    native_host_calls: list[str] = []
    monkeypatch.setattr(tray_mod, "notify_existing_instance_show", lambda _p: True)
    monkeypatch.setattr(tray_mod, "focus_native_window_by_title", lambda *_a, **_kw: False)
    monkeypatch.setattr(
        tray_mod,
        "open_desktop_window",
        lambda url, **_kw: (native_host_calls.append(url) or "pywebview"),
    )
    monkeypatch.setattr(
        tray_mod,
        "open_app_window",
        lambda url, prefer_tab=False, clean_flags=False, **_kw: (
            fallback_calls.append((url, prefer_tab, clean_flags)) or "app_window"
        ),
    )
    assert tray_mod.run_desktop_app(tmp_path, minimized=False) == 0
    assert fallback_calls == []
    assert native_host_calls == []

    # 2. IPC не ответил, но нативное окно фокусируется по заголовку -> Edge НЕ открывается
    monkeypatch.setattr(tray_mod, "notify_existing_instance_show", lambda _p: False)
    monkeypatch.setattr(tray_mod, "focus_native_window_by_title", lambda *_a, **_kw: True)
    assert tray_mod.run_desktop_app(tmp_path, minimized=False, use_native_window=True) == 0
    assert fallback_calls == []
    assert native_host_calls == []

    # 3. IPC и поиск окна вернули False при use_native_window=True -> поднимается pywebview-хост, а НЕ msedge
    monkeypatch.setattr(tray_mod, "focus_native_window_by_title", lambda *_a, **_kw: False)
    monkeypatch.setattr(tray_mod, "select_window_backend", lambda **_kw: "pywebview")
    assert tray_mod.run_desktop_app(tmp_path, minimized=False, use_native_window=True) == 0
    assert native_host_calls == ["http://127.0.0.1:18765"]
    assert fallback_calls == []

    # 4. При use_native_window=False (--no-native) -> fallback открывает очищенный Edge (--app с clean_flags=True)
    assert tray_mod.run_desktop_app(tmp_path, minimized=False, use_native_window=False) == 0
    assert fallback_calls == [("http://127.0.0.1:18765", False, True)]


def test_outdated_and_zombie_instance_restarts_into_fresh_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import desktop.tray_app as tray_mod
    from desktop.single_instance import RuntimeInfo, is_running_instance_outdated

    stale_info = RuntimeInfo(
        pid=99999,
        port=54321,
        url="http://127.0.0.1:54321",
        started_at="2026-12-22T00:00:00+00:00",
    )

    # Пустой ответ версии трактуется как устаревший/невалидный экземпляр
    assert (
        is_running_instance_outdated(
            stale_info,
            tmp_path,
            expected_version="4.3.0",
            expected_web_hash="abc123",
            fingerprint_fn=lambda _u: {"version": "", "web_dist_hash": ""},
        )
        is True
    )

    events: list[str] = []

    class _ReplacingGuard:
        def __init__(self, _base_dir: Path) -> None:
            self._acquired = False

        def acquire(self) -> bool:
            return self._acquired

        def find_existing_instance(self, **_kw: Any) -> RuntimeInfo:
            return stale_info

        def wait_and_acquire(self, **_kw: Any) -> bool:
            events.append("wait_and_acquire")
            self._acquired = True
            return True

        def release(self) -> None:
            events.append("release")
            self._acquired = False

    monkeypatch.setattr(tray_mod, "SingleInstanceGuard", _ReplacingGuard)
    monkeypatch.setattr(
        tray_mod,
        "probe_clipper_ping",
        lambda _url, **_kw: (True, {"ok": True, "app": "Otklik", "version": "4.2.0"}),
    )
    monkeypatch.setattr(tray_mod, "is_running_instance_outdated", lambda _info, _dir: True)
    monkeypatch.setattr(
        tray_mod,
        "stop_existing_instance",
        lambda _info, _dir, **_kw: (events.append("stop_existing") or True),
    )
    monkeypatch.setattr(
        tray_mod,
        "notify_existing_instance_show",
        lambda _dir: (_ for _ in ()).throw(AssertionError("нельзя будить погашенный экземпляр")),
    )
    monkeypatch.setattr(
        tray_mod,
        "open_app_window",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("нельзя открывать Edge на старый порт")),
    )

    def _on_ready(app: DesktopTrayApp, info: RuntimeInfo) -> None:
        events.append(f"fresh_server_ready:{info.port}")
        app.request_shutdown("test_restart_ok")

    rc = tray_mod.run_desktop_app(
        tmp_path,
        minimized=True,
        headless_no_tray=True,
        use_native_window=False,
        enable_telegram_poller=False,
        on_ready=_on_ready,
    )
    assert rc == 0
    assert events[0] == "stop_existing"
    assert events[1] == "wait_and_acquire"
    assert any(ev.startswith("fresh_server_ready:") for ev in events)
    assert "release" in events


def test_tray_show_notification_and_registration_lifecycle(tmp_path: Path) -> None:
    import ctypes

    from desktop.notifications import get_registered_tray_notifier

    srv = create_setup_server(tmp_path, port=0)
    try:
        app = DesktopTrayApp(
            tmp_path,
            server=srv,
            url=f"http://127.0.0.1:{srv.server_address[1]}",
            headless_no_tray=True,
            minimized=True,
        )

        class _FakeNID(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_uint32),
                ("hWnd", ctypes.c_void_p),
                ("uID", ctypes.c_uint32),
                ("uFlags", ctypes.c_uint32),
                ("uCallbackMessage", ctypes.c_uint32),
                ("hIcon", ctypes.c_void_p),
                ("szTip", ctypes.c_wchar * 128),
                ("szInfoTitle", ctypes.c_wchar * 64),
                ("szInfo", ctypes.c_wchar * 256),
                ("dwInfoFlags", ctypes.c_uint32),
            ]

        sent_calls: list[tuple[int, str, str, int]] = []

        class _FakeShell32:
            def Shell_NotifyIconW(self, msg_code: int, nid_ptr: Any) -> int:
                nid = nid_ptr._obj
                sent_calls.append((msg_code, nid.szInfoTitle, nid.szInfo, nid.dwInfoFlags))
                return 1

        app._win32 = {
            "ctypes": ctypes,
            "NOTIFYICONDATAW": _FakeNID,
            "shell32": _FakeShell32(),
        }
        app._hwnd = 12345
        app._hicon = 1

        assert app._add_tray_icon(retries=1, delay=0.0) is True
        assert get_registered_tray_notifier() == app.show_notification

        assert app.show_notification("Отклик - новая подборка", "Найдено 4 новые вакансии", silent=True) is True
        assert sent_calls[-1][0] == 1  # NIM_MODIFY
        assert sent_calls[-1][1] == "Отклик - новая подборка"
        assert sent_calls[-1][2] == "Найдено 4 новые вакансии"
        assert sent_calls[-1][3] == (0x00000001 | 0x00000010)  # NIIF_INFO | NIIF_NOSOUND

        app._remove_tray_icon()
        assert get_registered_tray_notifier() is None
        app.cleanup()
    finally:
        try:
            srv.server_close()
        except Exception:
            pass


def test_v42_stream3_files_hygiene() -> None:
    files = [
        REPO_ROOT / "desktop" / "__init__.py",
        REPO_ROOT / "desktop" / "browser_window.py",
        REPO_ROOT / "desktop" / "notifications.py",
        REPO_ROOT / "desktop" / "single_instance.py",
        REPO_ROOT / "desktop" / "tray_app.py",
        REPO_ROOT / "launch_otklik.pyw",
        REPO_ROOT / "Otklik_App.bat",
        REPO_ROOT / "tests" / "test_v42_desktop_native.py",
    ]
    user_path_re = re.compile(r"[A-Za-z]:[\\/]+Us" + "ers[\\/]+", re.IGNORECASE)
    todo_re = re.compile(r"\bTO" + r"DO\b")
    for path in files:
        content = path.read_text(encoding="utf-8")
        assert "\u2014" not in content, f"Найдено длинное тире в {path}"
        assert "\u2013" not in content, f"Найдено среднее тире в {path}"
        assert not user_path_re.search(content), f"Найден личный путь в {path}"
        assert not todo_re.search(content), f"Найден маркер недоделки в {path}"
        assert not any(0x1F000 <= ord(ch) <= 0x1FAFF for ch in content), f"Найдено эмодзи в {path}"
