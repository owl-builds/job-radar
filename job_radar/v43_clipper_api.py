"""API-модуль расширения «Отклик Клиппер» v4.3.0: строгий CORS, ping и анализ открытой вакансии."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from job_radar import __version__
from job_radar.config_schema import (
    AppConfig,
    ProfileConfig,
    RuntimeSettings,
    load_runtime_settings,
    sanitize_profile_id,
)
from job_radar.extension_installer import (
    detect_chromium_browsers,
    launch_browser_extension_install,
    open_extension_folder,
    resolve_extension_dir,
)
from job_radar.llm.auditor import generate_cover_letter_for_vacancy
from job_radar.llm.letter_guard import (
    _resolve_profile_gender_and_lang,
    sanitize_ai_style_markers,
    validate_and_fix_cover_letter,
)
from job_radar.v42_filters_api import _resolve_profile_and_rates, manual_import_vacancy

logger = logging.getLogger(__name__)

CLIPPER_ROUTES: tuple[str, ...] = (
    "/api/v4/clipper/ping",
    "/api/v4/clipper/analyze",
)
CLIPPER_INSTALLER_GET_ROUTES: tuple[str, ...] = (
    "/api/v4/clipper/install-info",
)
CLIPPER_INSTALLER_POST_ROUTES: tuple[str, ...] = (
    "/api/v4/clipper/install-launch",
    "/api/v4/clipper/open-folder",
)
DEFAULT_CLIPPER_PORT = 18765
CLIPPER_PORT_POOL: tuple[int, ...] = (18765, 18766, 18767, 18768, 18769)


def _compute_web_dist_hash(base_dir: Path | None = None) -> str:
    """Вычисляет короткий SHA-256 хеш файла job_radar/web_dist/index.html."""
    pkg_dir = (Path(base_dir) / "job_radar") if base_dir is not None else Path(__file__).resolve().parent
    index_path = pkg_dir / "web_dist" / "index.html"
    try:
        if not index_path.is_file():
            return ""
        return hashlib.sha256(index_path.read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


_STARTUP_WEB_DIST_HASH = _compute_web_dist_hash()

__all__ = [
    "CLIPPER_INSTALLER_GET_ROUTES",
    "CLIPPER_INSTALLER_POST_ROUTES",
    "CLIPPER_PORT_POOL",
    "CLIPPER_ROUTES",
    "DEFAULT_CLIPPER_PORT",
    "get_clipper_cors_headers",
    "handle_clipper_analyze",
    "handle_clipper_install_info",
    "handle_clipper_ping",
    "handle_v43_clipper_get",
    "handle_v43_clipper_options",
    "handle_v43_clipper_post",
    "is_allowed_clipper_origin",
    "normalize_vacancy_url",
]

_ALLOWED_EXTENSION_ORIGIN_RE = re.compile(
    r"^(?:chrome|moz|edge)-extension://[A-Za-z0-9._-]+$"
)
_ALLOWED_LOCALHOST_ORIGIN_RE = re.compile(
    r"^http://(?:127\.0\.0\.1|localhost)(?::(\d{1,5}))?$"
)

_TRACKING_QUERY_KEYS: frozenset[str] = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "yclid",
        "hhtmfrom",
        "hhtmfromlabel",
        "searchsessionid",
        "trk",
        "trackingid",
        "refid",
        "alternatechannel",
        "ref",
        "referrer",
        "source",
        "srch",
    }
)


def _no_em_dash(value: Any) -> str:
    txt = str(value or "")
    if not txt:
        return ""
    txt = sanitize_ai_style_markers(txt)
    txt = re.sub(r"(\d)\s*[\u2014\u2013]\s*(\d)", r"\1-\2", txt)
    txt = re.sub(r"\s*[\u2014\u2013]\s*", " - ", txt)
    return re.sub(r"[ \t]{2,}", " ", txt).strip()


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


def is_allowed_clipper_origin(origin: str | None) -> bool:
    """Проверяет, разрешён ли CORS-источник для запросов Отклик Клиппера."""
    clean = str(origin or "").strip()
    if not clean or clean in ("*", "null"):
        return False
    if _ALLOWED_EXTENSION_ORIGIN_RE.fullmatch(clean):
        return True
    m_local = _ALLOWED_LOCALHOST_ORIGIN_RE.fullmatch(clean)
    if m_local:
        port_raw = m_local.group(1)
        if port_raw is None:
            return True
        port = int(port_raw)
        return 1 <= port <= 65535
    return False


def get_clipper_cors_headers(origin: str | None) -> dict[str, str]:
    """Возвращает строгие CORS-заголовки только для расширений браузера и localhost."""
    clean = str(origin or "").strip()
    if not is_allowed_clipper_origin(clean):
        return {}
    return {
        "Access-Control-Allow-Origin": clean,
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
        "Access-Control-Max-Age": "600",
        "Vary": "Origin",
    }


def normalize_vacancy_url(raw_url: str) -> str:
    """Нормализует URL вакансии: удаляет якорь и трекинговые query-параметры."""
    clean = str(raw_url or "").strip()
    if not clean:
        return ""
    try:
        parsed = urlparse(clean)
    except Exception:
        return clean
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return clean

    filtered_qs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_QUERY_KEYS
    ]
    new_query = urlencode(filtered_qs, doseq=True)
    path = parsed.path
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), path, "", new_query, ""))


def _split_points(raw_value: Any, *, max_items: int = 6) -> list[str]:
    if raw_value is None:
        return []
    items: list[str] = []
    if isinstance(raw_value, (list, tuple)):
        candidates = [str(x or "") for x in raw_value]
    else:
        txt = _no_em_dash(raw_value)
        if not txt:
            return []
        if "\n" in txt or ";" in txt:
            candidates = re.split(r"[\n;]+", txt)
        elif "•" in txt:
            candidates = txt.split("•")
        elif txt.count(",") >= 1 and len(txt) <= 280:
            candidates = txt.split(",")
        else:
            candidates = [txt]

    seen: set[str] = set()
    for part in candidates:
        clean = _no_em_dash(part).strip(" -*.\t")
        if len(clean) < 2:
            continue
        key = clean.lower()
        if key in seen:
            continue
        seen.add(key)
        items.append(clean[:200])
        if len(items) >= max_items:
            break
    return items


def _score_to_verdict(score: int) -> str:
    if score >= 80:
        return "Отличное совпадение"
    if score >= 65:
        return "Хорошее совпадение"
    if score >= 50:
        return "Частичное совпадение"
    return "Слабое совпадение"


def _resolve_active_profile_info(
    config: Any = None,
    *,
    base_dir: Path | None = None,
) -> tuple[str, str]:
    """Возвращает пару (active_profile_name, active_profile_id)."""
    prof: ProfileConfig | None = None
    if config is not None:
        prof, _, _ = _resolve_profile_and_rates(config, None)
    elif base_dir is not None:
        cfg_path = Path(base_dir) / "config.yaml"
        if cfg_path.exists():
            try:
                settings = load_runtime_settings(config_path=cfg_path, base_dir=Path(base_dir))
                prof, _, _ = _resolve_profile_and_rates(settings, None)
            except Exception as exc:
                logger.debug("clipper ping: не удалось прочитать конфиг %s: %s", cfg_path, exc)

    if prof is None:
        return "default", "default"
    pid = str(prof.id or "default").strip() or "default"
    name = _no_em_dash(getattr(prof, "name", "") or "") or pid
    return name, pid


def _build_offline_cover_letter(
    *,
    title: str,
    company: str,
    pros: list[str],
    profile: ProfileConfig | None,
) -> str:
    """Формирует честный локальный черновик письма при отсутствии LLM."""
    gender_mode, target_lang = _resolve_profile_gender_and_lang(profile)
    clean_title = _no_em_dash(title) or "Vacancy"
    clean_company = _no_em_dash(company)
    highlights = ", ".join(pros[:3]) if pros else ""

    contacts: list[str] = []
    if profile is not None:
        if getattr(profile, "email", ""):
            contacts.append(f"Email: {str(profile.email).strip()}")
        if getattr(profile, "telegram_contact", ""):
            contacts.append(f"Telegram: {str(profile.telegram_contact).strip()}")
        if getattr(profile, "portfolio_url", ""):
            contacts.append(f"Portfolio: {str(profile.portfolio_url).strip()}")
    contact_block = "\n".join(contacts)

    if target_lang == "en":
        org_part = f" at {clean_company}" if clean_company and clean_company.lower() != "прямой работодатель" else ""
        fit_line = (
            f"My relevant experience matches the role requirements: {highlights}."
            if highlights
            else "I carefully reviewed the role requirements and would like to discuss how my background fits."
        )
        lines = [
            "Hello!",
            "",
            f"I am interested in the {clean_title} position{org_part}.",
            fit_line,
            "",
            "I am ready to answer your questions and discuss next steps.",
        ]
        if contact_block:
            lines.extend(["", contact_block])
        return "\n".join(lines).strip()

    org_part_ru = (
        f" в компании «{clean_company}»"
        if clean_company and clean_company.lower() not in ("прямой работодатель", "linkedin")
        else ""
    )
    if gender_mode == "female":
        intro = f"Я изучила вакансию «{clean_title}»{org_part_ru} и хочу откликнуться."
        ready = "Готова обсудить задачи и ответить на вопросы."
    elif gender_mode == "male":
        intro = f"Я изучил вакансию «{clean_title}»{org_part_ru} и хочу откликнуться."
        ready = "Готов обсудить задачи и ответить на вопросы."
    else:
        intro = f"Вакансия «{clean_title}»{org_part_ru} соответствует моему профилю."
        ready = "С удовольствием обсудим задачи и детали взаимодействия."

    fit_line_ru = (
        f"Ключевые совпадения по опыту: {highlights}."
        if highlights
        else "По содержанию задач вижу пересечение с моим практическим опытом."
    )
    lines_ru = [
        "Здравствуйте!",
        "",
        intro,
        fit_line_ru,
        "",
        ready,
    ]
    if contact_block:
        lines_ru.extend(["", contact_block])
    return "\n".join(lines_ru).strip()


def _load_profile_context_for_letter(db: Any, profile_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rules: list[dict[str, Any]] = []
    examples: list[dict[str, Any]] = []
    if hasattr(db, "list_learning_rules"):
        try:
            rules = list(db.list_learning_rules(profile_id, enabled_only=True) or [])
        except Exception:
            rules = []
    if hasattr(db, "list_letter_examples"):
        try:
            examples = list(db.list_letter_examples(profile_id, limit=20) or [])
        except Exception:
            examples = []
    return rules, examples


def _sanitize_cover_letter(
    raw_letter: str,
    *,
    profile: ProfileConfig | None,
    vacancy_description: str,
) -> str:
    cleaned = _no_em_dash(raw_letter)
    if not cleaned:
        return ""
    guarded, _warnings = validate_and_fix_cover_letter(
        cleaned,
        profile=profile,
        vacancy_description=vacancy_description,
    )
    return _no_em_dash(guarded)[:3500]


def _ensure_cover_letter_for_row(
    *,
    db: Any,
    row: dict[str, Any],
    profile: ProfileConfig | None,
    router: Any,
    pros_list: list[str],
    generate_letter: bool,
) -> str:
    existing_letter = str(row.get("cover_letter") or "").strip()
    description = str(row.get("description") or "")
    if existing_letter:
        return _sanitize_cover_letter(
            existing_letter,
            profile=profile,
            vacancy_description=description,
        )
    if not generate_letter:
        return ""

    letter_text = ""
    letter_model = ""
    eff_pid = str(row.get("profile_id") or (profile.id if profile is not None else "default"))

    if router is not None and getattr(router, "is_available", False) and profile is not None:
        rules, examples = _load_profile_context_for_letter(db, eff_pid)
        try:
            gen = generate_cover_letter_for_vacancy(
                row,
                profile,
                router,
                learning_rules=rules,
                letter_examples=examples,
            )
            letter_text = str(gen.get("cover_letter") or "").strip()
            letter_model = str(gen.get("llm_model") or "").strip()
        except Exception as exc:
            logger.warning("Отклик Клиппер: не удалось сгенерировать письмо через LLM: %s", exc)

    if not letter_text:
        letter_text = _build_offline_cover_letter(
            title=str(row.get("title") or ""),
            company=str(row.get("company") or ""),
            pros=pros_list,
            profile=profile,
        )
        if not letter_model:
            letter_model = "local-fallback"

    final_letter = _sanitize_cover_letter(
        letter_text,
        profile=profile,
        vacancy_description=description,
    )

    if final_letter and hasattr(db, "set_vacancy_cover_letter") and row.get("id"):
        try:
            db.set_vacancy_cover_letter(
                int(row["id"]),
                final_letter,
                cover_letter_model=letter_model or None,
                is_bot_draft=True,
            )
        except Exception as exc:
            logger.debug("Отклик Клиппер: не удалось сохранить письмо для id=%s: %s", row.get("id"), exc)

    return final_letter


def _format_analyze_response(
    *,
    row: dict[str, Any],
    profile: ProfileConfig | None,
    cover_letter: str,
    already_existed: bool,
) -> dict[str, Any]:
    score = max(0, min(100, int(row.get("score") or 0)))
    pros_list = _split_points(row.get("pros"), max_items=6)
    cons_list = _split_points(row.get("cons"), max_items=5)
    for flag in _split_points(row.get("red_flags"), max_items=3):
        if flag.lower() not in {c.lower() for c in cons_list}:
            cons_list.append(flag)

    title = _no_em_dash(row.get("title") or "") or "Вакансия"
    company = _no_em_dash(row.get("company") or "") or "Прямой работодатель"
    summary = _no_em_dash(row.get("summary") or "")
    if not summary:
        summary = f"Вакансия «{title}» сохранена в Отклике с оценкой {score}%."

    final_letter = _sanitize_cover_letter(
        cover_letter,
        profile=profile,
        vacancy_description=str(row.get("description") or ""),
    )

    return {
        "ok": True,
        "vacancy_id": int(row.get("id") or 0),
        "title": title,
        "company": company,
        "score": score,
        "verdict": _no_em_dash(_score_to_verdict(score)),
        "pros": [_no_em_dash(p) for p in pros_list],
        "cons": [_no_em_dash(c) for c in cons_list],
        "summary": summary,
        "cover_letter": final_letter,
        "already_existed": bool(already_existed),
    }


def _find_existing_by_url(db: Any, clean_url: str, raw_url: str) -> dict[str, Any] | None:
    if not hasattr(db, "get_vacancy_by_url"):
        return None
    for candidate in (clean_url, raw_url):
        if candidate:
            existing = db.get_vacancy_by_url(candidate)
            if isinstance(existing, dict) and existing.get("id"):
                return existing
    return None


def _compose_raw_text(raw_text: str, salary_text: str) -> str:
    txt = str(raw_text or "").strip()
    sal = str(salary_text or "").strip()
    if sal and sal.lower() not in txt.lower():
        return f"Зарплата: {sal}\n\n{txt}".strip() if txt else f"Зарплата: {sal}"
    return txt


def handle_clipper_ping(
    config: Any = None,
    *,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Обработчик `GET /api/v4/clipper/ping` для проверки доступности локального Отклика."""
    active_name, active_id = _resolve_active_profile_info(config, base_dir=base_dir)
    return {
        "ok": True,
        "app": "Otklik",
        "version": str(__version__),
        "web_dist_hash": _STARTUP_WEB_DIST_HASH,
        "active_profile": active_name,
        "active_profile_id": active_id,
    }


def handle_clipper_analyze(
    db: Any,
    config: Any,
    payload: dict[str, Any],
    *,
    llm_router: Any = None,
) -> dict[str, Any]:
    """Анализирует открытую вакансию из браузера без дублей по URL и возвращает оценку с письмом."""
    if not isinstance(payload, dict):
        raise ValueError("Ожидался JSON-объект с данными вакансии")

    raw_title = str(payload.get("title") or "").strip()
    raw_company = str(payload.get("company") or "").strip()
    raw_url = str(payload.get("url") or "").strip()
    salary_text = str(payload.get("salary_text") or payload.get("salary") or "").strip()
    raw_text = str(payload.get("raw_text") or payload.get("description") or "").strip()
    req_pid = str(payload.get("profile_id") or "").strip()
    generate_letter = _parse_bool(payload.get("generate_letter"), default=True)

    if not raw_text and not raw_title:
        raise ValueError("Передайте название или текст описания вакансии (raw_text)")

    clean_url = normalize_vacancy_url(raw_url)
    profile, _rates, auto_router = _resolve_profile_and_rates(config, req_pid or None)
    active_router = llm_router if llm_router is not None else auto_router

    existing = _find_existing_by_url(db, clean_url, raw_url)
    if existing is not None:
        pros_list = _split_points(existing.get("pros"), max_items=6)
        letter = _ensure_cover_letter_for_row(
            db=db,
            row=existing,
            profile=profile,
            router=active_router,
            pros_list=pros_list,
            generate_letter=generate_letter,
        )
        return _format_analyze_response(
            row=existing,
            profile=profile,
            cover_letter=letter,
            already_existed=True,
        )

    combined_text = _compose_raw_text(raw_text, salary_text)
    import_payload: dict[str, Any] = {
        "title": raw_title,
        "company": raw_company,
        "url": clean_url or raw_url,
        "raw_text": combined_text[:20000],
    }
    if req_pid:
        import_payload["profile_id"] = req_pid

    import_res = manual_import_vacancy(
        db,
        config,
        import_payload,
        llm_router=active_router,
    )
    vid = int(import_res.get("vacancy_id") or 0)
    saved_row = db.get_vacancy_by_id(vid) if (vid > 0 and hasattr(db, "get_vacancy_by_id")) else None
    if not isinstance(saved_row, dict):
        saved_row = {
            "id": vid,
            "title": raw_title or "Вакансия",
            "company": raw_company or "Прямой работодатель",
            "url": clean_url or raw_url,
            "score": int(import_res.get("score") or 0),
            "summary": str(import_res.get("summary") or ""),
            "pros": "",
            "cons": "",
            "red_flags": "",
            "description": combined_text,
            "cover_letter": "",
            "profile_id": profile.id if profile is not None else "default",
        }

    pros_list = _split_points(saved_row.get("pros"), max_items=6)
    letter = _ensure_cover_letter_for_row(
        db=db,
        row=saved_row,
        profile=profile,
        router=active_router,
        pros_list=pros_list,
        generate_letter=generate_letter,
    )

    return _format_analyze_response(
        row=saved_row,
        profile=profile,
        cover_letter=letter,
        already_existed=False,
    )


def handle_v43_clipper_options(
    raw_url_path: str,
    *,
    origin: str | None = None,
) -> tuple[dict[str, str], int] | None:
    """Обрабатывает CORS preflight OPTIONS для маршрутов `/api/v4/clipper/*`."""
    path = raw_url_path.split("?", 1)[0]
    if path not in CLIPPER_ROUTES:
        return None
    headers = get_clipper_cors_headers(origin)
    if not headers:
        return ({}, HTTPStatus.FORBIDDEN)
    return (headers, HTTPStatus.NO_CONTENT)


def _is_loopback_client(client_ip: str | None) -> bool:
    if not client_ip:
        return True
    ip = str(client_ip).strip().lower()
    return ip in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1")


def handle_clipper_install_info(
    base_dir: Path,
    *,
    port: int = DEFAULT_CLIPPER_PORT,
) -> dict[str, Any]:
    """Собирает данные для мастера быстрой установки «Отклик Клиппер»."""
    ext_dir = resolve_extension_dir(base_dir)
    ext_exists = False
    try:
        ext_exists = (ext_dir / "manifest.json").is_file()
    except OSError:
        ext_exists = False

    browsers = detect_chromium_browsers(base_dir)
    any_installed = any(bool(b.get("is_installed")) for b in browsers)
    return {
        "ok": True,
        "extension_exists": ext_exists,
        "extension_path": str(ext_dir),
        "browsers": browsers,
        "any_installed": any_installed,
        "port": int(port or DEFAULT_CLIPPER_PORT),
    }


def handle_v43_clipper_get(
    raw_url_path: str,
    *,
    base_dir: Path,
    resolve_profile_router_fn: Callable[..., tuple[Any, Any, Any]] | None = None,
    client_ip: str | None = None,
    server_port: int | None = None,
) -> tuple[dict[str, Any], int] | None:
    """Обрабатывает `GET /api/v4/clipper/ping` и `GET /api/v4/clipper/install-info`."""
    path = raw_url_path.split("?", 1)[0]
    if path == "/api/v4/clipper/install-info":
        if not _is_loopback_client(client_ip):
            return (
                {"ok": False, "error": "Установщик расширения доступен только локально (127.0.0.1)."},
                HTTPStatus.FORBIDDEN,
            )
        port_val = int(server_port) if server_port else DEFAULT_CLIPPER_PORT
        return (handle_clipper_install_info(base_dir, port=port_val), HTTPStatus.OK)

    if path != "/api/v4/clipper/ping":
        return None

    cfg_arg: AppConfig | RuntimeSettings | ProfileConfig | None = None
    cfg_path = Path(base_dir) / "config.yaml"
    if not cfg_path.exists() and resolve_profile_router_fn is not None:
        try:
            prof, _router, settings_obj = resolve_profile_router_fn(
                base_dir,
                None,
                require_llm=False,
            )
            cfg_arg = settings_obj or prof
        except Exception:
            cfg_arg = None

    return (handle_clipper_ping(cfg_arg, base_dir=base_dir), HTTPStatus.OK)


def handle_v43_clipper_post(
    raw_url_path: str,
    body: dict[str, Any],
    *,
    base_dir: Path,
    resolve_db_fn: Callable[[Path], tuple[Any, Path]],
    resolve_profile_router_fn: Callable[..., tuple[Any, Any, Any]] | None = None,
    append_log: Callable[[str], None] | None = None,
    client_ip: str | None = None,
) -> tuple[dict[str, Any], int] | None:
    """Обрабатывает `POST /api/v4/clipper/{analyze,install-launch,open-folder}`."""
    path = raw_url_path.split("?", 1)[0]
    safe_body = body if isinstance(body, dict) else {}

    if path in CLIPPER_INSTALLER_POST_ROUTES:
        if not _is_loopback_client(client_ip):
            return (
                {"ok": False, "error": "Установщик расширения доступен только локально (127.0.0.1)."},
                HTTPStatus.FORBIDDEN,
            )
        if path == "/api/v4/clipper/open-folder":
            res_folder = open_extension_folder(base_dir)
            status_folder = HTTPStatus.OK if res_folder.get("ok") else HTTPStatus.BAD_REQUEST
            if res_folder.get("ok") and append_log is not None:
                append_log("[CLIPPER] Открыта папка extension в Проводнике Windows.")
            return (res_folder, status_folder)

        browser_id = str(safe_body.get("browser_id") or "").strip()
        open_folder = _parse_bool(safe_body.get("open_folder"), default=True)
        res_launch = launch_browser_extension_install(
            browser_id,
            base_dir=base_dir,
            open_folder=open_folder,
        )
        status_launch = HTTPStatus.OK if res_launch.get("ok") else HTTPStatus.BAD_REQUEST
        if res_launch.get("ok") and append_log is not None:
            append_log(
                f"[CLIPPER] Открыта страница расширений {res_launch.get('browser_name')} "
                f"({res_launch.get('extensions_url')})."
            )
        return (res_launch, status_launch)

    if path != "/api/v4/clipper/analyze":
        return None
    try:
        db_inst, _ = resolve_db_fn(base_dir)
        raw_pid = str(safe_body.get("profile_id") or "").strip()
        req_pid = sanitize_profile_id(raw_pid) if raw_pid else None
        profile_obj = None
        router_obj = None
        settings_obj = None
        if resolve_profile_router_fn is not None:
            try:
                profile_obj, router_obj, settings_obj = resolve_profile_router_fn(
                    base_dir,
                    req_pid,
                    require_llm=False,
                )
            except Exception:
                profile_obj = None

        cfg_arg = settings_obj or profile_obj or (base_dir / "config.yaml")
        res = handle_clipper_analyze(
            db_inst,
            cfg_arg,
            safe_body,
            llm_router=router_obj,
        )
        if append_log is not None:
            flag = "уже в базе" if res.get("already_existed") else "новая"
            append_log(
                f"[CLIPPER] Вакансия #{res['vacancy_id']} ({flag}, score={res['score']}%)."
            )
        return (res, HTTPStatus.OK)
    except Exception as exc:
        logger.exception("Ошибка POST /api/v4/clipper/analyze")
        return ({"ok": False, "error": _no_em_dash(exc)}, HTTPStatus.BAD_REQUEST)
