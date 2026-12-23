"""HTTP API-обработчики симулятора собеседований и помощника HR-ответов (Отклик v4.3.0)."""

from __future__ import annotations

import base64
import binascii
import logging
import os
import re
from collections.abc import Callable, Mapping
from http import HTTPStatus
from pathlib import Path
from typing import Any

import requests
from dotenv import dotenv_values

from job_radar.config_schema import ProfileConfig, load_runtime_settings, sanitize_profile_id
from job_radar.db import VacancyDB
from job_radar.llm.providers import parse_api_keys
from job_radar.llm.router import LLMRouter
from job_radar.v4_intel.interview_simulator import (
    evaluate_interview_answer,
    generate_interview_question,
    suggest_hr_replies,
)
from job_radar.v4_intel.resume_tailor import sanitize_dashes

logger = logging.getLogger(__name__)

SIMULATOR_ROUTES: tuple[str, ...] = (
    "/api/v4/interview-sim/question",
    "/api/v4/interview-sim/evaluate",
    "/api/v4/interview-sim/transcribe",
    "/api/v4/hr-reply/suggest",
)

_VALID_MODES: tuple[str, ...] = ("warmup", "hr", "tech", "tricky")
_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")
_DATA_URI_PREFIX_RE = re.compile(r"^data:[^;]*;base64,", re.IGNORECASE)

_MAX_AUDIO_BYTES = 8 * 1024 * 1024
_GROQ_TRANSCRIBE_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
_GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"
_GEMINI_STT_MODEL = "gemini-3.5-flash-lite"
_GEMINI_STT_URL = (
    f"https://generativelanguage.googleapis.com/v1beta/models/{_GEMINI_STT_MODEL}:generateContent"
)
_NO_STT_KEY_MSG = "Подключите ключ Gemini или Groq для распознавания голоса"

_MIME_EXT_MAP: dict[str, str] = {
    "audio/webm": "webm",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/m4a": "m4a",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
}


def _clean_err(exc: Exception | str) -> str:
    txt = _EMOJI_RE.sub("", str(exc or "Неизвестная ошибка"))
    return sanitize_dashes(txt).strip() or "Неизвестная ошибка"


def _parse_bool(value: Any, *, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    low = str(value).strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off", ""):
        return False
    return default


def _parse_vacancy_id(body: Mapping[str, Any]) -> tuple[int | None, str | None]:
    raw_vid = body.get("vacancy_id") if body.get("vacancy_id") is not None else body.get("id")
    if raw_vid is None or str(raw_vid).strip() == "":
        return None, None
    try:
        vid = int(str(raw_vid).strip())
    except (TypeError, ValueError):
        return None, "Поле vacancy_id должно быть целым положительным числом."
    if vid <= 0:
        return None, "Поле vacancy_id должно быть положительным числом."
    return vid, None


def _resolve_vacancy(
    db: Any,
    body: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, tuple[dict[str, Any], int] | None]:
    vid, err = _parse_vacancy_id(body)
    if err is not None:
        return None, ({"ok": False, "error": _clean_err(err)}, int(HTTPStatus.BAD_REQUEST))

    inline_vac = body.get("vacancy") if isinstance(body.get("vacancy"), Mapping) else None
    if vid is None:
        return (dict(inline_vac) if inline_vac is not None else None), None

    vac_row: dict[str, Any] | None = None
    if db is not None and hasattr(db, "get_vacancy_by_id") and callable(db.get_vacancy_by_id):
        try:
            got = db.get_vacancy_by_id(vid)
            if isinstance(got, Mapping):
                vac_row = dict(got)
        except Exception as exc:
            logger.debug("Ошибка чтения вакансии #%s в v43_simulator_api: %s", vid, exc)

    if vac_row is None and inline_vac is not None:
        vac_row = dict(inline_vac)
    if vac_row is None:
        return None, (
            {"ok": False, "error": f"Вакансия #{vid} не найдена."},
            int(HTTPStatus.NOT_FOUND),
        )
    return vac_row, None


def _unwrap_app_config(config: Any) -> Any:
    if config is None:
        return None
    if hasattr(config, "config"):
        inner = config.config
        if inner is not None:
            return inner
    return config


def _resolve_profile(config: Any, body: Mapping[str, Any], vacancy: dict[str, Any] | None) -> Any:
    if isinstance(body.get("profile"), Mapping):
        return dict(body["profile"])

    app_cfg = _unwrap_app_config(config)
    if app_cfg is None:
        return None

    # Если передан сам ProfileConfig или dict профиля без списка profiles
    if isinstance(app_cfg, ProfileConfig):
        return app_cfg
    if isinstance(app_cfg, Mapping) and not isinstance(app_cfg.get("profiles"), list):
        return dict(app_cfg)

    profiles = getattr(app_cfg, "profiles", None)
    if profiles is None and isinstance(app_cfg, Mapping):
        profiles = app_cfg.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        return None

    raw_pid = str(body.get("profile_id") or "").strip()
    if not raw_pid and isinstance(vacancy, Mapping):
        raw_pid = str(vacancy.get("profile_id") or "").strip()
    req_pid = sanitize_profile_id(raw_pid) if raw_pid else ""

    active_raw = getattr(app_cfg, "active_profile_id", None)
    if active_raw is None and isinstance(app_cfg, Mapping):
        active_raw = app_cfg.get("active_profile_id")
    active_pid = sanitize_profile_id(str(active_raw or ""))

    def _pid_of(item: Any) -> str:
        if isinstance(item, Mapping):
            return sanitize_profile_id(str(item.get("id") or ""))
        return sanitize_profile_id(str(getattr(item, "id", "") or ""))

    def _enabled_of(item: Any) -> bool:
        if isinstance(item, Mapping):
            return bool(item.get("enabled", True))
        return bool(getattr(item, "enabled", True))

    if req_pid:
        found = next((p for p in profiles if _pid_of(p) == req_pid), None)
        if found is not None:
            return found
    if active_pid:
        found = next((p for p in profiles if _pid_of(p) == active_pid), None)
        if found is not None:
            return found
    return next((p for p in profiles if _enabled_of(p)), profiles[0])


def _resolve_llm_router(config: Any, body: Mapping[str, Any], llm_router: Any = None) -> Any:
    if not _parse_bool(body.get("use_llm"), default=True):
        return None
    if llm_router is not None:
        return llm_router.for_smart() if hasattr(llm_router, "for_smart") and callable(llm_router.for_smart) else llm_router

    app_cfg = _unwrap_app_config(config)
    if app_cfg is None:
        return None

    llm_cfg = getattr(app_cfg, "llm", None)
    if llm_cfg is None and isinstance(app_cfg, Mapping):
        llm_cfg = app_cfg.get("llm")
    if llm_cfg is None:
        return None

    try:
        router = LLMRouter.from_config(llm_cfg)
        return router.for_smart() if hasattr(router, "for_smart") and callable(router.for_smart) else router
    except Exception as exc:
        logger.debug("LLMRouter недоступен в v43_simulator_api, переход на fallback: %s", exc)
        return None


def _extract_lang_and_gender(body: Mapping[str, Any]) -> tuple[str | None, str | None]:
    raw_gm = body.get("gender_mode")
    gm = str(raw_gm).strip().lower() if raw_gm is not None and str(raw_gm).strip() else None
    raw_tl = body.get("target_language")
    tl = str(raw_tl).strip().lower() if raw_tl is not None and str(raw_tl).strip() else None
    return gm, tl


def handle_sim_question(
    db: Any,
    config: Any,
    body: dict[str, Any] | None,
    *,
    llm_router: Any = None,
) -> tuple[dict[str, Any], int]:
    """Обработчик `POST /api/v4/interview-sim/question`."""
    safe_body = body if isinstance(body, dict) else {}

    raw_mode = safe_body.get("mode", "warmup")
    mode = str(raw_mode if raw_mode is not None else "warmup").strip().lower()
    if mode not in _VALID_MODES:
        return (
            {"ok": False, "error": "Недопустимый режим mode. Используйте warmup, hr, tech или tricky."},
            int(HTTPStatus.BAD_REQUEST),
        )

    history = safe_body.get("history")
    if history is not None and not isinstance(history, list):
        return (
            {"ok": False, "error": "Поле history должно быть списком."},
            int(HTTPStatus.BAD_REQUEST),
        )

    vacancy, vac_err = _resolve_vacancy(db, safe_body)
    if vac_err is not None:
        return vac_err

    profile = _resolve_profile(config, safe_body, vacancy)
    router = _resolve_llm_router(config, safe_body, llm_router)
    gm, tl = _extract_lang_and_gender(safe_body)

    try:
        result = generate_interview_question(
            vacancy,
            profile,
            mode=mode,
            history=history,
            llm_router=router,
            gender_mode=gm,
            target_language=tl,
        )
        return result, int(HTTPStatus.OK)
    except ValueError as exc:
        return ({"ok": False, "error": _clean_err(exc)}, int(HTTPStatus.BAD_REQUEST))
    except Exception as exc:
        logger.exception("Ошибка POST /api/v4/interview-sim/question")
        return ({"ok": False, "error": _clean_err(exc)}, int(HTTPStatus.INTERNAL_SERVER_ERROR))


def handle_sim_evaluate(
    db: Any,
    config: Any,
    body: dict[str, Any] | None,
    *,
    llm_router: Any = None,
) -> tuple[dict[str, Any], int]:
    """Обработчик `POST /api/v4/interview-sim/evaluate`."""
    safe_body = body if isinstance(body, dict) else {}

    question = str(safe_body.get("question") or "").strip()
    user_answer = str(safe_body.get("user_answer") or "").strip()
    if not question:
        return (
            {"ok": False, "error": "Поле question обязательно и не может быть пустым."},
            int(HTTPStatus.BAD_REQUEST),
        )
    if not user_answer:
        return (
            {"ok": False, "error": "Поле user_answer обязательно и не может быть пустым."},
            int(HTTPStatus.BAD_REQUEST),
        )

    raw_mode = safe_body.get("mode")
    mode = str(raw_mode).strip().lower() if raw_mode is not None and str(raw_mode).strip() else None

    vacancy, vac_err = _resolve_vacancy(db, safe_body)
    if vac_err is not None:
        return vac_err

    profile = _resolve_profile(config, safe_body, vacancy)
    router = _resolve_llm_router(config, safe_body, llm_router)
    gm, tl = _extract_lang_and_gender(safe_body)

    try:
        result = evaluate_interview_answer(
            vacancy,
            profile,
            question,
            user_answer,
            llm_router=router,
            mode=mode,
            gender_mode=gm,
            target_language=tl,
        )
        return result, int(HTTPStatus.OK)
    except ValueError as exc:
        return ({"ok": False, "error": _clean_err(exc)}, int(HTTPStatus.BAD_REQUEST))
    except Exception as exc:
        logger.exception("Ошибка POST /api/v4/interview-sim/evaluate")
        return ({"ok": False, "error": _clean_err(exc)}, int(HTTPStatus.INTERNAL_SERVER_ERROR))


def handle_hr_reply_suggest(
    db: Any,
    config: Any,
    body: dict[str, Any] | None,
    *,
    llm_router: Any = None,
) -> tuple[dict[str, Any], int]:
    """Обработчик `POST /api/v4/hr-reply/suggest`."""
    safe_body = body if isinstance(body, dict) else {}

    hr_message = str(safe_body.get("hr_message") or "").strip()
    if not hr_message:
        return (
            {"ok": False, "error": "Поле hr_message обязательно и не может быть пустым."},
            int(HTTPStatus.BAD_REQUEST),
        )

    user_goal = str(safe_body.get("user_goal") or "").strip()
    vacancy, vac_err = _resolve_vacancy(db, safe_body)
    if vac_err is not None:
        return vac_err

    profile = _resolve_profile(config, safe_body, vacancy)
    router = _resolve_llm_router(config, safe_body, llm_router)
    gm, tl = _extract_lang_and_gender(safe_body)

    try:
        result = suggest_hr_replies(
            hr_message=hr_message,
            profile=profile,
            vacancy=vacancy,
            user_goal=user_goal,
            gender_mode=gm,
            target_language=tl,
            llm_router=router,
        )
        return result, int(HTTPStatus.OK)
    except ValueError as exc:
        return ({"ok": False, "error": _clean_err(exc)}, int(HTTPStatus.BAD_REQUEST))
    except Exception as exc:
        logger.exception("Ошибка POST /api/v4/hr-reply/suggest")
        return ({"ok": False, "error": _clean_err(exc)}, int(HTTPStatus.INTERNAL_SERVER_ERROR))


def _normalize_audio_mime(raw_mime: Any) -> str:
    cleaned = str(raw_mime or "audio/webm").split(";", 1)[0].strip().lower()
    if cleaned in _MIME_EXT_MAP:
        return cleaned
    if cleaned.startswith("audio/"):
        return cleaned
    return "audio/webm"


def _resolve_stt_keys(base_dir: Path | None = None, config: Any = None) -> tuple[str, list[str]]:
    """Извлекает ключи Groq и Gemini из окружения, .env и конфига."""
    groq_raw = str(os.environ.get("GROQ_API_KEY") or "").strip()
    gemini_raw = str(os.environ.get("GEMINI_API_KEY") or "").strip()

    if base_dir is not None and (not groq_raw or not gemini_raw):
        env_path = Path(base_dir) / ".env"
        if env_path.is_file():
            try:
                vals = dotenv_values(env_path)
                if not groq_raw:
                    groq_raw = str(vals.get("GROQ_API_KEY") or "").strip()
                if not gemini_raw:
                    gemini_raw = str(vals.get("GEMINI_API_KEY") or "").strip()
            except Exception as exc:
                logger.debug("Не удалось прочитать .env для STT: %s", exc)

    app_cfg = _unwrap_app_config(config)
    if app_cfg is not None and (not groq_raw or not gemini_raw):
        llm_cfg = getattr(app_cfg, "llm", None)
        if llm_cfg is None and isinstance(app_cfg, Mapping):
            llm_cfg = app_cfg.get("llm")
        providers = getattr(llm_cfg, "providers", None)
        if providers is None and isinstance(llm_cfg, Mapping):
            providers = llm_cfg.get("providers")
        if isinstance(providers, list):
            for prov in providers:
                if isinstance(prov, Mapping):
                    p_name = str(prov.get("provider_name") or prov.get("provider") or "").lower()
                    p_key = str(prov.get("api_key") or "").strip()
                    p_env = str(prov.get("api_key_env") or "").strip()
                else:
                    p_name = str(getattr(prov, "provider_name", "") or getattr(prov, "provider", "")).lower()
                    p_key = str(getattr(prov, "api_key", "") or "").strip()
                    p_env = str(getattr(prov, "api_key_env", "") or "").strip()
                if not p_key and p_env:
                    p_key = str(os.environ.get(p_env) or "").strip()
                if not p_key:
                    continue
                if "groq" in p_name and not groq_raw:
                    groq_raw = p_key
                elif "gemini" in p_name and not gemini_raw:
                    gemini_raw = p_key

    groq_keys = parse_api_keys(groq_raw)
    gemini_keys = parse_api_keys(gemini_raw)
    return (groq_keys[0] if groq_keys else ""), gemini_keys


def _transcribe_via_groq(
    audio_bytes: bytes,
    mime_type: str,
    language: str,
    api_key: str,
    *,
    timeout: float = 35.0,
) -> str:
    ext = _MIME_EXT_MAP.get(mime_type, "webm")
    resp = requests.post(
        _GROQ_TRANSCRIBE_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        files={"file": (f"speech.{ext}", audio_bytes, mime_type)},
        data={
            "model": _GROQ_WHISPER_MODEL,
            "language": language,
            "response_format": "json",
        },
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Groq HTTP {resp.status_code}")
    data = resp.json()
    if not isinstance(data, dict):
        raise RuntimeError("Некорректный формат ответа Groq")
    return sanitize_dashes(_EMOJI_RE.sub("", str(data.get("text") or ""))).strip()


def _transcribe_via_gemini(
    audio_b64: str,
    mime_type: str,
    language: str,
    api_keys: list[str],
    *,
    timeout: float = 40.0,
) -> str:
    lang_label = "английском" if language == "en" else "русском"
    sys_prompt = (
        f"Дословно расшифруй речь кандидата на {lang_label} языке. "
        "Не выдумывай слова, не добавляй комментариев, оценок, кавычек или префиксов. "
        "Верни только чистый текст сказанного. Если речи нет, верни пустую строку."
    )
    payload = {
        "systemInstruction": {"parts": [{"text": sys_prompt}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": f"Расшифруй аудиозапись дословно на {lang_label} языке."},
                    {"inlineData": {"mimeType": mime_type, "data": audio_b64}},
                ],
            }
        ],
        "generationConfig": {"temperature": 0.0},
    }

    last_err: Exception | None = None
    for key in api_keys:
        try:
            resp = requests.post(
                _GEMINI_STT_URL,
                headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                json=payload,
                timeout=timeout,
            )
            if resp.status_code != 200:
                last_err = RuntimeError(f"Gemini HTTP {resp.status_code}")
                continue
            data = resp.json()
            candidates = data.get("candidates") if isinstance(data, dict) else None
            if not isinstance(candidates, list) or not candidates:
                return ""
            parts = candidates[0].get("content", {}).get("parts", [])
            text_chunks = [str(p.get("text") or "") for p in parts if isinstance(p, dict)]
            raw_text = " ".join(c.strip() for c in text_chunks if c.strip())
            return sanitize_dashes(_EMOJI_RE.sub("", raw_text)).strip()
        except Exception as exc:
            last_err = exc
            continue
    if last_err is not None:
        raise last_err
    raise RuntimeError("Нет доступного ключа Gemini")


def handle_sim_transcribe(
    body: dict[str, Any] | None,
    *,
    base_dir: Path | None = None,
    config: Any = None,
) -> tuple[dict[str, Any], int]:
    """Обработчик `POST /api/v4/interview-sim/transcribe` (Groq Whisper -> Gemini fallback)."""
    safe_body = body if isinstance(body, dict) else {}
    raw_b64 = str(safe_body.get("audio_b64") or "").strip()
    if not raw_b64:
        return (
            {"ok": False, "error": "Аудиоданные audio_b64 пусты."},
            int(HTTPStatus.BAD_REQUEST),
        )

    clean_b64 = _DATA_URI_PREFIX_RE.sub("", raw_b64).strip()
    try:
        audio_bytes = base64.b64decode(clean_b64.encode("ascii"), validate=True)
    except (ValueError, binascii.Error, UnicodeEncodeError):
        return (
            {"ok": False, "error": "Некорректный формат аудиоданных base64."},
            int(HTTPStatus.BAD_REQUEST),
        )

    if not audio_bytes:
        return (
            {"ok": False, "error": "Запись пуста, попробуйте проговорить ответ ещё раз."},
            int(HTTPStatus.BAD_REQUEST),
        )
    if len(audio_bytes) > _MAX_AUDIO_BYTES:
        return (
            {"ok": False, "error": "Размер аудиозаписи превышает 8 МБ."},
            int(HTTPStatus.BAD_REQUEST),
        )

    mime_type = _normalize_audio_mime(safe_body.get("mime_type"))
    raw_lang = str(safe_body.get("language") or "ru").strip().lower()
    language = "en" if raw_lang == "en" else "ru"

    groq_key, gemini_keys = _resolve_stt_keys(base_dir=base_dir, config=config)
    if not groq_key and not gemini_keys:
        return (
            {"ok": False, "error": _NO_STT_KEY_MSG},
            int(HTTPStatus.BAD_REQUEST),
        )

    canonical_b64 = base64.b64encode(audio_bytes).decode("ascii")
    if groq_key:
        try:
            text = _transcribe_via_groq(audio_bytes, mime_type, language, groq_key)
            return ({"ok": True, "text": text, "provider": "groq"}, int(HTTPStatus.OK))
        except Exception as exc:
            logger.warning("Groq Whisper STT недоступен, пробую fallback Gemini: %s", exc)

    if gemini_keys:
        try:
            text = _transcribe_via_gemini(canonical_b64, mime_type, language, gemini_keys)
            return ({"ok": True, "text": text, "provider": "gemini"}, int(HTTPStatus.OK))
        except Exception as exc:
            logger.warning("Gemini STT завершился ошибкой: %s", exc)

    return (
        {
            "ok": False,
            "error": "Не удалось распознать речь. Проверьте подключение и лимиты ключей Gemini/Groq.",
        },
        int(HTTPStatus.BAD_GATEWAY),
    )


def _default_resolve_db_and_config(base_dir: Path | None) -> tuple[VacancyDB | None, Any]:
    if base_dir is None:
        return None, None
    cfg_path = base_dir / "config.yaml"
    try:
        if cfg_path.exists():
            settings = load_runtime_settings(config_path=cfg_path, base_dir=base_dir)
            return VacancyDB(settings.db_path, settings.config.tz_offset_hours), settings.config
        db_path = base_dir / "vacancies.db"
        if db_path.exists():
            return VacancyDB(db_path), None
    except Exception as exc:
        logger.debug("Не удалось загрузить БД/конфиг в v43_simulator_api: %s", exc)
    return None, None


def handle_v43_simulator_post(
    raw_url_path: str,
    body: dict[str, Any] | None,
    *,
    base_dir: Path | None = None,
    db: Any = None,
    config: Any = None,
    resolve_db_fn: Callable[[Path], tuple[VacancyDB, Path]] | None = None,
    resolve_profile_router_fn: Callable[..., tuple[ProfileConfig, LLMRouter | None, Any]] | None = None,
    append_log: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], int] | None:
    """Единый маршрутизатор POST-запросов `/api/v4/interview-sim/*` и `/api/v4/hr-reply/suggest`."""
    path = raw_url_path.split("?", 1)[0]
    if path not in SIMULATOR_ROUTES:
        return None

    safe_body = body if isinstance(body, dict) else {}
    resolved_db = db
    resolved_cfg = config
    resolved_router: Any = None

    if resolved_db is None and base_dir is not None:
        if resolve_db_fn is not None:
            try:
                resolved_db, _ = resolve_db_fn(base_dir)
            except Exception as exc:
                logger.debug("resolve_db_fn недоступен в v43_simulator_api: %s", exc)
        else:
            resolved_db, auto_cfg = _default_resolve_db_and_config(base_dir)
            if resolved_cfg is None:
                resolved_cfg = auto_cfg

    if base_dir is not None and resolve_profile_router_fn is not None:
        raw_pid = str(safe_body.get("profile_id") or "").strip()
        req_pid = sanitize_profile_id(raw_pid) if raw_pid else None
        try:
            prof, rtr, _ = resolve_profile_router_fn(base_dir, req_pid, require_llm=False)
            if resolved_cfg is None and prof is not None:
                resolved_cfg = prof
            resolved_router = rtr
        except Exception as exc:
            logger.debug("resolve_profile_router_fn недоступен в v43_simulator_api: %s", exc)
    elif resolved_cfg is None and base_dir is not None:
        _, resolved_cfg = _default_resolve_db_and_config(base_dir)

    if path == "/api/v4/interview-sim/question":
        res, status = handle_sim_question(resolved_db, resolved_cfg, safe_body, llm_router=resolved_router)
        if append_log is not None and status == int(HTTPStatus.OK):
            append_log(f"[V4.3] Сгенерирован вопрос симулятора ({safe_body.get('mode') or 'hr'}).")
        return res, status

    if path == "/api/v4/interview-sim/evaluate":
        res, status = handle_sim_evaluate(resolved_db, resolved_cfg, safe_body, llm_router=resolved_router)
        if append_log is not None and status == int(HTTPStatus.OK):
            append_log(f"[V4.3] Разобран ответ в симуляторе (балл: {res.get('score_10')}/10).")
        return res, status

    if path == "/api/v4/interview-sim/transcribe":
        res, status = handle_sim_transcribe(safe_body, base_dir=base_dir, config=resolved_cfg)
        if append_log is not None and status == int(HTTPStatus.OK):
            append_log(f"[V4.3] Распознан голосовой ответ ({res.get('provider')}).")
        return res, status

    if path == "/api/v4/hr-reply/suggest":
        res, status = handle_hr_reply_suggest(resolved_db, resolved_cfg, safe_body, llm_router=resolved_router)
        if append_log is not None and status == int(HTTPStatus.OK):
            append_log(f"[V4.3] Подобраны 3 ответа HR (тема: {res.get('detected_topic')}).")
        return res, status

    return None


__all__ = [
    "SIMULATOR_ROUTES",
    "handle_hr_reply_suggest",
    "handle_sim_evaluate",
    "handle_sim_question",
    "handle_sim_transcribe",
    "handle_v43_simulator_post",
]
