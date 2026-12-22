"""Тесты зашифрованного экспорта и импорта API-ключей (.otklik-keys) в Отклик v4.1."""

from __future__ import annotations

import base64
import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest
import requests
import yaml

from job_radar import __version__
from job_radar.gui_setup import create_setup_server
from job_radar.keys_bundle import (
    BUNDLE_FORMAT,
    BUNDLE_ITERATIONS,
    BUNDLE_KDF,
    GENERIC_DECRYPT_ERROR,
    KeysBundleError,
    decrypt_payload,
    encrypt_payload,
    export_bundle,
    import_bundle,
    preview_bundle,
)
from job_radar.llm.router import get_dead_api_key_info, mark_dead_api_key, reset_session_dead_keys


def _flip_first_b64_byte(b64_str: str) -> str:
    raw = bytearray(base64.b64decode(b64_str))
    raw[0] ^= 0x01
    return base64.b64encode(bytes(raw)).decode("ascii")


def _write_sender_workspace(base: Path) -> None:
    (base / ".env").write_text(
        "\n".join(
            [
                "# Комментарий отправителя",
                "LLM_PROVIDER=gemini",
                "LLM_MODEL=gemini-3.5-flash-lite",
                "GEMINI_API_KEY=AIzaSyTestSenderKeyOne111, AIzaSyTestSenderKeyTwo222",
                "GROQ_API_KEY=gsk_test_sender_groq_key_999",
                "MISTRAL_API_KEY=mistral_test_sender_key_777",
                "OPENROUTER_API_KEY=sk-or-v1-sender-openrouter-888",
                "OLLAMA_BASE_URL=http://127.0.0.1:11434/v1",
                "OLLAMA_MODEL=qwen2.5:7b",
                "TELEGRAM_BOT_TOKEN=111222333:AAHSenderSecretBotToken",
                "TELEGRAM_CHAT_ID=900001111",
                "HH_ACCESS_TOKEN=secret_hh_oauth_token",
                "CUSTOM_PRIVATE_VAR=never_export_this_secret",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    profiles_dir = base / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    (profiles_dir / "sender_private.local.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "sender_private",
                "name": "Личный профиль отправителя",
                "bio": "СЕКРЕТНОЕ РЕЗЮМЕ ОТПРАВИТЕЛЯ +7 999 000 00 00",
                "email": "sender.private@example.invalid",
                "portfolio_url": "https://sender-secret.example.invalid",
                "projects_bank": "Секретный проект NDA-123",
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    (base / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "tz_offset_hours": 5,
                "active_profile_id": "sender_private",
                "llm": {
                    "primary": {
                        "provider": "gemini",
                        "model": "gemini-3.5-flash-lite",
                        "api_key_env": "GEMINI_API_KEY",
                        "base_url": "",
                        "rpm_limit": 12,
                        "timeout_sec": 40,
                        "temperature": 0.2,
                        "max_retries": 3,
                    },
                    "providers": [
                        {
                            "id": "primary",
                            "provider": "gemini",
                            "model": "gemini-3.5-flash-lite",
                            "api_key_env": "GEMINI_API_KEY",
                            "base_url": "",
                            "enabled": True,
                        },
                        {
                            "id": "backup_1",
                            "provider": "groq",
                            "model": "llama-3.1-8b-instant",
                            "api_key_env": "GROQ_API_KEY",
                            "base_url": "https://api.groq.com/openai/v1",
                            "enabled": True,
                        },
                    ],
                },
                "http": {
                    "timeout_sec": 22,
                    "max_workers": 4,
                    "per_host_delay_sec": 0.4,
                    "proxy": "http://user:pass@10.0.0.1:8080",
                },
                "delivery": {
                    "max_telegram_cards": 7,
                    "quiet_hours": [23, 7],
                    "health_alert_threshold": 4,
                    "export_limit": 1500,
                },
                "currency_rates": {"RUB": 1.0, "USD": 96.0},
                "profile_files": ["profiles/sender_private.local.yaml"],
                "profiles": [
                    {
                        "id": "inline_private",
                        "name": "Инлайн секрет",
                        "bio": "Личные данные не должны экспортироваться",
                    }
                ],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (base / "vacancies.db").write_bytes(b"SQLite format 3\x00dummy-private-db")


def test_encrypt_decrypt_roundtrip_and_envelope_format() -> None:
    payload = {
        "schema": 1,
        "llm_env": {"GEMINI_API_KEY": "AIzaSecret1,AIzaSecret2", "GROQ_API_KEY": "gsk_secret"},
        "telegram_env": {},
        "app_settings": {},
    }
    bundle_text = encrypt_payload(payload, "  otklik-4829-k7m2  ")
    envelope = json.loads(bundle_text)

    assert envelope["format"] == BUNDLE_FORMAT
    assert envelope["kdf"] == BUNDLE_KDF
    assert envelope["iterations"] == BUNDLE_ITERATIONS
    for fld in ("salt_b64", "nonce_b64", "ciphertext_b64", "mac_b64"):
        assert isinstance(envelope[fld], str) and len(envelope[fld]) > 10

    assert envelope["meta"]["app_version"] == __version__
    assert envelope["meta"]["created_at"].endswith("Z")
    # Ни один секрет и ни одно имя провайдера не присутствуют в открытом виде в зашифрованном JSON
    assert "AIzaSecret1" not in bundle_text
    assert "gsk_secret" not in bundle_text
    assert "GEMINI_API_KEY" not in bundle_text
    assert set(envelope["meta"].keys()) == {"created_at", "app_version"}

    decrypted, meta = decrypt_payload(bundle_text, "otklik-4829-k7m2")
    assert decrypted == payload
    assert meta["app_version"] == __version__


def test_passphrase_validation_and_tamper_resistance() -> None:
    payload = {"llm_env": {"GEMINI_API_KEY": "AIzaTestKey123456"}}

    with pytest.raises(KeysBundleError):
        encrypt_payload(payload, "   ")
    with pytest.raises(KeysBundleError):
        encrypt_payload(payload, "abc")

    bundle_text = encrypt_payload(payload, "strong-pass-123")

    # 1. Неверный пароль
    with pytest.raises(KeysBundleError, match=GENERIC_DECRYPT_ERROR):
        decrypt_payload(bundle_text, "wrong-pass-123")

    # 2. Изменение 1 байта ciphertext
    env_ct = json.loads(bundle_text)
    env_ct["ciphertext_b64"] = _flip_first_b64_byte(env_ct["ciphertext_b64"])
    with pytest.raises(KeysBundleError, match=GENERIC_DECRYPT_ERROR):
        decrypt_payload(json.dumps(env_ct), "strong-pass-123")

    # 3. Изменение 1 байта MAC
    env_mac = json.loads(bundle_text)
    env_mac["mac_b64"] = _flip_first_b64_byte(env_mac["mac_b64"])
    with pytest.raises(KeysBundleError, match=GENERIC_DECRYPT_ERROR):
        decrypt_payload(json.dumps(env_mac), "strong-pass-123")

    # 4. Изменение 1 байта salt или nonce
    env_salt = json.loads(bundle_text)
    env_salt["salt_b64"] = _flip_first_b64_byte(env_salt["salt_b64"])
    with pytest.raises(KeysBundleError, match=GENERIC_DECRYPT_ERROR):
        decrypt_payload(json.dumps(env_salt), "strong-pass-123")

    env_nonce = json.loads(bundle_text)
    env_nonce["nonce_b64"] = _flip_first_b64_byte(env_nonce["nonce_b64"])
    with pytest.raises(KeysBundleError, match=GENERIC_DECRYPT_ERROR):
        decrypt_payload(json.dumps(env_nonce), "strong-pass-123")

    # 5. Битый JSON
    with pytest.raises(KeysBundleError, match=GENERIC_DECRYPT_ERROR):
        decrypt_payload("{broken json", "strong-pass-123")


def test_default_export_allowlist_excludes_telegram_profile_and_private_env(tmp_path: Path) -> None:
    _write_sender_workspace(tmp_path)

    exported = export_bundle("otklik-2026-test", base_dir=tmp_path)
    assert exported["filename"].startswith("otklik-keys-")
    assert exported["filename"].endswith(".otklik-keys")

    summary = preview_bundle(exported["content"], "otklik-2026-test")
    assert summary["has_telegram"] is False
    assert summary["has_app_settings"] is False
    assert summary["gemini_keys_count"] == 2
    prov_map = {p["id"]: p["count"] for p in summary["llm_providers"]}
    assert prov_map["gemini"] == 2
    assert prov_map["groq"] == 1
    assert prov_map["mistral"] == 1
    assert prov_map["openrouter"] == 1
    assert prov_map["ollama"] == 1

    # Проверяем, что в preview нет ни одного реального секрета
    summary_json = json.dumps(summary, ensure_ascii=False)
    for forbidden in (
        "AIzaSyTestSenderKeyOne111",
        "gsk_test_sender_groq_key_999",
        "AAHSenderSecretBotToken",
        "sender.private@example.invalid",
        "NDA-123",
    ):
        assert forbidden not in summary_json

    # Расшифровываем и проверяем сам payload
    payload, _ = decrypt_payload(exported["content"], "otklik-2026-test")
    assert payload["telegram_env"] == {}
    assert payload["app_settings"] == {}
    assert "GEMINI_API_KEY" in payload["llm_env"]
    assert "GROQ_API_KEY" in payload["llm_env"]
    assert "MISTRAL_API_KEY" in payload["llm_env"]
    assert "OPENROUTER_API_KEY" in payload["llm_env"]
    assert "OLLAMA_BASE_URL" in payload["llm_env"]
    assert "OLLAMA_MODEL" in payload["llm_env"]
    assert "TELEGRAM_BOT_TOKEN" not in payload["llm_env"]
    assert "HH_ACCESS_TOKEN" not in payload["llm_env"]
    assert "CUSTOM_PRIVATE_VAR" not in payload["llm_env"]

    payload_dump = json.dumps(payload, ensure_ascii=False)
    assert "sender_private" not in payload_dump
    assert "СЕКРЕТНОЕ РЕЗЮМЕ" not in payload_dump
    assert "sender.private@example.invalid" not in payload_dump
    assert "10.0.0.1" not in payload_dump


def test_nondestructive_import_preserves_recipient_env_comments_telegram_and_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sender_dir = tmp_path / "sender"
    recipient_dir = tmp_path / "recipient"
    sender_dir.mkdir()
    recipient_dir.mkdir()
    _write_sender_workspace(sender_dir)

    # Готовим рабочее пространство получателя со своим Telegram, комментариями, профилем и БД
    recipient_env = recipient_dir / ".env"
    recipient_env.write_text(
        "\n".join(
            [
                "# Личные настройки получателя",
                "GEMINI_API_KEY=AIzaOldDeadRecipientKey",
                "# Свой Telegram получателя",
                "TELEGRAM_BOT_TOKEN=999888777:AAHRecipientOwnBot",
                "TELEGRAM_CHAT_ID=555444333",
                "RECIPIENT_CUSTOM_FLAG=keep_me",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    rec_profiles = recipient_dir / "profiles"
    rec_profiles.mkdir()
    rec_profile_file = rec_profiles / "dasha.local.yaml"
    rec_profile_text = yaml.safe_dump(
        {"id": "dasha", "name": "Профиль получателя", "bio": "Резюме получателя"},
        allow_unicode=True,
    )
    rec_profile_file.write_text(rec_profile_text, encoding="utf-8")
    (recipient_dir / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "tz_offset_hours": 3,
                "active_profile_id": "dasha",
                "llm": {
                    "primary": {
                        "provider": "gemini",
                        "model": "gemini-3.5-flash-lite",
                        "api_key_env": "GEMINI_API_KEY",
                    },
                    "providers": [
                        {
                            "id": "primary",
                            "provider": "gemini",
                            "model": "gemini-3.5-flash-lite",
                            "api_key_env": "GEMINI_API_KEY",
                            "base_url": "",
                            "enabled": True,
                        }
                    ],
                },
                "http": {"timeout_sec": 15, "proxy": "http://recipient-proxy:3128"},
                "profile_files": ["profiles/dasha.local.yaml"],
                "profiles": [],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    rec_db = recipient_dir / "vacancies.db"
    rec_db.write_bytes(b"recipient-vacancies-db-bytes")

    # Изолируем os.environ
    for k in (
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "MISTRAL_API_KEY",
        "OPENROUTER_API_KEY",
        "OLLAMA_BASE_URL",
        "OLLAMA_MODEL",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
    ):
        monkeypatch.delenv(k, raising=False)

    # Помечаем старый ключ мёртвым в LLM-роутере, чтобы проверить сброс при импорте
    reset_session_dead_keys()
    mark_dead_api_key("gemini", "AIzaOldDeadRecipientKey", "401 API_KEY_INVALID")
    assert get_dead_api_key_info("gemini", "AIzaOldDeadRecipientKey") is not None

    # Экспортируем всё (включая Telegram и app_settings), но при импорте включаем только LLM + app_settings
    bundle = export_bundle(
        "share-pass-99",
        base_dir=sender_dir,
        include_llm_keys=True,
        include_telegram=True,
        include_app_settings=True,
    )
    applied = import_bundle(
        bundle["content"],
        "share-pass-99",
        base_dir=recipient_dir,
        apply_llm_keys=True,
        apply_telegram=False,
        apply_app_settings=True,
    )

    assert applied["llm_keys_count"] >= 5
    assert applied["telegram_updated"] is False
    assert applied["settings_updated"] is True

    # Проверяем .env получателя: комментарии, порядок, Telegram и кастомная переменная целы, ключи обновились
    new_env_text = recipient_env.read_text(encoding="utf-8")
    assert "# Личные настройки получателя" in new_env_text
    assert "# Свой Telegram получателя" in new_env_text
    assert "TELEGRAM_BOT_TOKEN=999888777:AAHRecipientOwnBot" in new_env_text
    assert "TELEGRAM_CHAT_ID=555444333" in new_env_text
    assert "RECIPIENT_CUSTOM_FLAG=keep_me" in new_env_text
    assert "GEMINI_API_KEY=AIzaSyTestSenderKeyOne111,AIzaSyTestSenderKeyTwo222" in new_env_text
    assert "GROQ_API_KEY=gsk_test_sender_groq_key_999" in new_env_text
    assert new_env_text.index("# Личные настройки получателя") < new_env_text.index("# Свой Telegram получателя")

    # Проверяем os.environ и сброс реестра мёртвых ключей
    assert os.environ.get("GEMINI_API_KEY") == "AIzaSyTestSenderKeyOne111,AIzaSyTestSenderKeyTwo222"
    assert os.environ.get("GROQ_API_KEY") == "gsk_test_sender_groq_key_999"
    assert os.environ.get("TELEGRAM_BOT_TOKEN") is None
    assert get_dead_api_key_info("gemini", "AIzaOldDeadRecipientKey") is None

    # Проверяем config.yaml получателя: профиль, часовой пояс, прокси и БД не затронуты, а delivery/http/providers обновились
    cfg_after = yaml.safe_load((recipient_dir / "config.yaml").read_text(encoding="utf-8"))
    assert cfg_after["active_profile_id"] == "dasha"
    assert cfg_after["profile_files"] == ["profiles/dasha.local.yaml"]
    assert cfg_after["tz_offset_hours"] == 3
    assert cfg_after["http"]["proxy"] == "http://recipient-proxy:3128"
    assert cfg_after["http"]["timeout_sec"] == 22
    assert cfg_after["delivery"]["max_telegram_cards"] == 7
    provider_kinds = [p["provider"] for p in cfg_after["llm"]["providers"]]
    assert "gemini" in provider_kinds
    assert "groq" in provider_kinds
    assert rec_profile_file.read_text(encoding="utf-8") == rec_profile_text
    assert rec_db.read_bytes() == b"recipient-vacancies-db-bytes"


def test_http_api_keys_bundle_export_preview_import_and_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty_dir = tmp_path / "empty_ws"
    sender_dir = tmp_path / "sender_ws"
    recipient_dir = tmp_path / "recipient_ws"
    empty_dir.mkdir()
    sender_dir.mkdir()
    recipient_dir.mkdir()

    _write_sender_workspace(sender_dir)
    (recipient_dir / ".env").write_text(
        "# Own recipient env\nTELEGRAM_BOT_TOKEN=777:OwnBot\nTELEGRAM_CHAT_ID=12345\n",
        encoding="utf-8",
    )

    for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "MISTRAL_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(k, raising=False)

    def _start_srv(ws: Path) -> tuple[Any, str]:
        srv = create_setup_server(ws, port=0)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        return srv, f"http://127.0.0.1:{port}"

    # 1. Пустой экспорт -> 400 «Нет заполненных ключей для экспорта»
    srv_empty, base_empty = _start_srv(empty_dir)
    try:
        r_empty = requests.post(
            f"{base_empty}/api/v4/keys-bundle/export",
            json={
                "passphrase": "pass-1234",
                "include_llm_keys": True,
                "include_telegram": False,
                "include_app_settings": False,
            },
            timeout=5,
        )
        assert r_empty.status_code == 400
        assert r_empty.json()["ok"] is False
        assert "Нет заполненных ключей для экспорта" in r_empty.json()["error"]
    finally:
        srv_empty.shutdown()
        srv_empty.server_close()

    # 2. Экспорт у отправителя
    srv_sender, base_sender = _start_srv(sender_dir)
    try:
        r_exp = requests.post(
            f"{base_sender}/api/v4/keys-bundle/export",
            json={
                "passphrase": "otklik-4829-k7m2",
                "include_llm_keys": True,
                "include_telegram": False,
                "include_app_settings": False,
            },
            timeout=5,
        )
        assert r_exp.status_code == 200
        exp_data = r_exp.json()
        assert exp_data["ok"] is True
        assert exp_data["filename"].endswith(".otklik-keys")
        assert exp_data["summary"]["has_telegram"] is False
        assert exp_data["summary"]["gemini_keys_count"] == 2
        bundle_content = exp_data["content"]

        # Проверяем, что ни пароль, ни ключи не попали в /api/logs
        logs_sender = "\n".join(requests.get(f"{base_sender}/api/logs", timeout=5).json().get("logs", []))
        assert "otklik-4829-k7m2" not in logs_sender
        assert "AIzaSyTestSenderKeyOne111" not in logs_sender
    finally:
        srv_sender.shutdown()
        srv_sender.server_close()

    # 3. Preview (неверный пароль -> 400, верный -> 200) и Import у получателя
    srv_rec, base_rec = _start_srv(recipient_dir)
    try:
        r_bad = requests.post(
            f"{base_rec}/api/v4/keys-bundle/preview",
            json={"content": bundle_content, "passphrase": "wrong-password"},
            timeout=5,
        )
        assert r_bad.status_code == 400
        assert r_bad.json()["ok"] is False
        assert GENERIC_DECRYPT_ERROR in r_bad.json()["error"]

        r_prev = requests.post(
            f"{base_rec}/api/v4/keys-bundle/preview",
            json={"content": bundle_content, "passphrase": "otklik-4829-k7m2"},
            timeout=5,
        )
        assert r_prev.status_code == 200
        prev_data = r_prev.json()
        assert prev_data["ok"] is True
        assert prev_data["summary"]["has_telegram"] is False
        assert any(p["id"] == "gemini" and p["count"] == 2 for p in prev_data["summary"]["llm_providers"])

        r_imp = requests.post(
            f"{base_rec}/api/v4/keys-bundle/import",
            json={
                "content": bundle_content,
                "passphrase": "otklik-4829-k7m2",
                "apply_llm_keys": True,
                "apply_telegram": False,
                "apply_app_settings": False,
            },
            timeout=5,
        )
        assert r_imp.status_code == 200
        imp_data = r_imp.json()
        assert imp_data["ok"] is True
        assert imp_data["applied"]["llm_keys_count"] >= 5
        assert imp_data["applied"]["telegram_updated"] is False
        assert imp_data["applied"]["settings_updated"] is False

        # Проверяем, что GET /api/state сразу видит импортированные ключи и сохранил Telegram получателя
        st_rec = requests.get(f"{base_rec}/api/state", timeout=5).json()["state"]
        assert "AIzaSyTestSenderKeyOne111" in st_rec["api_key"]
        assert st_rec["telegram_bot_token"] == "777:OwnBot"
        assert st_rec["telegram_chat_id"] == "12345"

        # И в логах получателя нет ни пароля, ни ключей
        logs_rec = "\n".join(requests.get(f"{base_rec}/api/logs", timeout=5).json().get("logs", []))
        assert "otklik-4829-k7m2" not in logs_rec
        assert "AIzaSyTestSenderKeyOne111" not in logs_rec
    finally:
        srv_rec.shutdown()
        srv_rec.server_close()
