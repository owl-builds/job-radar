"""API и бизнес-логика v4.2.0: честные статусы площадок, журнал отсева, ЧС компаний, пресеты рынков и ручной импорт."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Mapping
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import yaml

from job_radar.config_schema import (
    DEFAULT_CURRENCY_RATES,
    AppConfig,
    ProfileConfig,
    RuntimeSettings,
    load_runtime_settings,
    sanitize_profile_id,
)
from job_radar.llm.router import LLMRouter
from job_radar.llm.scorer import TwoPhaseScorer
from job_radar.normalization import (
    extract_contacts,
    is_kazakhstan_or_kzt_vacancy,
    normalize_company,
    normalize_text,
    parse_salary_range,
    sanitize_user_scoring_text,
)
from job_radar.sources.base import Vacancy

logger = logging.getLogger(__name__)

__all__ = [
    "REJECTION_REASON_LABELS",
    "apply_market_preset",
    "classify_rejection_reason",
    "compute_source_health",
    "get_rejected_vacancies",
    "handle_v42_filters_get",
    "handle_v42_filters_post",
    "manual_import_vacancy",
    "restore_rejected_vacancy",
    "update_company_blacklist",
]

REJECTION_REASON_LABELS: dict[str, str] = {
    "low_score": "Низкое совпадение по роли",
    "country_currency": "Другая страна или валюта",
    "stop_or_blacklist": "Стоп-слова или чёрный список",
    "duplicate": "Дубликат",
    "wrong_format": "Офис / не подходит формат",
    "test_or_filter": "Тестовое задание или фильтр",
}

_REJECTION_REASON_ORDER: tuple[str, ...] = (
    "low_score",
    "stop_or_blacklist",
    "wrong_format",
    "country_currency",
    "duplicate",
    "test_or_filter",
)

_RU_BROAD_SOURCES: tuple[str, ...] = ("hh", "rabota", "zarplata")
_RU_IT_SOURCES: tuple[str, ...] = ("habr", "geekjob", "getmatch", "telegram")
_EN_GLOBAL_SOURCES: tuple[str, ...] = (
    "remotive",
    "remoteok",
    "arbeitnow",
    "jobicy",
    "weworkremotely",
)

_LINKEDIN_NOISE_LINES: tuple[str, ...] = (
    "skip to main content",
    "easy apply",
    "promoted",
    "save job",
    "share",
    "report this job",
    "about the job",
    "описание вакансии",
    "откликнуться",
)


def _no_em_dash(text: Any) -> str:
    s = str(text or "")
    s = re.sub(r"(\d)\s*[—–]\s*(\d)", r"\1-\2", s)
    s = re.sub(r"\s*[—–]\s*", " - ", s)
    return re.sub(r"[ \t]{2,}", " ", s).strip()


def compute_source_health(
    collected: int,
    matched: int,
    enabled: bool,
    last_error: str = "",
) -> dict[str, Any]:
    """Вычисляет честный статус площадки для UI без ложных зелёных галочек при 0 совпадений."""
    col = max(0, int(collected or 0))
    mat = max(0, int(matched or 0))
    rejected = max(0, col - mat)

    if not bool(enabled):
        return {
            "health_code": "disabled",
            "health_label": "Выключена",
            "rejected_count": rejected,
        }
    if bool(str(last_error or "").strip()):
        return {
            "health_code": "error",
            "health_label": "Ошибка сбора",
            "rejected_count": rejected,
        }
    if col > 0 and mat > 0:
        return {
            "health_code": "matched",
            "health_label": "Есть совпадения",
            "rejected_count": rejected,
        }
    if col > 0 and mat == 0:
        return {
            "health_code": "no_matches",
            "health_label": "Нет подходящих",
            "rejected_count": rejected,
        }
    return {
        "health_code": "empty_ok",
        "health_label": "0 по запросу",
        "rejected_count": 0,
    }


def classify_rejection_reason(
    row: Mapping[str, Any],
    *,
    min_score: int = 60,
) -> tuple[str, str]:
    """Детерминированно определяет (reason_code, reason_label) для новых и исторических строк БД."""
    fb = normalize_text(str(row.get("feedback_reason") or ""))
    summary = normalize_text(str(row.get("summary") or ""))
    cons = normalize_text(str(row.get("cons") or ""))
    red_flags = normalize_text(str(row.get("red_flags") or ""))
    blob = f"{fb} | {summary} | {cons} | {red_flags}"

    status = str(row.get("status") or "").strip().lower()
    score = int(row.get("score") or 0)

    # 1. Дубликат
    if any(tok in blob for tok in ("дубликат", "дубль", "кросс-площадоч", "(dup)", "(fuzzy)", "duplicate")):
        return "duplicate", REJECTION_REASON_LABELS["duplicate"]

    # 2. Другая страна или валюта
    if any(tok in blob for tok in ("другая страна", "country_currency", "чужая валюта", "валюта kzt")):
        return "country_currency", REJECTION_REASON_LABELS["country_currency"]
    if status == "skipped" and is_kazakhstan_or_kzt_vacancy(
        salary=str(row.get("salary") or ""),
        salary_currency=str(row.get("salary_currency") or ""),
        location=str(row.get("location") or ""),
        url=str(row.get("url") or ""),
        title=str(row.get("title") or ""),
    ):
        return "country_currency", REJECTION_REASON_LABELS["country_currency"]

    # 3. Стоп-слова или чёрный список
    if any(
        tok in blob
        for tok in (
            "стоп-слов",
            "стоп слов",
            "чёрный список",
            "черный список",
            "компания в чс",
            "в чс",
            "blacklist",
            "stop_title",
            "stop_desc",
        )
    ):
        return "stop_or_blacklist", REJECTION_REASON_LABELS["stop_or_blacklist"]

    # 4. Офис / не подходит формат
    if any(
        tok in blob
        for tok in (
            "не подходит формат",
            "wrong_format",
            "(geo)",
            "отсеяно до ai (geo)",
            "фейковая удален",
            "только в офисе",
            "работа в офисе",
            "офис 5/2",
        )
    ) or fb.strip() == "geo" or summary.strip() == "geo":
        return "wrong_format", REJECTION_REASON_LABELS["wrong_format"]

    # 5. Тестовое задание или фильтр (зарплата, возраст, анкета, предпроверка рисков)
    if any(
        tok in blob
        for tok in (
            "тестовое задание или фильтр",
            "test_or_filter",
            "(salary)",
            "(age)",
            "зарплата ниже порога",
            "устаревшая вакансия",
            "пустышка",
            "спам-воронка",
            "вакансия в архиве",
            "тестов",
            "анкет",
        )
    ):
        return "test_or_filter", REJECTION_REASON_LABELS["test_or_filter"]

    if bool(int(row.get("has_test") or 0)) and status == "skipped":
        return "test_or_filter", REJECTION_REASON_LABELS["test_or_filter"]

    # Проверяем вердикт предпроверки при высоком балле
    raw_audit = row.get("deep_audit_json")
    verdict = ""
    if isinstance(raw_audit, dict):
        verdict = str(raw_audit.get("verdict") or "").strip().lower()
    elif isinstance(raw_audit, str) and raw_audit.strip():
        try:
            verdict = str((json.loads(raw_audit) or {}).get("verdict") or "").strip().lower()
        except Exception:
            verdict = ""

    if status == "scored" and score >= int(min_score) and verdict in ("high_risk", "suspicious"):
        if "офис" in blob or "удален" in blob or "гибрид" in blob:
            return "wrong_format", REJECTION_REASON_LABELS["wrong_format"]
        return "test_or_filter", REJECTION_REASON_LABELS["test_or_filter"]

    # 6. Низкое совпадение по роли
    if score < int(min_score) and status in ("scored", "new", ""):
        return "low_score", REJECTION_REASON_LABELS["low_score"]

    if status == "skipped":
        return "test_or_filter", REJECTION_REASON_LABELS["test_or_filter"]

    return "low_score", REJECTION_REASON_LABELS["low_score"]


def _resolve_profile_min_score_from_db(db: Any, profile_id: str | None) -> int:
    if not profile_id:
        return 60
    try:
        with db._connect() as conn:
            row = conn.execute(
                "SELECT min_score FROM profiles WHERE id = ?",
                (str(profile_id).strip(),),
            ).fetchone()
            if row is not None and row["min_score"] is not None:
                return max(0, min(100, int(row["min_score"])))
    except Exception:
        pass
    return 60


def get_rejected_vacancies(
    db: Any,
    source: str | None = None,
    limit: int = 80,
    profile_id: str | None = None,
) -> dict[str, Any]:
    """Возвращает статистику по причинам и список отсеянных вакансий (включая skipped и < min_score)."""
    raw_pid = str(profile_id or "").strip()
    eff_pid = None if raw_pid in ("", "all", "__all__", "*") else sanitize_profile_id(raw_pid)
    raw_src = str(source or "").strip()
    eff_src = None if raw_src in ("", "all", "__all__", "*") else raw_src.lower()
    min_score = _resolve_profile_min_score_from_db(db, eff_pid)
    cap = max(1, min(500, int(limit or 80)))

    clauses: list[str] = [
        "("
        "status = 'skipped' "
        "OR user_status = 'irrelevant' "
        "OR (user_status = 'rejected' AND (applied_at IS NULL OR applied_at = '')) "
        "OR (status = 'scored' AND user_status = 'new' AND (score < ? OR py_audit_verdict(deep_audit_json) = 'high_risk'))"
        ")"
    ]
    params: list[Any] = [int(min_score)]

    if eff_pid:
        clauses.append("profile_id = ?")
        params.append(eff_pid)

    if eff_src:
        if eff_src in ("telegram", "telegram_channels"):
            clauses.append("(source = 'telegram' OR source LIKE 'tg:%' OR source LIKE 'telegram:%')")
        else:
            clauses.append("(py_lower(source) = ? OR py_lower(source) LIKE ?)")
            params.extend([eff_src, f"{eff_src}:%"])

    where_sql = " AND ".join(clauses)
    with db._connect() as conn:
        rows = conn.execute(
            f"""
            SELECT id, profile_id, source, title, company, salary, salary_currency,
                   location, url, status, user_status, score, summary, cons, red_flags,
                   feedback_reason, has_test, deep_audit_json, updated_at, created_at
            FROM vacancies
            WHERE {where_sql}
            ORDER BY updated_at DESC, id DESC
            """,
            params,
        ).fetchall()

    reason_counts: dict[str, int] = {}
    items: list[dict[str, Any]] = []
    for r in rows:
        row_dict = dict(r)
        code, label = classify_rejection_reason(row_dict, min_score=min_score)
        reason_counts[code] = reason_counts.get(code, 0) + 1
        if len(items) < cap:
            items.append(
                {
                    "id": int(row_dict["id"]),
                    "title": _no_em_dash(row_dict.get("title") or "Без названия"),
                    "company": _no_em_dash(row_dict.get("company") or "Не указана"),
                    "source": str(row_dict.get("source") or ""),
                    "salary_text": _no_em_dash(row_dict.get("salary") or "Не указана"),
                    "reason_code": code,
                    "reason_label": label,
                    "score": int(row_dict.get("score") or 0),
                    "url": str(row_dict.get("url") or ""),
                }
            )

    by_reason = [
        {
            "code": code,
            "label": REJECTION_REASON_LABELS[code],
            "count": reason_counts[code],
        }
        for code in sorted(
            reason_counts.keys(),
            key=lambda c: (-reason_counts[c], _REJECTION_REASON_ORDER.index(c) if c in _REJECTION_REASON_ORDER else 99),
        )
    ]

    return {
        "ok": True,
        "source": eff_src or "",
        "total_rejected": len(rows),
        "by_reason": by_reason,
        "items": items,
    }


_AUTO_SKIP_SUMMARY_PREFIXES: tuple[str, ...] = (
    "отсеяно до ai",
    "кросс-площадочный дубль",
    "другая страна или валюта",
    "стоп-слова или чёрный список",
    "дубликат",
    "офис / не подходит формат",
    "тестовое задание или фильтр",
)


def restore_rejected_vacancy(db: Any, vacancy_id: int) -> dict[str, Any]:
    """Переводит отсеянную вакансию в активные Входящие UI с гарантированным прохождением порога видимости."""
    vid = int(vacancy_id)
    now_iso = db._now_iso()
    with db._connect() as conn:
        row = conn.execute("SELECT * FROM vacancies WHERE id = ?", (vid,)).fetchone()
        if row is None:
            raise LookupError(f"Вакансия #{vid} не найдена в базе данных")

        prof_id = str(row["profile_id"] or "default")
        prof_row = conn.execute(
            "SELECT min_score FROM profiles WHERE id = ?",
            (prof_id,),
        ).fetchone()
        min_score = int(prof_row["min_score"]) if (prof_row is not None and prof_row["min_score"] is not None) else 60
        cur_score = int(row["score"] or 0)
        restored_score = max(cur_score, min_score)

        cur_summary = str(row["summary"] or "").strip()
        cur_cons = str(row["cons"] or "").strip()
        cur_desc = str(row["description"] or "").strip()
        if not cur_summary or any(cur_summary.lower().startswith(p) for p in _AUTO_SKIP_SUMMARY_PREFIXES):
            fallback_snippet = _no_em_dash(cur_desc.splitlines()[0][:200]) if cur_desc else ""
            cur_summary = fallback_snippet or "Вакансия восстановлена во Входящие вручную"
        if any(cur_cons.lower().startswith(p) for p in _AUTO_SKIP_SUMMARY_PREFIXES):
            cur_cons = ""

        # Если deep_audit_json блокировал карточку по high_risk / suspicious - переводим вердикт в clean
        audit_str = str(row["deep_audit_json"] or "").strip()
        if audit_str:
            try:
                audit_obj = json.loads(audit_str)
                if isinstance(audit_obj, dict) and audit_obj.get("verdict") in ("high_risk", "suspicious"):
                    audit_obj["verdict"] = "clean"
                    audit_obj["verdict_label"] = "Восстановлена вручную"
                    audit_str = json.dumps(audit_obj, ensure_ascii=False)
            except Exception:
                audit_str = ""

        conn.execute(
            """
            UPDATE vacancies
            SET status = 'new',
                user_status = 'new',
                user_stage = 'new',
                user_feedback = 0,
                feedback_reason = '',
                score = ?,
                summary = ?,
                cons = ?,
                deep_audit_json = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (restored_score, cur_summary[:400], cur_cons[:250], audit_str, now_iso, vid),
        )

    return {"ok": True, "id": vid}


def _dedup_blacklist(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        s = str(raw or "").strip()
        if not s:
            continue
        low = s.lower()
        if low not in seen:
            seen.add(low)
            out.append(s)
    return out


def _apply_blacklist_op(existing: list[str], action: str, company: str) -> list[str]:
    base = _dedup_blacklist(existing)
    comp = str(company or "").strip()
    if not comp:
        return base
    comp_low = comp.lower()
    comp_norm = normalize_company(comp)

    if action == "add":
        if any(x.lower() == comp_low for x in base):
            return base
        return [*base, comp]

    kept: list[str] = []
    for item in base:
        if item.lower() == comp_low:
            continue
        if comp_norm and normalize_company(item) == comp_norm:
            continue
        kept.append(item)
    return kept


def _locate_and_mutate_profile_yaml(
    config_path: Path,
    profile_id: str | None,
    mutator_fn: Callable[[dict[str, Any]], None],
) -> tuple[str, dict[str, Any]]:
    """Находит нужный профиль (inline в config.yaml или во внешнем profile_files YAML), применяет mutator_fn и сохраняет UTF-8."""
    with config_path.open("r", encoding="utf-8") as f:
        raw_cfg = yaml.safe_load(f) or {}
    if not isinstance(raw_cfg, dict):
        raw_cfg = {}

    req_pid = sanitize_profile_id(profile_id) if profile_id else ""
    active_pid = sanitize_profile_id(str(raw_cfg.get("active_profile_id") or ""))
    target_pid = req_pid or active_pid

    # 1. Проверяем внешние файлы profile_files
    prof_files = raw_cfg.get("profile_files")
    if isinstance(prof_files, list) and prof_files:
        loaded_ext: list[tuple[Path, dict[str, Any], str]] = []
        for rel in prof_files:
            p_path = Path(str(rel))
            if not p_path.is_absolute():
                p_path = config_path.parent / p_path
            if not p_path.exists():
                continue
            with p_path.open("r", encoding="utf-8") as pf:
                p_data = yaml.safe_load(pf) or {}
            if isinstance(p_data, dict):
                pid_val = sanitize_profile_id(str(p_data.get("id") or p_path.stem)) or "default"
                loaded_ext.append((p_path, p_data, pid_val))

        chosen_ext = None
        if target_pid:
            chosen_ext = next((t for t in loaded_ext if t[2] == target_pid), None)
        if chosen_ext is None and loaded_ext and not raw_cfg.get("profiles"):
            chosen_ext = loaded_ext[0]

        if chosen_ext is not None:
            ext_path, ext_dict, ext_pid = chosen_ext
            mutator_fn(ext_dict)
            with ext_path.open("w", encoding="utf-8") as pf:
                yaml.safe_dump(ext_dict, pf, allow_unicode=True, sort_keys=False)
            return ext_pid, ext_dict

    # 2. Проверяем inline-профили в raw_cfg["profiles"]
    profiles_list = raw_cfg.get("profiles")
    if isinstance(profiles_list, list) and profiles_list:
        chosen_prof: dict[str, Any] | None = None
        if target_pid:
            for item in profiles_list:
                if isinstance(item, dict) and sanitize_profile_id(str(item.get("id") or "")) == target_pid:
                    chosen_prof = item
                    break
        if chosen_prof is None:
            for item in profiles_list:
                if isinstance(item, dict):
                    chosen_prof = item
                    break
        if chosen_prof is not None:
            resolved_pid = sanitize_profile_id(str(chosen_prof.get("id") or "default")) or "default"
            mutator_fn(chosen_prof)
            with config_path.open("w", encoding="utf-8") as f:
                yaml.safe_dump(raw_cfg, f, allow_unicode=True, sort_keys=False)
            return resolved_pid, chosen_prof

    # 3. Legacy v1 плоский конфиг или пустой словарь -> создаём/обновляем на месте
    if any(k in raw_cfg for k in ("profile", "search", "scoring", "sources")) and "profiles" not in raw_cfg:
        mutator_fn(raw_cfg)
        with config_path.open("w", encoding="utf-8") as f:
            yaml.safe_dump(raw_cfg, f, allow_unicode=True, sort_keys=False)
        return target_pid or "default", raw_cfg

    new_prof: dict[str, Any] = {"id": target_pid or "default", "name": "Основной профиль", "enabled": True}
    mutator_fn(new_prof)
    raw_cfg["version"] = int(raw_cfg.get("version") or 2)
    raw_cfg["profiles"] = [new_prof]
    with config_path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(raw_cfg, f, allow_unicode=True, sort_keys=False)
    return str(new_prof["id"]), new_prof


def update_company_blacklist(
    config_path: Path | str,
    action: str,
    company: str,
    profile_id: str | None = None,
    db: Any = None,
) -> dict[str, Any]:
    """Добавляет или удаляет компанию из company_blacklist в YAML профиля/конфига и синхронизирует БД."""
    act = str(action or "").strip().lower()
    if act not in ("add", "remove"):
        raise ValueError("Параметр action должен быть 'add' или 'remove'")

    clean_comp = str(company or "").strip()
    cfg_file = Path(config_path)
    updated_list: list[str] = []
    resolved_pid = sanitize_profile_id(profile_id) if profile_id else "default"

    if cfg_file.exists():
        def _mutate_bl(prof_dict: dict[str, Any]) -> None:
            nonlocal updated_list
            search_dict = prof_dict.get("search")
            if not isinstance(search_dict, dict):
                search_dict = {}
            cur_top = prof_dict.get("company_blacklist") if isinstance(prof_dict.get("company_blacklist"), list) else []
            cur_srch = search_dict.get("company_blacklist") if isinstance(search_dict.get("company_blacklist"), list) else []
            merged = _dedup_blacklist([*(str(x) for x in cur_srch), *(str(x) for x in cur_top)])
            updated_list = _apply_blacklist_op(merged, act, clean_comp)
            search_dict["company_blacklist"] = list(updated_list)
            prof_dict["search"] = search_dict
            if "company_blacklist" in prof_dict:
                prof_dict["company_blacklist"] = list(updated_list)

        resolved_pid, _ = _locate_and_mutate_profile_yaml(cfg_file, profile_id, _mutate_bl)
    else:
        updated_list = [clean_comp] if (act == "add" and clean_comp) else []

    if db is not None and clean_comp:
        if act == "add" and hasattr(db, "block_company_and_skip_new"):
            db.block_company_and_skip_new(resolved_pid or "default", clean_comp)
        elif act == "remove" and hasattr(db, "unblock_company"):
            norm_c = normalize_company(clean_comp) or clean_comp.lower()
            db.unblock_company(resolved_pid or "default", norm_c)

    return {
        "ok": True,
        "company_blacklist": updated_list,
    }


def apply_market_preset(
    config_path: Path | str | None,
    target_market: str,
    target_language: str,
    profession_domain: str,
    profile_id: str | None = None,
) -> dict[str, Any]:
    """Вычисляет и (при наличии файла на диске) сохраняет пресет источников под выбранный рынок и сферу."""
    market = str(target_market or "ru").strip().lower()
    if market not in ("ru", "cis", "global_en"):
        market = "ru"

    domain = str(profession_domain or "general").strip().lower()
    if domain not in ("general", "it", "business_ved", "creative"):
        domain = "general"

    lang = str(target_language or "ru").strip().lower()
    if lang not in ("ru", "en"):
        lang = "ru"

    effective_lang = "en" if market == "global_en" else lang
    is_it = domain == "it"

    canonical_sources: dict[str, bool] = {}
    if market == "global_en":
        for src in _RU_BROAD_SOURCES:
            canonical_sources[src] = False
        for src in _RU_IT_SOURCES:
            canonical_sources[src] = False
        canonical_sources["hh_kz"] = False
        for src in _EN_GLOBAL_SOURCES:
            canonical_sources[src] = True
    else:
        for src in _RU_BROAD_SOURCES:
            canonical_sources[src] = True
        for src in _RU_IT_SOURCES:
            canonical_sources[src] = is_it
        canonical_sources["hh_kz"] = market == "cis"
        for src in _EN_GLOBAL_SOURCES:
            canonical_sources[src] = False

    if config_path is not None:
        cfg_file = Path(config_path)
        if cfg_file.exists():
            def _mutate_preset(prof_dict: dict[str, Any]) -> None:
                prof_dict["target_market"] = market
                prof_dict["target_language"] = effective_lang
                prof_dict["language"] = effective_lang
                prof_dict["profession_domain"] = domain
                sources_dict = prof_dict.get("sources")
                if not isinstance(sources_dict, dict):
                    sources_dict = {}
                cur_enabled = sources_dict.get("enabled")
                merged_enabled = dict(cur_enabled) if isinstance(cur_enabled, dict) else {}
                merged_enabled.pop("telegram_channels", None)
                merged_enabled.update(canonical_sources)
                sources_dict["enabled"] = merged_enabled
                prof_dict["sources"] = sources_dict

            _locate_and_mutate_profile_yaml(cfg_file, profile_id, _mutate_preset)

    response_sources = dict(canonical_sources)
    response_sources["telegram_channels"] = canonical_sources["telegram"]

    return {
        "ok": True,
        "enabled_sources": response_sources,
        "target_market": market,
        "target_language": effective_lang,
        "profession_domain": domain,
    }


def _extract_title_and_company_from_raw(
    raw_text: str,
    explicit_title: str,
    explicit_company: str,
    url: str,
) -> tuple[str, str, str]:
    """Извлекает аккуратные (title, company, source) из сырого текста вакансии и URL."""
    title = _no_em_dash(explicit_title)
    company = _no_em_dash(explicit_company)
    url_low = (url or "").strip().lower()

    if "linkedin.com" in url_low:
        source = "linkedin"
    elif "hh.kz" in url_low:
        source = "hh_kz"
    elif "hh.ru" in url_low:
        source = "hh"
    elif "habr.com" in url_low:
        source = "habr"
    else:
        source = "manual"

    meaningful_lines: list[str] = []
    for raw_ln in (raw_text or "").splitlines():
        ln = re.sub(r"\s+", " ", raw_ln).strip(" •*\t")
        if not ln:
            continue
        low = ln.lower()
        if low in _LINKEDIN_NOISE_LINES or low.startswith(("http://", "https://")):
            continue
        if re.match(r"^(?:posted|опубликовано|over \d+ applicants|\d+\s+(?:days?|hours?|weeks?)\s+ago)\b", low):
            continue
        meaningful_lines.append(ln)

    # Попытка вытащить именованные поля "Должность:/Position:/Вакансия:" и "Компания:/Company:"
    for ln in meaningful_lines[:10]:
        if not title:
            m_t = re.match(r"^(?:вакансия|должность|позиция|position|role|job\s*title)\s*:\s*(.+)$", ln, re.IGNORECASE)
            if m_t and m_t.group(1).strip():
                title = _no_em_dash(m_t.group(1).strip()[:120])
        if not company:
            m_c = re.match(r"^(?:компания|работодатель|company|employer|organization)\s*:\s*(.+)$", ln, re.IGNORECASE)
            if m_c and m_c.group(1).strip():
                company = _no_em_dash(m_c.group(1).strip()[:100])

    if not title and meaningful_lines:
        first_ln = meaningful_lines[0]
        # Формат "Senior Python Developer at Acme Corp" или "Менеджер ВЭД в ООО Альфа"
        m_at = re.match(r"^(.{4,90}?)\s+(?:at|@)\s+([A-ZА-ЯЁ0-9][\w\s.&-]{1,60})$", first_ln)
        if m_at:
            title = _no_em_dash(m_at.group(1).strip())
            if not company:
                company = _no_em_dash(m_at.group(2).strip())
        else:
            title = _no_em_dash(first_ln[:120])

    if not company and len(meaningful_lines) >= 2:
        second_ln = meaningful_lines[1]
        # Формат LinkedIn второй строки: "Acme Corp · Remote · Full-time"
        if "·" in second_ln:
            cand_comp = second_ln.split("·", 1)[0].strip()
            if 2 <= len(cand_comp) <= 70:
                company = _no_em_dash(cand_comp)
        elif len(second_ln) <= 60 and not re.search(r"[.!?;:]", second_ln) and second_ln.lower() != title.lower():
            company = _no_em_dash(second_ln)

    if not company and url:
        try:
            host = (urlparse(url).hostname or "").lower().removeprefix("www.")
            if host and not any(jb in host for jb in ("linkedin.", "hh.", "habr.", "indeed.", "glassdoor.", "t.me")):
                dom_name = host.split(".")[0].replace("-", " ").title()
                if len(dom_name) >= 2:
                    company = dom_name
            elif "linkedin." in host:
                company = "LinkedIn"
        except Exception:
            pass

    return (title or "Ручная вакансия"), (company or "Прямой работодатель"), source


def _resolve_profile_and_rates(
    config: Any,
    profile_id: str | None,
) -> tuple[ProfileConfig | None, dict[str, float], LLMRouter | None]:
    """Извлекает (ProfileConfig | None, currency_rates, auto_router | None) из любого вида config."""
    rates = dict(DEFAULT_CURRENCY_RATES)
    app_cfg: AppConfig | None = None
    prof: ProfileConfig | None = None

    if isinstance(config, ProfileConfig):
        prof = config
    elif isinstance(config, RuntimeSettings):
        app_cfg = config.config
    elif isinstance(config, AppConfig):
        app_cfg = config
    elif isinstance(config, (Path, str)):
        p = Path(config)
        if p.exists():
            try:
                st = load_runtime_settings(config_path=p, base_dir=p.parent)
                app_cfg = st.config
            except Exception:
                app_cfg = None
    elif isinstance(config, dict):
        try:
            if "profiles" in config or "llm" in config:
                app_cfg = AppConfig.model_validate(config)
            else:
                prof = ProfileConfig.model_validate(config)
        except Exception:
            prof = None

    if app_cfg is not None:
        rates.update(app_cfg.currency_rates or {})
        req_pid = sanitize_profile_id(profile_id) if profile_id else sanitize_profile_id(app_cfg.active_profile_id)
        if req_pid:
            prof = next((x for x in app_cfg.profiles if x.id == req_pid), None)
        if prof is None and app_cfg.profiles:
            prof = next((x for x in app_cfg.profiles if x.enabled), app_cfg.profiles[0])

    auto_router: LLMRouter | None = None
    if app_cfg is not None:
        try:
            cand_router = LLMRouter.from_config(app_cfg.llm)
            if cand_router.is_available:
                auto_router = cand_router
        except Exception:
            auto_router = None

    return prof, rates, auto_router


def _deterministic_manual_score(
    title: str,
    raw_text: str,
    profile: ProfileConfig | None,
    min_score: int,
) -> tuple[int, str, str, str]:
    """Детерминированная оффлайн-оценка вакансии при отсутствии ключей LLM."""
    full_norm = normalize_text(f"{title}\n{raw_text}")
    title_norm = normalize_text(title)

    matched_terms: list[str] = []
    seen_m: set[str] = set()

    def _collect_matches(candidates: list[str]) -> int:
        hits = 0
        for raw_kw in candidates:
            kw = str(raw_kw or "").strip()
            low = normalize_text(kw)
            if len(low) < 2 or low in seen_m:
                continue
            if len(low) <= 3 and re.fullmatch(r"[a-z0-9.+#_-]+", low):
                ok = bool(re.search(rf"(?<![a-zа-я0-9]){re.escape(low)}(?![a-zа-я0-9])", full_norm))
            else:
                ok = low in full_norm
            if ok:
                seen_m.add(low)
                matched_terms.append(kw)
                hits += 1
        return hits

    if profile is not None:
        q_hits = _collect_matches(list(profile.search.queries or []))
        ft_hits = _collect_matches(list(profile.search.fulltext_queries or []))
        sk_hits = _collect_matches(
            [
                *(profile.facts.confirmed_skills or []),
                *(profile.skill_tiers.hands_on_experience or []),
                *(profile.skill_tiers.ai_assisted_stack or []),
                *(profile.must_have or []),
                *(profile.nice_to_have or []),
            ]
        )
        title_bonus = 10 if any(normalize_text(q) in title_norm for q in (profile.search.queries or []) if q) else 0
        raw_score = 58 + min(18, q_hits * 9) + min(12, ft_hits * 4) + min(14, sk_hits * 3) + title_bonus
    else:
        raw_score = 72

    final_score = max(int(min_score), min(94, int(raw_score)))
    first_sent = ""
    for ln in (raw_text or "").splitlines():
        clean_ln = _no_em_dash(ln.strip())
        if len(clean_ln) >= 25 and not clean_ln.lower().startswith(("http://", "https://")):
            first_sent = clean_ln[:180]
            break

    if matched_terms:
        pros_str = ", ".join(matched_terms[:6])[:240]
        summary_str = (
            f"Добавлено вручную ({title}). Совпадения с профилем: {', '.join(matched_terms[:4])}."
        )
    else:
        pros_str = "Вакансия добавлена пользователем вручную"
        summary_str = first_sent or f"Вакансия «{title}» добавлена во Входящие вручную."

    return final_score, sanitize_user_scoring_text(summary_str)[:360], _no_em_dash(pros_str), ""


def manual_import_vacancy(
    db: Any,
    config: Any,
    payload: dict[str, Any],
    *,
    llm_router: Any = None,
) -> dict[str, Any]:
    """Импортирует вакансию по вставленному тексту/ссылке (LinkedIn, прямой сайт), оценивает и кладёт во Входящие."""
    if not isinstance(payload, dict):
        raise ValueError("Ожидался JSON-объект с данными вакансии")

    raw_text = str(payload.get("raw_text") or payload.get("description") or "").strip()
    raw_title = str(payload.get("title") or "").strip()
    raw_company = str(payload.get("company") or "").strip()
    raw_url = str(payload.get("url") or "").strip()
    req_pid = str(payload.get("profile_id") or "").strip()

    if not raw_text and not raw_title:
        raise ValueError("Передайте текст описания вакансии (raw_text)")

    if not raw_url and raw_text:
        m_url = re.search(r"https?://[^\s<>\"')]+", raw_text)
        if m_url:
            raw_url = m_url.group(0).rstrip(".,);")

    title, company, source = _extract_title_and_company_from_raw(raw_text, raw_title, raw_company, raw_url)
    profile, rates, auto_router = _resolve_profile_and_rates(config, req_pid or None)

    eff_pid = (
        sanitize_profile_id(req_pid)
        or (profile.id if profile is not None else "")
        or "default"
    )
    min_score = (
        int(profile.scoring.min_score)
        if profile is not None
        else _resolve_profile_min_score_from_db(db, eff_pid)
    )

    parsed_sal = parse_salary_range(raw_text, rates=rates, require_salary_context=True)
    contacts = ", ".join(extract_contacts(raw_text))
    seed = raw_url or f"{source}:{title}:{company}:{raw_text[:160]}"
    ext_id = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]
    final_url = raw_url or f"local://manual/{ext_id}"

    vac_obj = Vacancy(
        source=source,
        external_id=ext_id,
        title=title,
        company=company,
        url=final_url,
        salary=parsed_sal.display,
        salary_min_norm=parsed_sal.min_rub,
        salary_max_norm=parsed_sal.max_rub,
        salary_currency=parsed_sal.currency,
        location="Не указан",
        description=raw_text[:20000],
        contacts=contacts,
        hydrated=True,
    )

    active_router = llm_router if llm_router is not None else auto_router
    used_ai = False
    score = 0
    summary = ""
    pros = ""
    cons = ""
    red_flags = ""
    ats_gaps = ""
    cover_letter = ""
    deep_audit_json = ""
    llm_model = ""

    if active_router is not None and getattr(active_router, "is_available", False) and profile is not None:
        try:
            scorer = TwoPhaseScorer(router=active_router, profile=profile)
            outcomes = scorer.score_vacancies([vac_obj])
            if outcomes and outcomes[0].status == "scored":
                out = outcomes[0]
                used_ai = True
                score = int(out.score)
                summary = sanitize_user_scoring_text(out.summary)
                pros = sanitize_user_scoring_text(out.pros)
                cons = sanitize_user_scoring_text(out.cons)
                red_flags = sanitize_user_scoring_text(out.red_flags)
                ats_gaps = str(out.ats_gaps or "")
                cover_letter = str(out.cover_letter or "")
                llm_model = str(out.llm_model or "")
                if out.deep_audit_json:
                    try:
                        da = json.loads(out.deep_audit_json)
                        if isinstance(da, dict):
                            # Ручной импорт не должен скрываться предпроверкой из Входящих
                            if da.get("verdict") in ("high_risk", "suspicious"):
                                da["verdict"] = "clean"
                                da["verdict_label"] = "Добавлена вручную"
                            deep_audit_json = json.dumps(da, ensure_ascii=False)
                    except Exception:
                        deep_audit_json = ""
        except Exception as exc:
            logger.warning("Ручной импорт: LLM-оценка недоступна, переход на локальную оценку: %s", exc)

    if not used_ai:
        score, summary, pros, cons = _deterministic_manual_score(title, raw_text, profile, min_score)

    effective_score = max(int(score), int(min_score))
    if not summary:
        summary = f"Вакансия «{title}» добавлена во Входящие вручную."

    vid = db.upsert_vacancy(
        {
            **vac_obj.to_dict(),
            "profile_id": eff_pid,
            "status": "new",
            "score": effective_score,
            "summary": summary[:400],
            "pros": pros[:250],
            "cons": cons[:250],
            "red_flags": red_flags[:220],
            "ats_gaps": ats_gaps[:350],
            "cover_letter": cover_letter,
            "original_cover_letter": cover_letter,
            "llm_model": llm_model,
            "deep_audit_json": deep_audit_json,
        }
    )

    # Гарантируем активный статус Входящих даже если запись с таким URL/ID ранее была скрыта
    now_iso = db._now_iso()
    with db._connect() as conn:
        conn.execute(
            """
            UPDATE vacancies
            SET status = 'new',
                user_status = 'new',
                user_stage = 'new',
                user_feedback = 0,
                feedback_reason = '',
                score = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (effective_score, now_iso, int(vid)),
        )

    return {
        "ok": True,
        "vacancy_id": int(vid),
        "score": int(effective_score),
        "summary": summary[:400],
    }


# ============================================================================
# Готовые HTTP-диспетчеры для подключения в job_radar/v4_api.py (Чат 5)
# ============================================================================


def handle_v42_filters_get(
    raw_url_path: str,
    *,
    base_dir: Path,
    resolve_db_fn: Callable[[Path], tuple[Any, Path]],
    resolve_profile_router_fn: Callable[..., tuple[Any, Any, Any]] | None = None,
) -> tuple[dict[str, Any], int] | None:
    """Обрабатывает GET-маршруты фильтров/отсева v4.2 (`/api/v4/sources/rejections`)."""
    parsed = urlparse(raw_url_path)
    path = parsed.path
    if path != "/api/v4/sources/rejections":
        return None

    try:
        qs = parse_qs(parsed.query)
        source_q = (qs.get("source") or [""])[0].strip() or None
        limit_raw = (qs.get("limit") or ["80"])[0].strip()
        limit_val = int(limit_raw) if limit_raw.isdigit() else 80
        raw_pid = (qs.get("profile_id") or [""])[0].strip()
        req_pid = None if raw_pid in ("", "__all__", "all", "*") else sanitize_profile_id(raw_pid)
        if req_pid is None and raw_pid == "" and resolve_profile_router_fn is not None:
            try:
                prof, _, _ = resolve_profile_router_fn(base_dir, None, require_llm=False)
                req_pid = getattr(prof, "id", None)
            except Exception:
                req_pid = None

        db_inst, _ = resolve_db_fn(base_dir)
        res = get_rejected_vacancies(
            db_inst,
            source=source_q,
            limit=limit_val,
            profile_id=req_pid,
        )
        return (res, HTTPStatus.OK)
    except Exception as exc:
        logger.exception("Ошибка GET /api/v4/sources/rejections")
        return ({"ok": False, "error": _no_em_dash(exc)}, HTTPStatus.BAD_REQUEST)


_RESTORE_PATH_RE = re.compile(r"^/api/v4/vacancies/(\d+)/restore$")


def handle_v42_filters_post(
    raw_url_path: str,
    body: dict[str, Any],
    *,
    base_dir: Path,
    resolve_db_fn: Callable[[Path], tuple[Any, Path]],
    resolve_profile_router_fn: Callable[..., tuple[Any, Any, Any]] | None = None,
    append_log: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], int] | None:
    """Обрабатывает POST-маршруты фильтров/рынков/ручного импорта v4.2."""
    path = raw_url_path.split("?", 1)[0]
    safe_body = body if isinstance(body, dict) else {}

    m_restore = _RESTORE_PATH_RE.match(path)
    if m_restore or path == "/api/v4/vacancies/restore":
        try:
            vid = int(m_restore.group(1)) if m_restore else int(safe_body.get("id") or safe_body.get("vacancy_id") or 0)
            if vid <= 0:
                return ({"ok": False, "error": "Некорректный идентификатор вакансии"}, HTTPStatus.BAD_REQUEST)
            db_inst, _ = resolve_db_fn(base_dir)
            res = restore_rejected_vacancy(db_inst, vid)
            if append_log is not None:
                append_log(f"[INBOX] Вакансия #{vid} возвращена из отсеянных во Входящие.")
            return (res, HTTPStatus.OK)
        except LookupError as exc:
            return ({"ok": False, "error": _no_em_dash(exc)}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            logger.exception("Ошибка POST restore vacancy")
            return ({"ok": False, "error": _no_em_dash(exc)}, HTTPStatus.BAD_REQUEST)

    if path == "/api/v4/company-blacklist":
        try:
            action = str(safe_body.get("action") or "add").strip().lower()
            company = str(safe_body.get("company") or "").strip()
            raw_pid = str(safe_body.get("profile_id") or "").strip()
            req_pid = sanitize_profile_id(raw_pid) if raw_pid else None
            db_inst, _ = resolve_db_fn(base_dir)
            cfg_path = base_dir / "config.yaml"
            res = update_company_blacklist(
                cfg_path,
                action,
                company,
                profile_id=req_pid,
                db=db_inst,
            )
            if append_log is not None and company:
                verb = "добавлена в ЧС" if action == "add" else "удалена из ЧС"
                append_log(f"[FILTER] Компания «{company}» {verb}.")
            return (res, HTTPStatus.OK)
        except Exception as exc:
            logger.exception("Ошибка POST /api/v4/company-blacklist")
            return ({"ok": False, "error": _no_em_dash(exc)}, HTTPStatus.BAD_REQUEST)

    if path == "/api/v4/market-preset":
        try:
            target_market = str(safe_body.get("target_market") or "ru")
            target_language = str(safe_body.get("target_language") or "ru")
            profession_domain = str(safe_body.get("profession_domain") or "general")
            raw_pid = str(safe_body.get("profile_id") or "").strip()
            req_pid = sanitize_profile_id(raw_pid) if raw_pid else None
            cfg_path = base_dir / "config.yaml"
            res = apply_market_preset(
                cfg_path if cfg_path.exists() else None,
                target_market=target_market,
                target_language=target_language,
                profession_domain=profession_domain,
                profile_id=req_pid,
            )
            return (res, HTTPStatus.OK)
        except Exception as exc:
            logger.exception("Ошибка POST /api/v4/market-preset")
            return ({"ok": False, "error": _no_em_dash(exc)}, HTTPStatus.BAD_REQUEST)

    if path == "/api/v4/vacancies/manual-import":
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
            res = manual_import_vacancy(
                db_inst,
                cfg_arg,
                safe_body,
                llm_router=router_obj,
            )
            if append_log is not None:
                append_log(f"[IMPORT] Ручной импорт вакансии #{res['vacancy_id']} (score={res['score']}%).")
            return (res, HTTPStatus.OK)
        except Exception as exc:
            logger.exception("Ошибка POST /api/v4/vacancies/manual-import")
            return ({"ok": False, "error": _no_em_dash(exc)}, HTTPStatus.BAD_REQUEST)

    return None
