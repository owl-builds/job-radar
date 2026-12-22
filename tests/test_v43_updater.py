"""Оффлайн-тесты модуля автообновления Отклик v4.3.0, API /api/v4/updates/* и дедупликации навыков."""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from job_radar.db import VacancyDB
from job_radar.gui_setup import create_setup_server
from job_radar.updater import (
    CACHE_TTL_SEC,
    GitCheckoutBlockedError,
    UpdaterError,
    apply_extracted_tree,
    check_for_updates,
    clear_update_cache,
    create_pre_update_backup,
    dismiss_update_version,
    is_allowed_download_url,
    is_git_checkout,
    is_newer_version,
    parse_semver,
    parse_sha256sums,
    prepare_and_apply_update,
    validate_and_extract_zip,
    verify_file_sha256,
)
from job_radar.v4_api import handle_v4_get, handle_v4_post
from job_radar.v4_intel.resume_tailor import (
    _build_deterministic_audit_edits,
    build_honesty_guard_context,
    extract_profile_facts,
)


def _build_valid_release_zip(zip_path: Path, *, version: str = "4.4.0", extra_files: dict[str, bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("job_radar/__init__.py", f'__version__ = "{version}"\n'.encode())
        zf.writestr("job_radar/web_dist/index.html", b"<!doctype html><title>Otklik</title>")
        zf.writestr("requirements.txt", b"requests>=2.32.0\nnewpkg>=1.0.0\n")
        if extra_files:
            for name, content in extra_files.items():
                zf.writestr(name, content)
    raw = buf.getvalue()
    zip_path.write_bytes(raw)
    return raw


def _make_release_payload(
    *,
    tag: str = "v4.4.0",
    asset_name: str = "Otklik-v4.4.0.zip",
    asset_url: str = "https://github.com/owl-builds/job-radar/releases/download/v4.4.0/Otklik-v4.4.0.zip",
    sha_url: str = "https://github.com/owl-builds/job-radar/releases/download/v4.4.0/SHA256SUMS.txt",
    body: str = "- Новое автообновление\n- Исправлен поиск",
) -> dict[str, Any]:
    assets: list[dict[str, Any]] = [
        {"name": asset_name, "browser_download_url": asset_url, "size": 123456}
    ]
    if sha_url:
        assets.append({"name": "SHA256SUMS.txt", "browser_download_url": sha_url, "size": 90})
    return {
        "tag_name": tag,
        "html_url": f"https://github.com/owl-builds/job-radar/releases/tag/{tag}",
        "body": body,
        "assets": assets,
    }


def _http_json(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return int(exc.code), json.loads(exc.read().decode("utf-8"))


def test_semver_cache_and_dismiss(tmp_path: Path) -> None:
    clear_update_cache()
    assert parse_semver("v4.3.0") == (4, 3, 0)
    assert parse_semver("4.10.2") == (4, 10, 2)
    assert is_newer_version("v4.3.0", "4.2.0") is True
    assert is_newer_version("4.3.0", "v4.3.0") is False
    assert is_newer_version("v4.2.9", "4.3.0") is False

    calls = 0
    current_time = 1_700_000_000.0

    def fake_fetch(_url: str, headers: dict[str, str], timeout: float) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        assert headers["User-Agent"] == "Otklik-Updater/4.3.0"
        assert timeout == 6.0
        return _make_release_payload(tag="v4.4.0", body="- Улучшен интерфейс")

    # 1. Первый вызов идёт в сеть (через mock)
    st1 = check_for_updates(
        tmp_path,
        current_version="4.3.0",
        fetch_fn=fake_fetch,
        now_fn=lambda: current_time,
    )
    assert calls == 1
    assert st1["ok"] is True
    assert st1["update_available"] is True
    assert st1["dismissed"] is False
    assert st1["latest_version"] == "4.4.0"
    assert st1["can_auto_apply"] is True

    # 2. Повторный вызов через 1 час берётся из кэша (память)
    st2 = check_for_updates(
        tmp_path,
        current_version="4.3.0",
        fetch_fn=fake_fetch,
        now_fn=lambda: current_time + 3600,
    )
    assert calls == 1
    assert st2["latest_version"] == "4.4.0"

    # 3. После сброса кэша в памяти данные читаются из .update_state.json
    clear_update_cache(tmp_path)
    st3 = check_for_updates(
        tmp_path,
        current_version="4.3.0",
        fetch_fn=fake_fetch,
        now_fn=lambda: current_time + 7200,
    )
    assert calls == 1
    assert st3["latest_version"] == "4.4.0"

    # 4. Dismiss скрывает только текущую новую версию v4.4.0
    assert dismiss_update_version(tmp_path, "v4.4.0") == "4.4.0"
    st4 = check_for_updates(
        tmp_path,
        current_version="4.3.0",
        fetch_fn=fake_fetch,
        now_fn=lambda: current_time + 7300,
    )
    assert st4["update_available"] is True
    assert st4["dismissed"] is True

    # 5. Выход следующей версии v4.5.0 снова показывает плашку (и force=True обходит кэш)
    def fake_fetch_next(_url: str, _headers: dict[str, str], _timeout: float) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return _make_release_payload(tag="v4.5.0")

    st5 = check_for_updates(
        tmp_path,
        force=True,
        current_version="4.3.0",
        fetch_fn=fake_fetch_next,
        now_fn=lambda: current_time + 7400,
    )
    assert calls == 2
    assert st5["latest_version"] == "4.5.0"
    assert st5["dismissed"] is False

    # 6. По истечении 24 часов кэш обновляется автоматически даже при force=False
    check_for_updates(
        tmp_path,
        force=False,
        current_version="4.3.0",
        fetch_fn=fake_fetch_next,
        now_fn=lambda: current_time + 7400 + CACHE_TTL_SEC + 10,
    )
    assert calls == 3


def test_domain_allowlist_and_zip_slip_protection(tmp_path: Path) -> None:
    assert is_allowed_download_url("https://github.com/owl-builds/job-radar/releases/download/v4.3.0/Otklik-v4.3.0.zip")
    assert is_allowed_download_url("https://objects.githubusercontent.com/github-production-release-asset/12345")

    bad_urls = (
        "http://github.com/owl-builds/job-radar/releases/download/v4.3.0/a.zip",
        "https://evil.example.com/Otklik-v4.3.0.zip",
        "https://github.com.evil.example/a.zip",
        "https://user:pass@github.com/a.zip",
        "https://github.com:8443/a.zip",
        "file:///etc/passwd",
        "",
    )
    for bad in bad_urls:
        assert is_allowed_download_url(bad) is False, f"URL должен быть отклонён: {bad}"

    # Подменённый URL в release_meta отклоняется
    evil_meta = _make_release_payload(asset_url="https://evil.example.com/Otklik-v4.4.0.zip")
    with pytest.raises(UpdaterError, match="github.com"):
        prepare_and_apply_update(tmp_path, current_version="4.3.0", release_meta=evil_meta, spawn_helper=False)

    # Zip Slip с ../evil.py
    slip_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(slip_zip, "w") as zf:
        zf.writestr("../evil.py", b"print('pwn')")
    with pytest.raises(UpdaterError, match="Zip Slip"):
        validate_and_extract_zip(slip_zip, tmp_path / "out_slip")

    # Абсолютный путь в ZIP
    abs_zip = tmp_path / "abs.zip"
    with zipfile.ZipFile(abs_zip, "w") as zf:
        zf.writestr("/Windows/System32/evil.dll", b"bad")
    with pytest.raises(UpdaterError, match="абсолютный путь"):
        validate_and_extract_zip(abs_zip, tmp_path / "out_abs")


def test_sha256_verification_valid_and_tampered(tmp_path: Path) -> None:
    zip_path = tmp_path / "Otklik-v4.4.0.zip"
    raw = _build_valid_release_zip(zip_path, version="4.4.0")
    good_sha = hashlib.sha256(raw).hexdigest()
    sums_txt = f"{good_sha}  Otklik-v4.4.0.zip\n"

    assert parse_sha256sums(sums_txt, "Otklik-v4.4.0.zip") == good_sha
    assert verify_file_sha256(zip_path, good_sha) is True

    # Валидный SHA проходит подготовку обновления
    target_dir = tmp_path / "app"
    target_dir.mkdir()
    (target_dir / "config.yaml").write_text("version: 2\n", encoding="utf-8")

    def fake_dl_file(_url: str, dest: Path, _headers: dict[str, str], _timeout: float) -> None:
        dest.write_bytes(raw)

    res = prepare_and_apply_update(
        target_dir,
        current_version="4.3.0",
        release_meta=_make_release_payload(),
        download_file_fn=fake_dl_file,
        download_text_fn=lambda _u, _h, _t: sums_txt,
        spawn_helper=False,
    )
    assert res["ok"] is True
    assert res["status"] == "applying"
    assert Path(res["backup_dir"]).is_dir()
    assert Path(res["helper_path"]).is_file()

    # Изменение 1 байта отклоняется проверкой SHA-256
    tampered = bytearray(raw)
    tampered[0] ^= 0x01

    def fake_dl_tampered(_url: str, dest: Path, _headers: dict[str, str], _timeout: float) -> None:
        dest.write_bytes(bytes(tampered))

    with pytest.raises(UpdaterError, match="SHA-256"):
        prepare_and_apply_update(
            target_dir,
            current_version="4.3.0",
            release_meta=_make_release_payload(),
            download_file_fn=fake_dl_tampered,
            download_text_fn=lambda _u, _h, _t: sums_txt,
            spawn_helper=False,
        )


def test_git_checkout_blocks_auto_apply(tmp_path: Path) -> None:
    clear_update_cache()
    (tmp_path / ".git").mkdir()
    assert is_git_checkout(tmp_path) is True

    st = check_for_updates(
        tmp_path,
        force=True,
        current_version="4.3.0",
        fetch_fn=lambda _u, _h, _t: _make_release_payload(tag="v4.4.0"),
    )
    assert st["update_available"] is True
    assert st["can_auto_apply"] is False
    assert st["reason"] == "git_repo"
    assert "git pull" in st["block_reason"]

    with pytest.raises(GitCheckoutBlockedError, match="git pull"):
        prepare_and_apply_update(
            tmp_path,
            current_version="4.3.0",
            release_meta=_make_release_payload(tag="v4.4.0"),
            spawn_helper=False,
        )


def test_apply_preserves_user_data_and_rotates_backups(tmp_path: Path) -> None:
    app_dir = tmp_path / "install"
    (app_dir / "job_radar" / "web_dist").mkdir(parents=True)
    (app_dir / "profiles").mkdir(parents=True)
    (app_dir / ".venv").mkdir(parents=True)

    # Исходные пользовательские файлы, которые НЕЛЬЗЯ трогать
    (app_dir / ".env").write_text("GEMINI_API_KEY=secret_keep_me\n", encoding="utf-8")
    (app_dir / "config.yaml").write_text("tz_offset_hours: 5\n", encoding="utf-8")
    (app_dir / "my.otklik-keys").write_text("ENCRYPTED_KEYS", encoding="utf-8")
    (app_dir / "profiles" / "mine.local.yaml").write_text("name: MyTrack\n", encoding="utf-8")
    (app_dir / "resume_user.pdf").write_bytes(b"%PDF-1.4 USER")
    (app_dir / "requirements.txt").write_text("requests>=2.32.0\n", encoding="utf-8")
    (app_dir / ".venv" / ".requirements.synced").write_text("requests>=2.32.0\n", encoding="utf-8")
    (app_dir / "job_radar" / "__init__.py").write_text('__version__ = "4.3.0"\n', encoding="utf-8")
    (app_dir / "job_radar" / "web_dist" / "index.html").write_text("old", encoding="utf-8")

    db = VacancyDB(app_dir / "vacancies.db")
    db.upsert_vacancy(
        {
            "profile_id": "mine",
            "source": "hh",
            "external_id": "keep_1",
            "title": "Keep Me Vacancy",
            "company": "Keep Corp",
            "url": "https://hh.ru/vacancy/1",
            "status": "matched",
            "score": 90,
        }
    )

    # Бэкапы: создаём 4 подряд, должно остаться строго 3
    for _ in range(4):
        create_pre_update_backup(app_dir, "4.3.0", max_backups=3)
        time.sleep(0.01)
    backups = sorted(p for p in (app_dir / ".backups").iterdir() if p.is_dir())
    assert len(backups) == 3
    assert (backups[-1] / "vacancies.db").is_file()
    assert (backups[-1] / "config.yaml").is_file()
    assert (backups[-1] / ".env").is_file()

    # Архив обновления с попыткой перезаписать защищённые файлы
    zip_path = tmp_path / "update.zip"
    _build_valid_release_zip(
        zip_path,
        version="4.4.0",
        extra_files={
            ".env": b"OVERWRITE_BAD",
            "config.yaml": b"OVERWRITE_BAD",
            "vacancies.db": b"OVERWRITE_BAD",
            "my.otklik-keys": b"OVERWRITE_BAD",
            "profiles/mine.local.yaml": b"OVERWRITE_BAD",
            "profiles/example_universal.yaml": b"name: UpdatedTemplate\n",
            "resume_user.pdf": b"OVERWRITE_BAD",
        },
    )
    extracted = validate_and_extract_zip(zip_path, tmp_path / "ext")
    res = apply_extracted_tree(extracted, app_dir)
    assert res["updated_files"] >= 3
    assert res["requirements_changed"] is True

    # Код обновился, маркер зависимостей удалён
    assert '4.4.0' in (app_dir / "job_radar" / "__init__.py").read_text(encoding="utf-8")
    assert "Otklik" in (app_dir / "job_radar" / "web_dist" / "index.html").read_text(encoding="utf-8")
    assert "UpdatedTemplate" in (app_dir / "profiles" / "example_universal.yaml").read_text(encoding="utf-8")
    assert not (app_dir / ".venv" / ".requirements.synced").exists()

    # Все пользовательские данные остались нетронутыми
    assert (app_dir / ".env").read_text(encoding="utf-8") == "GEMINI_API_KEY=secret_keep_me\n"
    assert (app_dir / "config.yaml").read_text(encoding="utf-8") == "tz_offset_hours: 5\n"
    assert (app_dir / "my.otklik-keys").read_text(encoding="utf-8") == "ENCRYPTED_KEYS"
    assert (app_dir / "profiles" / "mine.local.yaml").read_text(encoding="utf-8") == "name: MyTrack\n"
    assert (app_dir / "resume_user.pdf").read_bytes() == b"%PDF-1.4 USER"
    assert VacancyDB(app_dir / "vacancies.db").get_vacancy_by_url("https://hh.ru/vacancy/1") is not None


def test_updates_rest_endpoints_and_loopback_guard(tmp_path: Path) -> None:
    clear_update_cache()
    # Non-loopback запросы строго отклоняются 403
    g_res = handle_v4_get(
        "/api/v4/updates/status",
        base_dir=tmp_path,
        resolve_db_fn=lambda p: (VacancyDB(p / "vacancies.db"), p / "output"),
        resolve_profile_router_fn=lambda *_a, **_k: (None, None, None),  # type: ignore[return-value]
        client_ip="192.168.1.55",
    )
    assert g_res is not None and g_res[1] == 403

    p_res = handle_v4_post(
        "/api/v4/updates/dismiss",
        {"version": "4.4.0"},
        base_dir=tmp_path,
        resolve_db_fn=lambda p: (VacancyDB(p / "vacancies.db"), p / "output"),
        resolve_profile_router_fn=lambda *_a, **_k: (None, None, None),  # type: ignore[return-value]
        client_ip="10.0.0.5",
    )
    assert p_res is not None and p_res[1] == 403

    # HTTP-маршруты на локальном сервере
    (tmp_path / ".git").mkdir()
    srv = create_setup_server(tmp_path, port=0)
    port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        with patch(
            "job_radar.updater._default_fetch_json",
            return_value=_make_release_payload(tag="v4.4.0"),
        ):
            code, st = _http_json(f"{base_url}/api/v4/updates/status?force=1")
            assert code == 200
            assert st["ok"] is True
            assert st["update_available"] is True
            assert st["can_auto_apply"] is False
            assert st["reason"] == "git_repo"

            d_code, d_res = _http_json(
                f"{base_url}/api/v4/updates/dismiss",
                method="POST",
                payload={"version": "4.4.0"},
            )
            assert d_code == 200
            assert d_res["ok"] is True

            _, st_after = _http_json(f"{base_url}/api/v4/updates/status?force=0")
            assert st_after["dismissed"] is True

            a_code, a_res = _http_json(
                f"{base_url}/api/v4/updates/apply",
                method="POST",
                payload={},
            )
            assert a_code == 400
            assert a_res["ok"] is False
            assert "git pull" in a_res["error"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_resume_tailor_deduplicates_synonymous_skill_word_order() -> None:
    resume_text = (
        "Опыт работы\n"
        "- Вела переговоры с поставщиками из Китая\n\n"
        "Ключевые навыки\n"
        "Закупки и ВЭД, Excel"
    )
    pf = extract_profile_facts(
        {
            "role": "Менеджер ВЭД",
            "bio": resume_text,
            "skill_tiers": {
                "hands_on_experience": ["Закупки и ВЭД", "ВЭД и закупки", "Excel", "Логистика"],
            },
        }
    )
    highlights = [
        {"skill": "ВЭД и закупки", "frequency": 5, "why": "Тест"},
        {"skill": "Логистика", "frequency": 4, "why": "Тест"},
        {"skill": "Закупки и ВЭД", "frequency": 3, "why": "Тест"},
    ]
    guard_ctx = build_honesty_guard_context(pf)
    edits = _build_deterministic_audit_edits(
        resume_text,
        pf,
        highlights,
        f"{resume_text}\nЗакупки и ВЭД\nЛогистика",
        guard_ctx,
    )
    kw_edits = [e for e in edits if e["category"] == "keywords"]
    assert kw_edits, "Ожидалась правка по добавлению действительно нового навыка 'Логистика'"
    after_low = kw_edits[0]["after"].lower()
    assert "логистика" in after_low
    assert "вэд и закупки" not in after_low
