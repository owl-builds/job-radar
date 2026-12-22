"""Единый HTTP API-адаптер Resume Studio v2 (Отклик v4.2.0) для маршрутов `/api/v4/resume-studio/*`."""

from __future__ import annotations

import base64
import logging
from collections.abc import Callable
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any

import yaml

from job_radar.config_schema import (
    ProfileConfig,
    load_runtime_settings,
    sanitize_profile_id,
)
from job_radar.db import VacancyDB
from job_radar.llm.router import LLMRouter
from job_radar.v4_intel.resume_builder import build_resume_from_scratch
from job_radar.v4_intel.resume_docx import render_resume_docx_bytes
from job_radar.v4_intel.resume_tailor import (
    assemble_improved_resume,
    audit_resume,
    sanitize_dashes,
)

logger = logging.getLogger(__name__)

RESUME_STUDIO_ROUTES: tuple[str, ...] = (
    "/api/v4/resume-studio/audit",
    "/api/v4/resume-studio/assemble",
    "/api/v4/resume-studio/export-docx",
    "/api/v4/resume-studio/build-from-scratch",
    "/api/v4/resume-studio/apply-profile",
)


def _clean_err(exc: Exception | str) -> str:
    return sanitize_dashes(str(exc or "Неизвестная ошибка")).strip() or "Неизвестная ошибка"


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


def _default_resolve_profile_router(
    base_dir: Path,
    profile_id: str | None = None,
) -> tuple[ProfileConfig | None, LLMRouter | None]:
    """Локальный безопасный резолвер профиля и LLMRouter, если внешний callback не передан."""
    cfg_path = base_dir / "config.yaml"
    if not cfg_path.exists():
        return None, None
    try:
        settings = load_runtime_settings(config_path=cfg_path, base_dir=base_dir)
    except Exception as exc:
        logger.debug("Не удалось загрузить runtime settings в v42_resume_api: %s", exc)
        return None, None

    router: LLMRouter | None = None
    try:
        router = LLMRouter.from_config(settings.config.llm)
    except Exception as exc:
        logger.debug("LLMRouter недоступен в v42_resume_api, переход на fallback: %s", exc)
        router = None

    req_pid = sanitize_profile_id(str(profile_id or ""))
    active_pid = sanitize_profile_id(str(settings.config.active_profile_id or ""))
    profile: ProfileConfig | None = None
    profiles = settings.config.profiles
    if profiles:
        if req_pid:
            profile = next((p for p in profiles if p.id == req_pid), None)
        if profile is None and active_pid:
            profile = next((p for p in profiles if p.id == active_pid), None)
        if profile is None:
            profile = next((p for p in profiles if p.enabled), profiles[0])

    return profile, router


def _default_resolve_db(base_dir: Path) -> VacancyDB | None:
    cfg_path = base_dir / "config.yaml"
    try:
        if cfg_path.exists():
            settings = load_runtime_settings(config_path=cfg_path, base_dir=base_dir)
            return VacancyDB(settings.db_path, settings.config.tz_offset_hours)
        db_path = base_dir / "vacancies.db"
        if db_path.exists():
            return VacancyDB(db_path)
    except Exception as exc:
        logger.debug("Не удалось открыть VacancyDB в v42_resume_api: %s", exc)
    return None


def _resolve_profile_and_router_safe(
    *,
    base_dir: Path | None,
    req_pid: str | None,
    resolve_profile_router_fn: Callable[..., tuple[ProfileConfig, LLMRouter | None, Any]] | None,
) -> tuple[ProfileConfig | None, LLMRouter | None]:
    if base_dir is None:
        return None, None
    if resolve_profile_router_fn is not None:
        try:
            profile, router, _ = resolve_profile_router_fn(base_dir, req_pid, require_llm=False)
            return profile, router
        except Exception as exc:
            logger.debug("Ошибка resolve_profile_router_fn в v42_resume_api: %s", exc)
    return _default_resolve_profile_router(base_dir, req_pid)


def _pick_smart_router(router: Any, *, use_llm: bool) -> Any:
    if not use_llm or router is None:
        return None
    return router.for_smart() if hasattr(router, "for_smart") and callable(router.for_smart) else router


def handle_resume_audit(
    body: dict[str, Any],
    *,
    base_dir: Path | None = None,
    resolve_db_fn: Callable[[Path], tuple[VacancyDB, Path]] | None = None,
    resolve_profile_router_fn: Callable[..., tuple[ProfileConfig, LLMRouter | None, Any]] | None = None,
    append_log: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """Обработчик `POST /api/v4/resume-studio/audit`."""
    safe_body = body if isinstance(body, dict) else {}
    raw_pid = str(safe_body.get("profile_id") or "").strip()
    req_pid = sanitize_profile_id(raw_pid) if raw_pid else None
    use_llm = _parse_bool(safe_body.get("use_llm"), default=True)

    raw_vid = safe_body.get("vacancy_id") if safe_body.get("vacancy_id") is not None else safe_body.get("id")
    vacancy_id: int | str | None = None
    if raw_vid is not None and str(raw_vid).strip():
        vid_s = str(raw_vid).strip()
        vacancy_id = int(vid_s) if vid_s.lstrip("-").isdigit() else vid_s

    resume_override_raw = safe_body.get("resume_text")
    resume_override = str(resume_override_raw) if resume_override_raw is not None and str(resume_override_raw).strip() else None

    try:
        profile_obj: Any = safe_body.get("profile") if isinstance(safe_body.get("profile"), dict) else None
        router_obj: Any = None
        if base_dir is not None:
            resolved_prof, router_obj = _resolve_profile_and_router_safe(
                base_dir=base_dir,
                req_pid=req_pid,
                resolve_profile_router_fn=resolve_profile_router_fn,
            )
            if profile_obj is None and resolved_prof is not None:
                profile_obj = resolved_prof

        target_pid = req_pid or (
            str(getattr(profile_obj, "id", "") or (profile_obj.get("id") if isinstance(profile_obj, dict) else ""))
            or "default"
        )

        vacancies: list[dict[str, Any]] = []
        if isinstance(safe_body.get("vacancies"), list):
            vacancies = [dict(v) for v in safe_body["vacancies"] if isinstance(v, dict)]
        elif base_dir is not None:
            db_inst: VacancyDB | None = None
            if resolve_db_fn is not None:
                try:
                    db_inst, _ = resolve_db_fn(base_dir)
                except Exception as exc:
                    logger.debug("resolve_db_fn недоступен в handle_resume_audit: %s", exc)
            else:
                db_inst = _default_resolve_db(base_dir)

            if db_inst is not None:
                vacancies = db_inst.list_vacancies_for_analytics(
                    profile_id=target_pid,
                    include_skipped=False,
                    include_pending=False,
                    desc_max_len=1600,
                )
                if isinstance(vacancy_id, int) and vacancy_id > 0:
                    if not any(int(v.get("id") or 0) == vacancy_id for v in vacancies):
                        one = db_inst.get_vacancy_by_id(vacancy_id)
                        if isinstance(one, dict):
                            vacancies.insert(0, one)

        smart_router = _pick_smart_router(router_obj, use_llm=use_llm)
        audit_res = audit_resume(
            profile_obj or {},
            vacancies,
            vacancy_id=vacancy_id,
            router=smart_router,
            resume_text=resume_override,
        )

        if append_log is not None:
            append_log(
                f"[V4.2] Аудит резюме завершён для профиля «{target_pid}» "
                f"(правок: {len(audit_res.get('edits') or [])}, "
                f"сильных навыков: {len(audit_res.get('highlight_skills') or [])})."
            )

        return (
            {
                "ok": True,
                "profile_id": target_pid,
                **audit_res,
            },
            int(HTTPStatus.OK),
        )
    except Exception as exc:
        logger.exception("Ошибка POST /api/v4/resume-studio/audit")
        return ({"ok": False, "error": _clean_err(exc)}, int(HTTPStatus.BAD_REQUEST))


def handle_resume_assemble(
    body: dict[str, Any],
    *,
    append_log: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """Обработчик `POST /api/v4/resume-studio/assemble`."""
    safe_body = body if isinstance(body, dict) else {}
    base_text = str(
        safe_body.get("base_resume_text")
        if safe_body.get("base_resume_text") is not None
        else (safe_body.get("resume_text") or "")
    )
    accepted_edits = (
        safe_body.get("accepted_edits")
        if "accepted_edits" in safe_body
        else safe_body.get("edits", [])
    )
    if accepted_edits is not None and not isinstance(accepted_edits, list):
        return (
            {"ok": False, "error": "Поле accepted_edits должно быть списком правок."},
            int(HTTPStatus.BAD_REQUEST),
        )

    try:
        assembled = assemble_improved_resume(base_text, accepted_edits or [])
        if append_log is not None:
            append_log(f"[V4.2] Собрано обновлённое резюме (применено правок: {assembled['applied_count']}).")
        return (assembled, int(HTTPStatus.OK))
    except Exception as exc:
        logger.exception("Ошибка POST /api/v4/resume-studio/assemble")
        return ({"ok": False, "error": _clean_err(exc)}, int(HTTPStatus.BAD_REQUEST))


def handle_resume_export_docx(
    body: dict[str, Any],
    *,
    base_dir: Path | None = None,
    resolve_profile_router_fn: Callable[..., tuple[ProfileConfig, LLMRouter | None, Any]] | None = None,
    append_log: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """Обработчик `POST /api/v4/resume-studio/export-docx`."""
    safe_body = body if isinstance(body, dict) else {}
    resume_text = str(
        safe_body.get("resume_text")
        or safe_body.get("assembled_text")
        or safe_body.get("text")
        or ""
    ).strip()
    full_name = str(safe_body.get("full_name") or safe_body.get("name") or "").strip()
    target_role = str(safe_body.get("target_role") or safe_body.get("role") or "").strip()

    if not resume_text and base_dir is not None:
        raw_pid = str(safe_body.get("profile_id") or "").strip()
        req_pid = sanitize_profile_id(raw_pid) if raw_pid else None
        prof, _ = _resolve_profile_and_router_safe(
            base_dir=base_dir,
            req_pid=req_pid,
            resolve_profile_router_fn=resolve_profile_router_fn,
        )
        if prof is not None:
            resume_text = str(prof.bio or "").strip()
            if not target_role and prof.name:
                target_role = str(prof.name).strip()

    if not resume_text:
        return (
            {"ok": False, "error": "Текст резюме пуст - нечего выгружать в DOCX."},
            int(HTTPStatus.BAD_REQUEST),
        )

    try:
        docx_bytes = render_resume_docx_bytes(
            resume_text,
            full_name=full_name,
            target_role=target_role,
        )
        filename = f"otklik-resume-{datetime.now().strftime('%Y%m%d')}.docx"
        content_b64 = base64.b64encode(docx_bytes).decode("ascii")
        if append_log is not None:
            append_log(f"[V4.2] Сформирован файл резюме {filename} ({len(docx_bytes)} байт).")
        return (
            {
                "ok": True,
                "filename": filename,
                "content_b64": content_b64,
            },
            int(HTTPStatus.OK),
        )
    except Exception as exc:
        logger.exception("Ошибка POST /api/v4/resume-studio/export-docx")
        return ({"ok": False, "error": _clean_err(exc)}, int(HTTPStatus.BAD_REQUEST))


def handle_resume_build_from_scratch(
    body: dict[str, Any],
    *,
    base_dir: Path | None = None,
    resolve_profile_router_fn: Callable[..., tuple[ProfileConfig, LLMRouter | None, Any]] | None = None,
    append_log: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """Обработчик `POST /api/v4/resume-studio/build-from-scratch`."""
    safe_body = body if isinstance(body, dict) else {}
    target_role = str(safe_body.get("target_role") or "").strip()
    experience_notes = str(safe_body.get("experience_notes") or "").strip()
    skills_text = str(safe_body.get("skills_text") or "").strip()
    languages_text = str(safe_body.get("languages_text") or "").strip()
    education_text = str(safe_body.get("education_text") or "").strip()
    gender_mode = str(safe_body.get("gender_mode") or "auto").strip()
    target_language = str(safe_body.get("target_language") or safe_body.get("language") or "ru").strip()
    use_llm = _parse_bool(safe_body.get("use_llm"), default=True)

    if not any((target_role, experience_notes, skills_text)):
        return (
            {
                "ok": False,
                "error": "Заполните хотя бы желаемую должность, опыт или навыки, чтобы собрать резюме.",
            },
            int(HTTPStatus.BAD_REQUEST),
        )

    try:
        router_obj: Any = None
        if use_llm and base_dir is not None:
            raw_pid = str(safe_body.get("profile_id") or "").strip()
            req_pid = sanitize_profile_id(raw_pid) if raw_pid else None
            _, router_obj = _resolve_profile_and_router_safe(
                base_dir=base_dir,
                req_pid=req_pid,
                resolve_profile_router_fn=resolve_profile_router_fn,
            )
        smart_router = _pick_smart_router(router_obj, use_llm=use_llm)

        built = build_resume_from_scratch(
            target_role=target_role,
            experience_notes=experience_notes,
            skills_text=skills_text,
            languages_text=languages_text,
            education_text=education_text,
            gender_mode=gender_mode,
            target_language=target_language,
            llm_router=smart_router,
        )
        if append_log is not None:
            append_log(
                f"[V4.2] Собрано резюме с нуля ({target_language.lower()[:2]}): "
                f"«{sanitize_dashes(target_role)[:50] or 'без роли'}»."
            )
        return (built, int(HTTPStatus.OK))
    except Exception as exc:
        logger.exception("Ошибка POST /api/v4/resume-studio/build-from-scratch")
        return ({"ok": False, "error": _clean_err(exc)}, int(HTTPStatus.BAD_REQUEST))


def _sync_profiles_to_db_safe(
    base_dir: Path,
    resolve_db_fn: Callable[[Path], tuple[VacancyDB, Path]] | None,
) -> None:
    cfg_path = base_dir / "config.yaml"
    if not cfg_path.exists():
        return
    try:
        rt = load_runtime_settings(config_path=cfg_path, base_dir=base_dir)
        if resolve_db_fn is not None:
            db_inst, _ = resolve_db_fn(base_dir)
        else:
            db_inst = VacancyDB(rt.db_path, rt.config.tz_offset_hours)
        db_inst.sync_profiles(rt.config.profiles)
    except Exception as exc:
        logger.debug("Синхронизация профиля с БД пропущена: %s", exc)


def _update_profile_bio_on_disk(
    base_dir: Path,
    resume_text: str,
    *,
    requested_profile_id: str | None = None,
) -> tuple[str, Path]:
    """Точечно обновляет `bio` в YAML-профиле без потери остальных настроек профиля и config.yaml."""
    clean_bio = sanitize_dashes(resume_text).strip()
    if not clean_bio:
        raise ValueError("Текст резюме пуст - нечего сохранять в профиль.")

    req_pid = sanitize_profile_id(requested_profile_id or "") if requested_profile_id else ""
    cfg_path = base_dir / "config.yaml"

    if cfg_path.exists():
        cfg_raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        if isinstance(cfg_raw, dict):
            active_pid = sanitize_profile_id(str(cfg_raw.get("active_profile_id") or ""))
            desired_pid = req_pid or active_pid

            # 1. Ищем среди внешних profile_files (основной формат Отклик v2/v4)
            rel_files = [
                str(x).strip()
                for x in (cfg_raw.get("profile_files") or [])
                if str(x or "").strip()
            ]
            candidate_entries: list[tuple[str, Path, dict[str, Any]]] = []
            for rel in rel_files:
                p_file = Path(rel) if Path(rel).is_absolute() else (base_dir / rel)
                if not p_file.exists():
                    continue
                raw_prof = yaml.safe_load(p_file.read_text(encoding="utf-8")) or {}
                if not isinstance(raw_prof, dict):
                    continue
                pid_in_file = sanitize_profile_id(str(raw_prof.get("id") or p_file.stem.replace(".local", "")))
                candidate_entries.append((pid_in_file, p_file, raw_prof))

            chosen_file_entry: tuple[str, Path, dict[str, Any]] | None = None
            if desired_pid:
                chosen_file_entry = next((e for e in candidate_entries if e[0] == desired_pid), None)
            if chosen_file_entry is None and not req_pid and candidate_entries:
                chosen_file_entry = next(
                    (e for e in candidate_entries if bool(e[2].get("enabled", True))),
                    candidate_entries[0],
                )

            if chosen_file_entry is not None:
                pid_found, prof_path, raw_prof = chosen_file_entry
                raw_prof["bio"] = clean_bio
                ProfileConfig.model_validate(raw_prof)
                prof_path.write_text(
                    yaml.safe_dump(raw_prof, allow_unicode=True, sort_keys=False, width=110),
                    encoding="utf-8",
                )
                return pid_found, prof_path

            # 2. Ищем среди inline-профилей внутри config.yaml (`profiles: [...]`)
            inline_profiles = cfg_raw.get("profiles")
            if isinstance(inline_profiles, list) and inline_profiles:
                chosen_idx: int | None = None
                if desired_pid:
                    for idx, item in enumerate(inline_profiles):
                        if isinstance(item, dict) and sanitize_profile_id(str(item.get("id") or "")) == desired_pid:
                            chosen_idx = idx
                            break
                if chosen_idx is None and not req_pid:
                    for idx, item in enumerate(inline_profiles):
                        if isinstance(item, dict) and bool(item.get("enabled", True)):
                            chosen_idx = idx
                            break
                    if chosen_idx is None and isinstance(inline_profiles[0], dict):
                        chosen_idx = 0

                if chosen_idx is not None:
                    item_dict = inline_profiles[chosen_idx]
                    item_dict["bio"] = clean_bio
                    validated = ProfileConfig.model_validate(item_dict)
                    cfg_path.write_text(
                        yaml.safe_dump(cfg_raw, allow_unicode=True, sort_keys=False, width=110),
                        encoding="utf-8",
                    )
                    return validated.id, cfg_path

    # 3. Прямой поиск файла profiles/<pid>.local.yaml (или profiles/<pid>.yaml)
    profiles_dir = base_dir / "profiles"
    if profiles_dir.is_dir():
        target_candidates: list[Path] = []
        if req_pid:
            target_candidates.extend(
                [profiles_dir / f"{req_pid}.local.yaml", profiles_dir / f"{req_pid}.yaml"]
            )
        else:
            target_candidates.extend(sorted(profiles_dir.glob("*.local.yaml")))
            target_candidates.extend(sorted(profiles_dir.glob("*.yaml")))

        for cand in target_candidates:
            if not cand.exists():
                continue
            raw_prof = yaml.safe_load(cand.read_text(encoding="utf-8")) or {}
            if not isinstance(raw_prof, dict):
                continue
            raw_prof["bio"] = clean_bio
            validated = ProfileConfig.model_validate(raw_prof)
            cand.write_text(
                yaml.safe_dump(raw_prof, allow_unicode=True, sort_keys=False, width=110),
                encoding="utf-8",
            )
            return validated.id, cand

    if req_pid:
        raise FileNotFoundError(f"Профиль «{req_pid}» не найден.")
    raise FileNotFoundError("Активный профиль не найден - сначала сохраните профиль в настройках.")


def handle_resume_apply_profile(
    body: dict[str, Any],
    *,
    base_dir: Path,
    resolve_db_fn: Callable[[Path], tuple[VacancyDB, Path]] | None = None,
    resolve_profile_router_fn: Callable[..., tuple[ProfileConfig, LLMRouter | None, Any]] | None = None,
    append_log: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """Обработчик `POST /api/v4/resume-studio/apply-profile`.

    Точечно сохраняет `resume_text` в поле `bio` профиля пользователя через существующий
    механизм YAML-конфига/профиля без потери остальных настроек.
    """
    _ = resolve_profile_router_fn
    safe_body = body if isinstance(body, dict) else {}
    resume_text = str(
        safe_body.get("resume_text")
        or safe_body.get("assembled_text")
        or safe_body.get("bio")
        or ""
    ).strip()
    if not resume_text:
        return (
            {"ok": False, "error": "Поле resume_text обязательно и не может быть пустым."},
            int(HTTPStatus.BAD_REQUEST),
        )

    raw_pid = str(safe_body.get("profile_id") or "").strip()
    req_pid = sanitize_profile_id(raw_pid) if raw_pid else None

    try:
        saved_pid, saved_path = _update_profile_bio_on_disk(
            base_dir,
            resume_text,
            requested_profile_id=req_pid,
        )
        _sync_profiles_to_db_safe(base_dir, resolve_db_fn)
        clean_len = len(sanitize_dashes(resume_text).strip())
        if append_log is not None:
            append_log(f"[V4.2] Обновлённый текст резюме сохранён в профиль «{saved_pid}» ({clean_len} симв.).")
        return (
            {
                "ok": True,
                "profile_id": saved_pid,
                "profile_path": str(saved_path),
                "bio_length": clean_len,
            },
            int(HTTPStatus.OK),
        )
    except FileNotFoundError as exc:
        return ({"ok": False, "error": _clean_err(exc)}, int(HTTPStatus.NOT_FOUND))
    except Exception as exc:
        logger.exception("Ошибка POST /api/v4/resume-studio/apply-profile")
        return ({"ok": False, "error": _clean_err(exc)}, int(HTTPStatus.BAD_REQUEST))


def handle_v42_resume_post(
    raw_url_path: str,
    body: dict[str, Any],
    *,
    base_dir: Path,
    resolve_db_fn: Callable[[Path], tuple[VacancyDB, Path]] | None = None,
    resolve_profile_router_fn: Callable[..., tuple[ProfileConfig, LLMRouter | None, Any]] | None = None,
    append_log: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], int] | None:
    """Единый маршрутизатор POST-запросов `/api/v4/resume-studio/*` для подключения в `v4_api.py` / `gui_setup.py`."""
    path = raw_url_path.split("?", 1)[0]
    if path == "/api/v4/resume-studio/audit":
        return handle_resume_audit(
            body,
            base_dir=base_dir,
            resolve_db_fn=resolve_db_fn,
            resolve_profile_router_fn=resolve_profile_router_fn,
            append_log=append_log,
        )
    if path == "/api/v4/resume-studio/assemble":
        return handle_resume_assemble(body, append_log=append_log)
    if path == "/api/v4/resume-studio/export-docx":
        return handle_resume_export_docx(
            body,
            base_dir=base_dir,
            resolve_profile_router_fn=resolve_profile_router_fn,
            append_log=append_log,
        )
    if path == "/api/v4/resume-studio/build-from-scratch":
        return handle_resume_build_from_scratch(
            body,
            base_dir=base_dir,
            resolve_profile_router_fn=resolve_profile_router_fn,
            append_log=append_log,
        )
    if path == "/api/v4/resume-studio/apply-profile":
        return handle_resume_apply_profile(
            body,
            base_dir=base_dir,
            resolve_db_fn=resolve_db_fn,
            resolve_profile_router_fn=resolve_profile_router_fn,
            append_log=append_log,
        )
    return None


__all__ = [
    "RESUME_STUDIO_ROUTES",
    "handle_resume_apply_profile",
    "handle_resume_assemble",
    "handle_resume_audit",
    "handle_resume_build_from_scratch",
    "handle_resume_export_docx",
    "handle_v42_resume_post",
]
