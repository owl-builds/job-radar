"""Зашифрованный экспорт и импорт API-ключей Отклика (.otklik-keys) на stdlib Python."""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from dotenv import dotenv_values

from job_radar import __version__
from job_radar.config_schema import (
    LLM_PROVIDER_CATALOG,
    default_api_key_env_for_provider,
    default_base_url_for_provider,
    default_model_for_provider,
    infer_provider_kind,
    resolve_base_dir,
)
from job_radar.llm.providers import parse_api_keys
from job_radar.llm.router import reset_session_dead_keys

BUNDLE_FORMAT = "otklik-keys-v1"
BUNDLE_KDF = "pbkdf2_hmac_sha256"
BUNDLE_ITERATIONS = 200_000
SALT_BYTES = 16
NONCE_BYTES = 16
MAC_BYTES = 32
MAC_DOMAIN_PREFIX = b"otklik-keys-v1|"
MIN_PASSPHRASE_LEN = 4
MIN_SAFE_ITERATIONS = 10_000
MAX_SAFE_ITERATIONS = 2_000_000
MAX_BUNDLE_SIZE_BYTES = 2 * 1024 * 1024  # 2 МБ защита от переполнения памяти

GENERIC_DECRYPT_ERROR = "Неверный пароль или файл повреждён"

# Явный allowlist переменных LLM в .env
LLM_SECRET_ENV_BASES: dict[str, str] = {
    "GEMINI_API_KEY": "gemini",
    "GROQ_API_KEY": "groq",
    "MISTRAL_API_KEY": "mistral",
    "OPENROUTER_API_KEY": "openrouter",
    "OPENAI_API_KEY": "openai",
    "DEEPSEEK_API_KEY": "deepseek",
    "OLLAMA_API_KEY": "ollama",
    "LLM_API_KEY": "custom",
    "LLM_FALLBACK_API_KEY": "custom",
}

LLM_NONSECRET_ENV_KEYS: tuple[str, ...] = (
    "LLM_PROVIDER",
    "LLM_MODEL",
    "GEMINI_MODEL",
    "LLM_BASE_URL",
    "LLM_FALLBACK_PROVIDER",
    "LLM_FALLBACK_MODEL",
    "LLM_FALLBACK_BASE_URL",
    "OLLAMA_BASE_URL",
    "OLLAMA_MODEL",
)

TELEGRAM_ENV_KEYS: tuple[str, ...] = (
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
)

# Провайдерные подписи для безопасной сводки предпросмотра (без секретов)
PROVIDER_DISPLAY_LABELS: dict[str, str] = {
    "gemini": "Google Gemini",
    "groq": "Groq",
    "mistral": "Mistral AI",
    "openrouter": "OpenRouter",
    "openai": "OpenAI",
    "deepseek": "DeepSeek",
    "ollama": "Ollama (локально)",
    "custom": "Другой провайдер",
}

PROVIDER_DISPLAY_ORDER: tuple[str, ...] = (
    "gemini",
    "groq",
    "mistral",
    "openrouter",
    "deepseek",
    "openai",
    "ollama",
    "custom",
)

_LLM_KEY_SUFFIX_RE = re.compile(
    r"^(GEMINI|GROQ|MISTRAL|OPENROUTER|OPENAI|DEEPSEEK|OLLAMA|LLM)_API_KEY(?:_(\d+))?$"
)
_ENV_LINE_RE = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")
_LOCAL_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|/(?:Users|home|var|etc|tmp|root)/|\\\\)")

# Заглушки из .env.example, которые нельзя считать реальными ключами
_PLACEHOLDER_VALUES: frozenset[str] = frozenset(
    {
        "your_gemini_api_key_here",
        "your_telegram_bot_token_here",
        "your_telegram_chat_id_here",
        "your_api_key_here",
        "changeme",
        "placeholder",
    }
)

# Разрешённые поля в неперсональных настройках config.yaml
_ALLOWED_LLM_PRIMARY_FIELDS: frozenset[str] = frozenset(
    {"provider", "model", "api_key_env", "base_url", "rpm_limit", "timeout_sec", "temperature", "max_retries"}
)
_ALLOWED_LLM_PROVIDER_ENTRY_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "provider",
        "model",
        "api_key_env",
        "base_url",
        "enabled",
        "rpm_limit",
        "timeout_sec",
        "temperature",
        "max_retries",
    }
)
_ALLOWED_HTTP_FIELDS: frozenset[str] = frozenset({"timeout_sec", "max_workers", "per_host_delay_sec"})
_ALLOWED_DELIVERY_FIELDS: frozenset[str] = frozenset(
    {"max_telegram_cards", "quiet_hours", "health_alert_threshold", "export_limit"}
)
_FORBIDDEN_SETTINGS_KEYS: frozenset[str] = frozenset(
    {
        "profiles",
        "profile_files",
        "active_profile_id",
        "bio",
        "email",
        "phone",
        "portfolio",
        "portfolio_url",
        "telegram_contact",
        "whatsapp_contact",
        "projects_bank",
        "real_cases",
        "facts",
        "resume",
        "proxy",
        "db_path",
        "vacancies_db",
        "google_credentials_json",
        "google_sheets_id",
        "hh_access_token",
    }
)


class KeysBundleError(ValueError):
    """Понятная ошибка шифрования, расшифровки или применения бандла ключей."""


def _normalize_passphrase(passphrase: str, *, for_encrypt: bool) -> str:
    if not isinstance(passphrase, str):
        raise KeysBundleError("Укажите пароль" if for_encrypt else GENERIC_DECRYPT_ERROR)
    cleaned = passphrase.strip()
    if not cleaned:
        raise KeysBundleError(
            "Пароль не может быть пустым" if for_encrypt else "Укажите пароль для расшифровки"
        )
    if for_encrypt and len(cleaned) < MIN_PASSPHRASE_LEN:
        raise KeysBundleError(f"Пароль должен содержать минимум {MIN_PASSPHRASE_LEN} символа")
    return cleaned


def _is_meaningful_env_value(value: Any) -> bool:
    txt = str(value or "").strip()
    if not txt:
        return False
    low = txt.lower()
    if low in _PLACEHOLDER_VALUES:
        return False
    if low.startswith("your_") and low.endswith("_here"):
        return False
    return True


def _is_allowed_llm_env_key(key: str) -> bool:
    if key in LLM_SECRET_ENV_BASES or key in LLM_NONSECRET_ENV_KEYS:
        return True
    return bool(_LLM_KEY_SUFFIX_RE.match(key))


def _is_llm_secret_env_key(key: str) -> bool:
    if key in LLM_SECRET_ENV_BASES:
        return True
    return bool(_LLM_KEY_SUFFIX_RE.match(key))


def _provider_kind_from_env_key(key: str, env_map: dict[str, str] | None = None) -> str:
    if key in LLM_SECRET_ENV_BASES and key not in ("LLM_API_KEY", "LLM_FALLBACK_API_KEY"):
        return LLM_SECRET_ENV_BASES[key]
    m = _LLM_KEY_SUFFIX_RE.match(key)
    if m:
        prefix = m.group(1).lower()
        if prefix in PROVIDER_DISPLAY_LABELS:
            return prefix
    if key in ("OLLAMA_BASE_URL", "OLLAMA_MODEL"):
        return "ollama"
    if key == "GEMINI_MODEL":
        return "gemini"
    if key == "LLM_API_KEY" and env_map:
        return infer_provider_kind(env_map.get("LLM_PROVIDER", ""), env_map.get("LLM_BASE_URL", ""))
    if key == "LLM_FALLBACK_API_KEY" and env_map:
        return infer_provider_kind(
            env_map.get("LLM_FALLBACK_PROVIDER", ""),
            env_map.get("LLM_FALLBACK_BASE_URL", ""),
        )
    return "custom"


def _derive_keys(passphrase: str, salt: bytes, iterations: int) -> tuple[bytes, bytes]:
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        passphrase.encode("utf-8"),
        salt,
        iterations,
        dklen=64,
    )
    return dk[:32], dk[32:]


def _sha256_ctr_xor(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    """Потоковое шифрование/дешифрование SHA-256 CTR: XOR с блоками SHA256(enc_key || nonce || be64(counter))."""
    if not data:
        return b""
    out = bytearray(len(data))
    offset = 0
    counter = 0
    total = len(data)
    prefix = enc_key + nonce
    while offset < total:
        block = hashlib.sha256(prefix + struct.pack(">Q", counter)).digest()
        chunk = data[offset : offset + 32]
        n = len(chunk)
        for i in range(n):
            out[offset + i] = chunk[i] ^ block[i]
        offset += n
        counter += 1
    return bytes(out)


def _compute_mac(mac_key: bytes, salt: bytes, nonce: bytes, ciphertext: bytes) -> bytes:
    return hmac.new(
        mac_key,
        MAC_DOMAIN_PREFIX + salt + nonce + ciphertext,
        hashlib.sha256,
    ).digest()


def encrypt_payload(
    payload: dict[str, Any],
    passphrase: str,
    *,
    app_version: str | None = None,
    created_at: str | None = None,
    iterations: int = BUNDLE_ITERATIONS,
) -> str:
    """Шифрует произвольный JSON-словарь в формат .otklik-keys (Encrypt-then-MAC на stdlib)."""
    pw = _normalize_passphrase(passphrase, for_encrypt=True)
    if not isinstance(payload, dict):
        raise KeysBundleError("Некорректные данные для шифрования")

    iters = int(iterations)
    if iters < MIN_SAFE_ITERATIONS or iters > MAX_SAFE_ITERATIONS:
        raise KeysBundleError("Некорректное число итераций KDF")

    salt = secrets.token_bytes(SALT_BYTES)
    nonce = secrets.token_bytes(NONCE_BYTES)
    enc_key, mac_key = _derive_keys(pw, salt, iters)

    plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ciphertext = _sha256_ctr_xor(enc_key, nonce, plaintext)
    mac = _compute_mac(mac_key, salt, nonce, ciphertext)

    ts = created_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ver = str(app_version or __version__).strip() or __version__

    envelope = {
        "format": BUNDLE_FORMAT,
        "kdf": BUNDLE_KDF,
        "iterations": iters,
        "salt_b64": base64.b64encode(salt).decode("ascii"),
        "nonce_b64": base64.b64encode(nonce).decode("ascii"),
        "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
        "mac_b64": base64.b64encode(mac).decode("ascii"),
        "meta": {
            "created_at": ts,
            "app_version": ver,
        },
    }
    return json.dumps(envelope, ensure_ascii=False, indent=2) + "\n"


def decrypt_payload(bundle_text: str, passphrase: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Проверяет целостность MAC и расшифровывает .otklik-keys в памяти. Возвращает (payload, meta)."""
    pw = _normalize_passphrase(passphrase, for_encrypt=False)
    if not isinstance(bundle_text, str) or not bundle_text.strip():
        raise KeysBundleError(GENERIC_DECRYPT_ERROR)
    clean_text = bundle_text.lstrip("\ufeff")
    if len(clean_text.encode("utf-8")) > MAX_BUNDLE_SIZE_BYTES:
        raise KeysBundleError(GENERIC_DECRYPT_ERROR)

    try:
        envelope = json.loads(clean_text)
    except Exception as exc:
        raise KeysBundleError(GENERIC_DECRYPT_ERROR) from exc

    if not isinstance(envelope, dict):
        raise KeysBundleError(GENERIC_DECRYPT_ERROR)

    if envelope.get("format") != BUNDLE_FORMAT or envelope.get("kdf") != BUNDLE_KDF:
        raise KeysBundleError(GENERIC_DECRYPT_ERROR)

    raw_iters = envelope.get("iterations")
    if isinstance(raw_iters, bool) or not isinstance(raw_iters, int):
        raise KeysBundleError(GENERIC_DECRYPT_ERROR)
    if raw_iters < MIN_SAFE_ITERATIONS or raw_iters > MAX_SAFE_ITERATIONS:
        raise KeysBundleError(GENERIC_DECRYPT_ERROR)

    try:
        salt = base64.b64decode(str(envelope["salt_b64"]), validate=True)
        nonce = base64.b64decode(str(envelope["nonce_b64"]), validate=True)
        ciphertext = base64.b64decode(str(envelope["ciphertext_b64"]), validate=True)
        expected_mac = base64.b64decode(str(envelope["mac_b64"]), validate=True)
    except Exception as exc:
        raise KeysBundleError(GENERIC_DECRYPT_ERROR) from exc

    if len(salt) < 8 or len(nonce) < 8 or len(expected_mac) != MAC_BYTES or not ciphertext:
        raise KeysBundleError(GENERIC_DECRYPT_ERROR)

    enc_key, mac_key = _derive_keys(pw, salt, raw_iters)
    actual_mac = _compute_mac(mac_key, salt, nonce, ciphertext)
    if not hmac.compare_digest(actual_mac, expected_mac):
        raise KeysBundleError(GENERIC_DECRYPT_ERROR)

    try:
        plaintext = _sha256_ctr_xor(enc_key, nonce, ciphertext)
        payload = json.loads(plaintext.decode("utf-8"))
    except Exception as exc:
        raise KeysBundleError(GENERIC_DECRYPT_ERROR) from exc

    if not isinstance(payload, dict):
        raise KeysBundleError(GENERIC_DECRYPT_ERROR)

    raw_meta = envelope.get("meta") if isinstance(envelope.get("meta"), dict) else {}
    meta = {
        "created_at": str(raw_meta.get("created_at") or "").strip(),
        "app_version": str(raw_meta.get("app_version") or "").strip(),
    }
    return payload, meta


def _resolve_project_paths(
    base_dir: Path | None = None,
    *,
    env_path: Path | None = None,
    config_path: Path | None = None,
) -> tuple[Path, Path, Path]:
    root = Path(base_dir).resolve() if base_dir is not None else resolve_base_dir()
    resolved_env = Path(env_path) if env_path is not None else (root / ".env")
    resolved_cfg = Path(config_path) if config_path is not None else (root / "config.yaml")
    return root, resolved_env, resolved_cfg


def _read_env_map(env_path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if env_path.exists():
        for k, v in dotenv_values(env_path).items():
            if k and v is not None:
                out[str(k).strip()] = str(v).strip()
    return out


def _read_yaml_dict(cfg_path: Path) -> dict[str, Any]:
    if not cfg_path.exists():
        return {}
    try:
        loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _sanitize_base_url(value: Any) -> str:
    txt = str(value or "").strip()
    if not txt:
        return ""
    if _LOCAL_PATH_RE.match(txt):
        return ""
    if not (txt.startswith("http://") or txt.startswith("https://")):
        return ""
    return txt


def _sanitize_llm_provider_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    prov_kind = infer_provider_kind(str(raw.get("provider") or "gemini"), str(raw.get("base_url") or ""))
    api_env = re.sub(r"[^A-Za-z0-9_]+", "_", str(raw.get("api_key_env") or "").strip()).upper().strip("_")
    if not api_env or not _is_allowed_llm_env_key(api_env):
        api_env = default_api_key_env_for_provider(prov_kind)

    cleaned: dict[str, Any] = {}
    for k in _ALLOWED_LLM_PROVIDER_ENTRY_FIELDS:
        if k not in raw:
            continue
        val = raw[k]
        if k == "id":
            cleaned[k] = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(val or "").strip()).strip("_") or "primary"
        elif k == "provider":
            cleaned[k] = prov_kind
        elif k == "api_key_env":
            cleaned[k] = api_env
        elif k == "base_url":
            cleaned[k] = "" if prov_kind == "gemini" else _sanitize_base_url(val)
        elif k == "model":
            cleaned[k] = str(val or "").strip()
        elif k == "enabled":
            cleaned[k] = bool(val)
        elif k in ("rpm_limit", "temperature") and isinstance(val, int | float) and not isinstance(val, bool):
            cleaned[k] = float(val)
        elif k in ("timeout_sec", "max_retries") and isinstance(val, int) and not isinstance(val, bool):
            cleaned[k] = int(val)

    cleaned.setdefault("id", "primary")
    cleaned.setdefault("provider", prov_kind)
    cleaned.setdefault("api_key_env", api_env)
    cleaned.setdefault("model", default_model_for_provider(prov_kind))
    cleaned.setdefault("base_url", "" if prov_kind == "gemini" else default_base_url_for_provider(prov_kind))
    cleaned.setdefault("enabled", True)
    return cleaned


def _extract_safe_app_settings(cfg_raw: dict[str, Any]) -> dict[str, Any]:
    """Извлекает строго allowlist общих неперсональных настроек из config.yaml (без профиля, путей и секретов)."""
    if not isinstance(cfg_raw, dict):
        return {}

    safe: dict[str, Any] = {}

    raw_llm = cfg_raw.get("llm")
    if isinstance(raw_llm, dict):
        llm_out: dict[str, Any] = {}
        raw_primary = raw_llm.get("primary")
        if isinstance(raw_primary, dict):
            prim_out: dict[str, Any] = {}
            for k in _ALLOWED_LLM_PRIMARY_FIELDS:
                if k not in raw_primary:
                    continue
                v = raw_primary[k]
                if k == "base_url":
                    prim_out[k] = _sanitize_base_url(v)
                elif k == "api_key_env":
                    env_k = re.sub(r"[^A-Za-z0-9_]+", "_", str(v or "").strip()).upper().strip("_")
                    if env_k and _is_allowed_llm_env_key(env_k):
                        prim_out[k] = env_k
                elif k in ("provider", "model"):
                    s = str(v or "").strip()
                    if s and not _LOCAL_PATH_RE.match(s):
                        prim_out[k] = s
                elif k in ("rpm_limit", "temperature") and isinstance(v, int | float) and not isinstance(v, bool):
                    prim_out[k] = float(v)
                elif k in ("timeout_sec", "max_retries") and isinstance(v, int) and not isinstance(v, bool):
                    prim_out[k] = int(v)
            if prim_out:
                llm_out["primary"] = prim_out

        raw_providers = raw_llm.get("providers")
        if isinstance(raw_providers, list):
            provs_clean = [
                p for p in (_sanitize_llm_provider_entry(item) for item in raw_providers) if p is not None
            ]
            if provs_clean:
                llm_out["providers"] = provs_clean

        if llm_out:
            safe["llm"] = llm_out

    raw_http = cfg_raw.get("http")
    if isinstance(raw_http, dict):
        http_out: dict[str, Any] = {}
        for k in _ALLOWED_HTTP_FIELDS:
            if k not in raw_http:
                continue
            v = raw_http[k]
            if k == "per_host_delay_sec" and isinstance(v, int | float) and not isinstance(v, bool):
                http_out[k] = max(0.0, min(10.0, float(v)))
            elif k in ("timeout_sec", "max_workers") and isinstance(v, int) and not isinstance(v, bool):
                http_out[k] = v
        if http_out:
            safe["http"] = http_out

    raw_delivery = cfg_raw.get("delivery")
    if isinstance(raw_delivery, dict):
        deliv_out: dict[str, Any] = {}
        for k in _ALLOWED_DELIVERY_FIELDS:
            if k not in raw_delivery:
                continue
            v = raw_delivery[k]
            if k == "quiet_hours" and isinstance(v, list):
                if len(v) == 0:
                    deliv_out[k] = []
                elif len(v) == 2 and all(isinstance(h, int) and not isinstance(h, bool) and 0 <= h <= 23 for h in v):
                    deliv_out[k] = [int(v[0]), int(v[1])]
            elif k != "quiet_hours" and isinstance(v, int) and not isinstance(v, bool):
                deliv_out[k] = int(v)
        if deliv_out:
            safe["delivery"] = deliv_out

    raw_rates = cfg_raw.get("currency_rates")
    if isinstance(raw_rates, dict):
        rates_out: dict[str, float] = {}
        for cur, rate in raw_rates.items():
            cur_s = str(cur or "").strip().upper()
            if re.fullmatch(r"[A-Z]{3}", cur_s) and isinstance(rate, int | float) and not isinstance(rate, bool):
                if float(rate) > 0:
                    rates_out[cur_s] = float(rate)
        if rates_out:
            safe["currency_rates"] = rates_out

    # Дополнительная страховка: исключаем запрещённые ключи на верхнем уровне
    for bad in _FORBIDDEN_SETTINGS_KEYS:
        safe.pop(bad, None)

    return safe


def _collect_llm_export_data(
    env_map: dict[str, str],
    cfg_raw: dict[str, Any],
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Собирает разрешённые LLM-переменные из .env и соответствующие им карточки провайдеров из config.yaml."""
    llm_env: dict[str, str] = {}
    for k, v in env_map.items():
        if not _is_allowed_llm_env_key(k):
            continue
        if not _is_meaningful_env_value(v):
            continue
        if _is_llm_secret_env_key(k):
            # Нормализуем список ключей (например GEMINI_API_KEY с несколькими ключами)
            parsed = parse_api_keys(v)
            if not parsed:
                continue
            llm_env[k] = ",".join(parsed)
        else:
            if k in ("LLM_BASE_URL", "LLM_FALLBACK_BASE_URL", "OLLAMA_BASE_URL"):
                safe_url = _sanitize_base_url(v)
                if safe_url:
                    llm_env[k] = safe_url
            elif not _LOCAL_PATH_RE.match(v):
                llm_env[k] = v

    # Если нет ни одного секретного ключа и нет настроек Ollama - не включаем пустой мета-шум (LLM_PROVIDER/LLM_MODEL)
    has_secret_or_ollama = any(
        _is_llm_secret_env_key(k) or k in ("OLLAMA_BASE_URL", "OLLAMA_MODEL") for k in llm_env
    )
    if not has_secret_or_ollama:
        return {}, []

    # Собираем карточки провайдеров из config.yaml, для которых реально экспортируются ключи (или ollama)
    providers_meta: list[dict[str, Any]] = []
    raw_llm = cfg_raw.get("llm") if isinstance(cfg_raw.get("llm"), dict) else {}
    raw_list = raw_llm.get("providers") if isinstance(raw_llm.get("providers"), list) else []
    for item in raw_list:
        clean_entry = _sanitize_llm_provider_entry(item)
        if clean_entry is None:
            continue
        env_name = clean_entry["api_key_env"]
        prov_kind = clean_entry["provider"]
        if env_name in llm_env or (
            prov_kind == "ollama" and any(k in llm_env for k in ("OLLAMA_BASE_URL", "OLLAMA_MODEL", "OLLAMA_API_KEY"))
        ):
            providers_meta.append(clean_entry)

    return llm_env, providers_meta


def _summarize_payload(payload: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    """Строит безопасную сводку состава .otklik-keys строго БЕЗ секретов."""
    raw_llm_env = payload.get("llm_env") if isinstance(payload.get("llm_env"), dict) else {}
    llm_env: dict[str, str] = {
        str(k): str(v) for k, v in raw_llm_env.items() if _is_allowed_llm_env_key(str(k)) and _is_meaningful_env_value(v)
    }

    provider_counts: dict[str, int] = {}
    gemini_keys_seen: set[str] = set()
    seen_secret_values_by_kind: dict[str, set[str]] = {}

    for env_key, raw_val in llm_env.items():
        if _is_llm_secret_env_key(env_key):
            kind = _provider_kind_from_env_key(env_key, llm_env)
            keys = parse_api_keys(raw_val)
            if not keys:
                continue
            bucket = seen_secret_values_by_kind.setdefault(kind, set())
            for item_k in keys:
                bucket.add(item_k)
                if kind == "gemini":
                    gemini_keys_seen.add(item_k)

    for kind, uniq_keys in seen_secret_values_by_kind.items():
        provider_counts[kind] = len(uniq_keys)

    if any(k in llm_env for k in ("OLLAMA_BASE_URL", "OLLAMA_MODEL")) and "ollama" not in provider_counts:
        provider_counts["ollama"] = 1

    llm_providers_summary: list[dict[str, Any]] = []
    ordered_kinds = [k for k in PROVIDER_DISPLAY_ORDER if k in provider_counts] + [
        k for k in sorted(provider_counts) if k not in PROVIDER_DISPLAY_ORDER
    ]
    for kind in ordered_kinds:
        llm_providers_summary.append(
            {
                "id": kind,
                "label": PROVIDER_DISPLAY_LABELS.get(kind, kind),
                "count": int(provider_counts[kind]),
            }
        )

    raw_tg = payload.get("telegram_env") if isinstance(payload.get("telegram_env"), dict) else {}
    has_telegram = any(
        k in TELEGRAM_ENV_KEYS and _is_meaningful_env_value(raw_tg.get(k)) for k in TELEGRAM_ENV_KEYS
    )

    raw_settings = payload.get("app_settings") if isinstance(payload.get("app_settings"), dict) else {}
    safe_settings = _extract_safe_app_settings(raw_settings)
    has_app_settings = bool(safe_settings)

    total_llm_keys = sum(int(p["count"]) for p in llm_providers_summary)
    return {
        "created_at": str(meta.get("created_at") or ""),
        "app_version": str(meta.get("app_version") or ""),
        "llm_providers": llm_providers_summary,
        "total_llm_keys": total_llm_keys,
        "gemini_keys_count": len(gemini_keys_seen),
        "has_llm_keys": bool(llm_providers_summary),
        "has_telegram": has_telegram,
        "has_app_settings": has_app_settings,
    }


def export_bundle(
    passphrase: str,
    *,
    base_dir: Path | None = None,
    env_path: Path | None = None,
    config_path: Path | None = None,
    include_llm_keys: bool = True,
    include_telegram: bool = False,
    include_app_settings: bool = False,
) -> dict[str, Any]:
    """Экспортирует выбранные секции ключей/настроек в зашифрованный JSON-файл .otklik-keys."""
    _normalize_passphrase(passphrase, for_encrypt=True)
    _, resolved_env, resolved_cfg = _resolve_project_paths(
        base_dir, env_path=env_path, config_path=config_path
    )
    env_map = _read_env_map(resolved_env)
    cfg_raw = _read_yaml_dict(resolved_cfg)

    payload: dict[str, Any] = {
        "schema": 1,
        "llm_env": {},
        "llm_providers": [],
        "telegram_env": {},
        "app_settings": {},
    }

    if include_llm_keys:
        llm_env, providers_meta = _collect_llm_export_data(env_map, cfg_raw)
        payload["llm_env"] = llm_env
        payload["llm_providers"] = providers_meta

    if include_telegram:
        tg_env: dict[str, str] = {}
        for k in TELEGRAM_ENV_KEYS:
            val = env_map.get(k, "")
            if _is_meaningful_env_value(val):
                tg_env[k] = val
        payload["telegram_env"] = tg_env

    if include_app_settings:
        payload["app_settings"] = _extract_safe_app_settings(cfg_raw)

    has_any = bool(payload["llm_env"] or payload["telegram_env"] or payload["app_settings"])
    if not has_any:
        raise KeysBundleError("Нет заполненных ключей для экспорта")

    now_utc = datetime.now(timezone.utc)
    created_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    content = encrypt_payload(
        payload,
        passphrase,
        app_version=__version__,
        created_at=created_at,
    )
    summary = _summarize_payload(payload, {"created_at": created_at, "app_version": __version__})
    filename = f"otklik-keys-{now_utc.strftime('%Y%m%d')}.otklik-keys"
    return {
        "filename": filename,
        "content": content,
        "summary": summary,
    }


def preview_bundle(bundle_text: str, passphrase: str) -> dict[str, Any]:
    """Расшифровывает бандл в памяти без записи на диск и возвращает безопасную сводку без секретов."""
    payload, meta = decrypt_payload(bundle_text, passphrase)
    return _summarize_payload(payload, meta)


def _format_env_value(value: str) -> str:
    clean = str(value).replace("\r", "").replace("\n", ",").strip()
    if any(ch in clean for ch in ("#", " ", "\t", '"', "'")):
        escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return clean


def _merge_env_file(env_path: Path, updates: dict[str, str]) -> list[str]:
    """Бережно обновляет только указанные непустые ключи .env, сохраняя комментарии, порядок и остальные переменные."""
    clean_updates = {
        str(k).strip(): str(v).strip()
        for k, v in updates.items()
        if str(k).strip() and _is_meaningful_env_value(v)
    }
    if not clean_updates:
        return []

    existing_lines: list[str] = []
    if env_path.exists():
        existing_lines = env_path.read_text(encoding="utf-8").splitlines()

    applied_keys: set[str] = set()
    new_lines: list[str] = []

    for line in existing_lines:
        m = _ENV_LINE_RE.match(line)
        if m:
            prefix, key_name = m.group(1), m.group(2)
            if key_name in clean_updates:
                if key_name in applied_keys:
                    # Пропускаем дубликат уже обновлённого ключа
                    continue
                new_lines.append(f"{prefix}{key_name}={_format_env_value(clean_updates[key_name])}")
                applied_keys.add(key_name)
                continue
        new_lines.append(line)

    for key_name, val in clean_updates.items():
        if key_name not in applied_keys:
            new_lines.append(f"{key_name}={_format_env_value(val)}")
            applied_keys.add(key_name)

    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    # Мгновенно применяем к текущему процессу
    for key_name, val in clean_updates.items():
        os.environ[key_name] = val

    return sorted(applied_keys)


def _deep_merge_dict(target: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(target)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_dict(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _sync_imported_llm_providers_to_config(
    cfg_path: Path,
    base_dir: Path,
    llm_env: dict[str, str],
    imported_providers: list[dict[str, Any]],
) -> bool:
    """Бережно добавляет/обновляет карточки импортированных LLM-провайдеров в config.yaml, не трогая профиль."""
    if not cfg_path.exists():
        # Если config.yaml ещё не создан, load_gui_state сам подхватит .env при первом запуске
        return False

    cfg_raw = _read_yaml_dict(cfg_path)
    if not isinstance(cfg_raw, dict) or cfg_raw.get("version") != 2:
        return False

    # Собираем желаемые карточки провайдеров из бандла + из ключей llm_env
    desired_entries: list[dict[str, Any]] = []
    seen_env_keys: set[str] = set()

    for raw_item in imported_providers:
        clean = _sanitize_llm_provider_entry(raw_item)
        if clean is None:
            continue
        env_k = clean["api_key_env"]
        if env_k in llm_env or (clean["provider"] == "ollama" and any(k in llm_env for k in ("OLLAMA_BASE_URL", "OLLAMA_MODEL"))):
            desired_entries.append(clean)
            seen_env_keys.add(env_k)

    # Дополняем карточки для тех ключей из llm_env, для которых не было метаданных в providers
    for env_k in sorted(llm_env):
        if not _is_llm_secret_env_key(env_k) or env_k in seen_env_keys:
            continue
        if env_k == "LLM_API_KEY" and "GEMINI_API_KEY" in llm_env:
            continue
        kind = _provider_kind_from_env_key(env_k, llm_env)
        if kind not in LLM_PROVIDER_CATALOG:
            kind = "custom"
        base_url = ""
        if kind == "ollama":
            base_url = llm_env.get("OLLAMA_BASE_URL") or default_base_url_for_provider("ollama")
        elif kind != "gemini":
            base_url = default_base_url_for_provider(kind)
        model = (
            llm_env.get("OLLAMA_MODEL") or default_model_for_provider("ollama")
            if kind == "ollama"
            else default_model_for_provider(kind)
        )
        desired_entries.append(
            {
                "id": "primary" if kind == "gemini" else f"backup_{kind}",
                "provider": kind,
                "model": model,
                "api_key_env": env_k,
                "base_url": base_url,
                "enabled": True,
            }
        )
        seen_env_keys.add(env_k)

    if any(k in llm_env for k in ("OLLAMA_BASE_URL", "OLLAMA_MODEL")) and not any(
        e["provider"] == "ollama" for e in desired_entries
    ):
        desired_entries.append(
            {
                "id": "backup_ollama",
                "provider": "ollama",
                "model": llm_env.get("OLLAMA_MODEL") or default_model_for_provider("ollama"),
                "api_key_env": "OLLAMA_API_KEY",
                "base_url": llm_env.get("OLLAMA_BASE_URL") or default_base_url_for_provider("ollama"),
                "enabled": True,
            }
        )

    if not desired_entries:
        return False

    llm_sec = cfg_raw.get("llm") if isinstance(cfg_raw.get("llm"), dict) else {}
    existing_provs_raw = llm_sec.get("providers") if isinstance(llm_sec.get("providers"), list) else []
    merged_provs: list[dict[str, Any]] = []
    for item in existing_provs_raw:
        c = _sanitize_llm_provider_entry(item)
        if c is not None:
            merged_provs.append(c)

    changed = False
    for entry in desired_entries:
        match_idx = next(
            (
                i
                for i, ex in enumerate(merged_provs)
                if ex.get("api_key_env") == entry["api_key_env"]
                or (ex.get("provider") == entry["provider"] and entry["provider"] != "custom")
            ),
            None,
        )
        if match_idx is not None:
            # Обновляем поля провайдера, сохраняя позицию
            updated = dict(merged_provs[match_idx])
            updated["api_key_env"] = entry["api_key_env"]
            updated["enabled"] = bool(entry.get("enabled", True))
            if entry.get("model"):
                updated["model"] = entry["model"]
            if entry["provider"] != "gemini" and entry.get("base_url"):
                updated["base_url"] = entry["base_url"]
            if updated != merged_provs[match_idx]:
                merged_provs[match_idx] = updated
                changed = True
        else:
            new_entry = dict(entry)
            new_entry["id"] = "primary" if not merged_provs else f"backup_{len(merged_provs)}"
            merged_provs.append(new_entry)
            changed = True

    if not changed:
        return False

    # Нормализуем id (primary, backup_1, backup_2...)
    for idx, item in enumerate(merged_provs):
        item["id"] = "primary" if idx == 0 else f"backup_{idx}"

    llm_sec["providers"] = merged_provs
    cfg_raw["llm"] = llm_sec
    cfg_path.write_text(
        yaml.safe_dump(cfg_raw, allow_unicode=True, sort_keys=False, width=110),
        encoding="utf-8",
    )
    return True


def _merge_app_settings_into_config(
    cfg_path: Path,
    base_dir: Path,
    raw_settings: dict[str, Any],
) -> bool:
    """Глубокий merge только разрешённых неперсональных настроек в config.yaml (профиль и БД не затрагиваются)."""
    safe_patch = _extract_safe_app_settings(raw_settings)
    if not safe_patch:
        return False

    cfg_raw = _read_yaml_dict(cfg_path)
    if not cfg_raw:
        example_cfg = base_dir / "config.example.yaml"
        if example_cfg.exists():
            cfg_raw = _read_yaml_dict(example_cfg)
        if not cfg_raw:
            cfg_raw = {"version": 2}

    # Сохраняем неприкосновенные локальные поля
    preserved_profile_files = copy.deepcopy(cfg_raw.get("profile_files"))
    preserved_profiles = copy.deepcopy(cfg_raw.get("profiles"))
    preserved_active_pid = cfg_raw.get("active_profile_id")
    preserved_tz = cfg_raw.get("tz_offset_hours")
    preserved_proxy = (
        cfg_raw.get("http", {}).get("proxy")
        if isinstance(cfg_raw.get("http"), dict)
        else None
    )

    merged = _deep_merge_dict(cfg_raw, safe_patch)
    merged["version"] = 2

    if preserved_profile_files is not None:
        merged["profile_files"] = preserved_profile_files
    if preserved_profiles is not None:
        merged["profiles"] = preserved_profiles
    if preserved_active_pid is not None:
        merged["active_profile_id"] = preserved_active_pid
    if preserved_tz is not None:
        merged["tz_offset_hours"] = preserved_tz
    if preserved_proxy is not None and isinstance(merged.get("http"), dict):
        merged["http"]["proxy"] = preserved_proxy

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        yaml.safe_dump(merged, allow_unicode=True, sort_keys=False, width=110),
        encoding="utf-8",
    )
    return True


def _reload_runtime_llm_state() -> None:
    """Сбрасывает кэш мёртвых ключей LLM-роутера и кэш Ollama, чтобы новые ключи заработали мгновенно."""
    reset_session_dead_keys()
    try:
        from job_radar import v4_api

        cache_lock = getattr(v4_api, "_OLLAMA_CACHE_LOCK", None)
        cache_dict = getattr(v4_api, "_OLLAMA_STATUS_CACHE", None)
        if cache_lock is not None and isinstance(cache_dict, dict):
            with cache_lock:
                cache_dict.clear()
    except Exception:
        pass


def import_bundle(
    bundle_text: str,
    passphrase: str,
    *,
    base_dir: Path | None = None,
    env_path: Path | None = None,
    config_path: Path | None = None,
    apply_llm_keys: bool = True,
    apply_telegram: bool = False,
    apply_app_settings: bool = False,
) -> dict[str, Any]:
    """Расшифровывает .otklik-keys и бережно применяет выбранные секции к .env, os.environ и config.yaml."""
    payload, meta = decrypt_payload(bundle_text, passphrase)
    summary = _summarize_payload(payload, meta)
    root, resolved_env, resolved_cfg = _resolve_project_paths(
        base_dir, env_path=env_path, config_path=config_path
    )

    env_updates: dict[str, str] = {}
    applied_llm_env: dict[str, str] = {}
    telegram_updated = False
    settings_updated = False

    if apply_llm_keys:
        raw_llm_env = payload.get("llm_env") if isinstance(payload.get("llm_env"), dict) else {}
        for k, v in raw_llm_env.items():
            key_s = str(k).strip()
            if not _is_allowed_llm_env_key(key_s) or not _is_meaningful_env_value(v):
                continue
            val_s = str(v).strip()
            if _is_llm_secret_env_key(key_s):
                parsed = parse_api_keys(val_s)
                if not parsed:
                    continue
                clean_v = ",".join(parsed)
                env_updates[key_s] = clean_v
                applied_llm_env[key_s] = clean_v
            elif key_s in ("LLM_BASE_URL", "LLM_FALLBACK_BASE_URL", "OLLAMA_BASE_URL"):
                safe_url = _sanitize_base_url(val_s)
                if safe_url:
                    env_updates[key_s] = safe_url
                    applied_llm_env[key_s] = safe_url
            elif not _LOCAL_PATH_RE.match(val_s):
                env_updates[key_s] = val_s
                applied_llm_env[key_s] = val_s

    if apply_telegram:
        raw_tg = payload.get("telegram_env") if isinstance(payload.get("telegram_env"), dict) else {}
        for k in TELEGRAM_ENV_KEYS:
            val = raw_tg.get(k)
            if _is_meaningful_env_value(val):
                env_updates[k] = str(val).strip()
                telegram_updated = True

    raw_settings = payload.get("app_settings") if isinstance(payload.get("app_settings"), dict) else {}
    safe_settings = _extract_safe_app_settings(raw_settings) if apply_app_settings else {}

    if not env_updates and not safe_settings:
        raise KeysBundleError("В выбранных секциях нет данных для загрузки")

    if env_updates:
        _merge_env_file(resolved_env, env_updates)

    if apply_app_settings and safe_settings:
        settings_updated = _merge_app_settings_into_config(resolved_cfg, root, safe_settings)

    if apply_llm_keys and applied_llm_env:
        imported_providers = payload.get("llm_providers") if isinstance(payload.get("llm_providers"), list) else []
        _sync_imported_llm_providers_to_config(resolved_cfg, root, applied_llm_env, imported_providers)

    # Перезагружаем состояние LLM-роутера в текущем процессе
    _reload_runtime_llm_state()

    llm_summary = (
        _summarize_payload({"llm_env": applied_llm_env}, meta)["llm_providers"]
        if applied_llm_env
        else []
    )
    llm_keys_count = sum(int(item["count"]) for item in llm_summary)

    return {
        "llm_keys_count": llm_keys_count,
        "providers": llm_summary,
        "telegram_updated": telegram_updated,
        "settings_updated": settings_updated,
        "summary": summary,
    }
