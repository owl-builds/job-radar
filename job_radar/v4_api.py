"""HTTP-шлюз аналитики, рекомендаций резюме, подготовки к интервью, дедупликации и статуса Ollama (v4.0)."""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import os
import re
import socket
import threading
import time
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import datetime, timezone
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from job_radar.config_schema import ProfileConfig, sanitize_profile_id
from job_radar.db import VacancyDB
from job_radar.keys_bundle import KeysBundleError, export_bundle, import_bundle, preview_bundle
from job_radar.llm.router import LLMRouter
from job_radar.normalization import is_real_company, make_fingerprint, normalize_company, normalize_title
from job_radar.updater import (
    GitCheckoutBlockedError,
    UpdaterError,
    check_for_updates,
    dismiss_update_version,
    prepare_and_apply_update,
)
from job_radar.v42_filters_api import handle_v42_filters_get, handle_v42_filters_post
from job_radar.v42_resume_api import handle_v42_resume_post

logger = logging.getLogger(__name__)

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"

_PREP_META_LOCK = threading.Lock()
_PREP_FLIGHT_LOCKS: dict[int, threading.Lock] = {}

_OLLAMA_CACHE_LOCK = threading.Lock()
_OLLAMA_STATUS_CACHE: dict[str, tuple[float, int, dict[str, Any]]] = {}
_OLLAMA_CACHE_TTL_SEC = 10.0

_DASH_SANITIZE_RE = re.compile(r"[\u2012\u2013\u2014\u2015\u2212]")
_EMOJI_SANITIZE_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")

_FALLBACK_SKILL_ALIASES: dict[str, str] = {
    "python": "Python",
    "python3": "Python",
    "sql": "SQL",
    "postgresql": "PostgreSQL",
    "postgres": "PostgreSQL",
    "mysql": "MySQL",
    "sqlite": "SQLite",
    "redis": "Redis",
    "clickhouse": "ClickHouse",
    "mongodb": "MongoDB",
    "docker": "Docker",
    "kubernetes": "Kubernetes",
    "k8s": "Kubernetes",
    "linux": "Linux",
    "git": "Git",
    "fastapi": "FastAPI",
    "django": "Django",
    "flask": "Flask",
    "aiohttp": "aiohttp",
    "sqlalchemy": "SQLAlchemy",
    "pydantic": "Pydantic",
    "asyncio": "Asyncio",
    "celery": "Celery",
    "pytest": "Pytest",
    "playwright": "Playwright",
    "selenium": "Selenium",
    "pandas": "Pandas",
    "numpy": "NumPy",
    "kafka": "Kafka",
    "rabbitmq": "RabbitMQ",
    "javascript": "JavaScript",
    "typescript": "TypeScript",
    "react": "React",
    "vue": "Vue.js",
    "golang": "Go",
    "llm": "LLM",
    "openai": "LLM",
    "rag": "RAG",
    "telegram": "Telegram API",
    "aiogram": "Telegram API",
}


def _clean_text(value: Any) -> str:
    txt = str(value or "")
    if not txt:
        return ""
    txt = _EMOJI_SANITIZE_RE.sub("", txt)
    txt = _DASH_SANITIZE_RE.sub("-", txt)
    return re.sub(r"[ \t]{2,}", " ", txt).strip()


def _clean_deep(obj: Any) -> Any:
    if isinstance(obj, str):
        return _clean_text(obj)
    if isinstance(obj, list):
        return [_clean_deep(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _clean_deep(v) for k, v in obj.items()}
    return obj


def _get_prep_lock(vacancy_id: int) -> threading.Lock:
    with _PREP_META_LOCK:
        if len(_PREP_FLIGHT_LOCKS) > 512:
            unlocked = [k for k, lk in _PREP_FLIGHT_LOCKS.items() if not lk.locked()]
            for k in unlocked[:256]:
                _PREP_FLIGHT_LOCKS.pop(k, None)
        lock = _PREP_FLIGHT_LOCKS.get(vacancy_id)
        if lock is None:
            lock = threading.Lock()
            _PREP_FLIGHT_LOCKS[vacancy_id] = lock
        return lock


def _call_adapted(fn: Callable[..., Any], candidates: dict[str, Any], positional_default: list[Any]) -> Any:
    """Адаптирует аргументы вызова к сигнатуре функции из job_radar.v4_intel."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*positional_default)

    params = list(sig.parameters.values())
    if not params:
        return fn()

    has_var_pos = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
    explicit_params = [
        p
        for p in params
        if p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    ]
    if not explicit_params:
        if has_var_pos:
            return fn(*positional_default)
        if has_var_kw:
            return fn(**{k: v for k, v in candidates.items()})
        return fn()

    pos_args: list[Any] = []
    kw_args: dict[str, Any] = {}
    unmatched_required: list[inspect.Parameter] = []

    for p in explicit_params:
        if p.name in candidates:
            if p.kind == inspect.Parameter.POSITIONAL_ONLY:
                pos_args.append(candidates[p.name])
            else:
                kw_args[p.name] = candidates[p.name]
        elif p.default is inspect.Parameter.empty:
            unmatched_required.append(p)

    if unmatched_required:
        if has_var_pos or all(
            p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            for p in unmatched_required
        ):
            return fn(*positional_default[: len(explicit_params)])

    return fn(*pos_args, **kw_args)


# --- Встроенные совместимые реализации (активируются только если job_radar.v4_intel недоступен) ---


def _fallback_probe_local_ollama(base_url: str = DEFAULT_OLLAMA_URL, timeout: float = 0.35) -> dict[str, Any]:
    """Безопасно проверяет локальный демон Ollama по IPv4 127.0.0.1:11434."""
    unavailable: dict[str, Any] = {
        "available": False,
        "models": [],
        "recommended_model": None,
    }
    try:
        clean_base = (base_url or DEFAULT_OLLAMA_URL).strip().rstrip("/")
        if clean_base.endswith("/v1"):
            clean_base = clean_base[:-3].rstrip("/")
        parsed_u = urlparse(clean_base if "://" in clean_base else f"http://{clean_base}")
        host = parsed_u.hostname or "127.0.0.1"
        port = parsed_u.port or 11434
        probe_host = "127.0.0.1" if host == "localhost" else host

        with socket.create_connection((probe_host, port), timeout=min(0.2, max(0.05, float(timeout)))):
            pass

        req = urllib.request.Request(
            f"{parsed_u.scheme or 'http'}://{probe_host}:{port}/api/tags",
            headers={"Accept": "application/json"},
            method="GET",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=max(0.15, float(timeout))) as resp:
            if int(getattr(resp, "status", 200) or 200) != 200:
                return unavailable
            payload = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace"))
    except Exception:
        return unavailable

    raw_models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(raw_models, list):
        return unavailable

    excluded = ("embed", "bge", "minilm", "rerank", "whisper", "tts", "clip", "nomic-embed")
    models: list[str] = []
    for item in raw_models:
        name = str(item.get("name") or item.get("model") or "").strip() if isinstance(item, dict) else str(item or "").strip()
        if not name or any(tok in name.lower() for tok in excluded):
            continue
        if name not in models:
            models.append(name)

    def _prio(m: str) -> tuple[int, str]:
        low = m.lower()
        for idx_p, fam in enumerate(("qwen3", "qwen2.5", "deepseek", "glm", "llama3", "llama-3", "mistral")):
            if fam in low:
                return (idx_p, low)
        return (9, low)

    models.sort(key=_prio)
    return {
        "available": True,
        "models": models,
        "recommended_model": models[0] if models else None,
    }


def _percentile_linear(sorted_vals: list[int], q: float) -> int | None:
    if not sorted_vals:
        return None
    n = len(sorted_vals)
    if n == 1:
        return int(sorted_vals[0])
    pos = (n - 1) * q
    lo = int(pos)
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return int(round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac))


def _extract_skills_fast(text: str) -> set[str]:
    found: set[str] = set()
    for tok in re.findall(r"[A-Za-z0-9+#]{2,}", (text or "").lower()):
        mapped = _FALLBACK_SKILL_ALIASES.get(tok)
        if mapped:
            found.add(mapped)
    low = (text or "").lower()
    if "парсинг" in low or "парсер" in low:
        found.add("Web Scraping")
    if "автоматизац" in low:
        found.add("Automation")
    return found


def _fallback_compute_market_insights(
    vacancies: list[dict[str, Any]] | None,
    profile: ProfileConfig | dict[str, Any] | None = None,
) -> dict[str, Any]:
    prof_dict = (
        profile.model_dump(mode="json")
        if isinstance(profile, ProfileConfig)
        else (dict(profile) if isinstance(profile, dict) else {})
    )
    scoring_cfg = prof_dict.get("scoring") if isinstance(prof_dict.get("scoring"), dict) else {}
    min_score = int(prof_dict.get("min_score") or scoring_cfg.get("min_score") or 60)

    prof_blob_parts: list[str] = [
        str(prof_dict.get("bio") or ""),
        str(prof_dict.get("projects_bank") or ""),
        str(prof_dict.get("real_cases") or ""),
    ]
    tiers = prof_dict.get("skill_tiers") if isinstance(prof_dict.get("skill_tiers"), dict) else {}
    facts = prof_dict.get("facts") if isinstance(prof_dict.get("facts"), dict) else {}
    for lst_key in ("hands_on_experience", "ai_assisted_stack"):
        if isinstance(tiers.get(lst_key), list):
            prof_blob_parts.extend(str(x) for x in tiers[lst_key])
    if isinstance(facts.get("confirmed_skills"), list):
        prof_blob_parts.extend(str(x) for x in facts["confirmed_skills"])
    profile_skills = _extract_skills_fast(" ".join(prof_blob_parts))

    funnel = {"inbox": 0, "applied": 0, "interview": 0, "offer": 0, "rejected": 0, "skipped": 0}
    source_stats: dict[str, dict[str, int]] = {}
    salaries: list[int] = []
    skill_counts: Counter[str] = Counter()

    total_analyzed = 0
    matched_count = 0
    applied_count = 0

    for vac in vacancies or ():
        if not isinstance(vac, dict):
            continue
        total_analyzed += 1
        score = int(vac.get("score") or 0)
        u_status = str(vac.get("user_status") or "").strip().lower()
        u_stage = str(vac.get("user_stage") or "").strip().lower()
        p_status = str(vac.get("status") or "").strip().lower()

        if p_status == "skipped" or u_status == "irrelevant" or u_stage == "hidden":
            bucket = "skipped"
        elif u_status == "offer" or u_stage == "offer":
            bucket = "offer"
        elif u_status == "interview" or u_stage == "interview":
            bucket = "interview"
        elif u_status == "rejected" or u_stage == "rejected":
            bucket = "rejected"
        elif u_status == "applied" or u_stage == "applied":
            bucket = "applied"
        else:
            bucket = "inbox"
        funnel[bucket] += 1

        is_matched = score >= min_score
        if is_matched:
            matched_count += 1

        is_applied = bucket in ("applied", "interview", "offer") or (
            bucket == "rejected" and bool(str(vac.get("applied_at") or "").strip())
        )
        if is_applied:
            applied_count += 1

        raw_src = str(vac.get("source") or "unknown").strip().lower()
        src_key = "telegram" if raw_src.startswith("tg:") else (raw_src.split(":", 1)[0] or "unknown")
        st_row = source_stats.setdefault(src_key, {"collected": 0, "matched": 0, "applied": 0})
        st_row["collected"] += 1
        if is_matched:
            st_row["matched"] += 1
        if is_applied:
            st_row["applied"] += 1

        # salary_min_norm и salary_max_norm в БД уже нормализованы в RUB
        s_min = vac.get("salary_min_norm")
        s_max = vac.get("salary_max_norm")
        val_rub: int | None = None
        if isinstance(s_min, int | float) and isinstance(s_max, int | float) and s_min > 0 and s_max > 0:
            val_rub = int(round((float(s_min) + float(s_max)) / 2.0))
        elif isinstance(s_max, int | float) and s_max > 0:
            val_rub = int(round(float(s_max)))
        elif isinstance(s_min, int | float) and s_min > 0:
            val_rub = int(round(float(s_min)))
        if val_rub is not None and 10_000 <= val_rub <= 1_500_000:
            salaries.append(val_rub)

        if score >= 45:
            blob = f"{vac.get('title') or ''} {str(vac.get('description') or '')[:1500]} {vac.get('ats_gaps') or ''}"
            for sk in _extract_skills_fast(blob):
                skill_counts[sk] += 1

    salaries.sort()
    top_skills = [
        {"name": sk, "count": int(cnt), "in_profile": sk in profile_skills}
        for sk, cnt in sorted(skill_counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))[:12]
    ]
    source_funnel = [
        {"source": src, "collected": vals["collected"], "matched": vals["matched"], "applied": vals["applied"]}
        for src, vals in sorted(source_stats.items(), key=lambda kv: (-kv[1]["collected"], kv[0]))
    ]

    return {
        "total_analyzed": total_analyzed,
        "matched_count": matched_count,
        "applied_count": applied_count,
        "salary_median_rub": _percentile_linear(salaries, 0.50),
        "salary_p25_rub": _percentile_linear(salaries, 0.25),
        "salary_p75_rub": _percentile_linear(salaries, 0.75),
        "salary_samples_count": len(salaries),
        "top_demanded_skills": top_skills,
        "source_funnel": source_funnel,
        "funnel": funnel,
    }


def _fallback_generate_resume_recommendations(
    market_stats: dict[str, Any],
    profile: ProfileConfig | dict[str, Any] | None = None,
) -> dict[str, Any]:
    prof_dict = (
        profile.model_dump(mode="json")
        if isinstance(profile, ProfileConfig)
        else (dict(profile) if isinstance(profile, dict) else {})
    )
    raw_skills = market_stats.get("top_demanded_skills") if isinstance(market_stats, dict) else []
    missing: list[str] = []
    present: list[str] = []
    if isinstance(raw_skills, list):
        for item in raw_skills:
            if not isinstance(item, dict):
                continue
            nm = str(item.get("name") or item.get("skill") or "").strip()
            if not nm:
                continue
            if item.get("in_profile"):
                present.append(nm)
            else:
                missing.append(nm)

    wordings: list[dict[str, str]] = []
    if present:
        top_ok = ", ".join(present[:4])
        wordings.append(
            {
                "current_topic": f"Подтвержденный стек ({top_ok})",
                "suggested_honest_phrasing": (
                    f"Вынеси на первый экран резюме практические задачи на {top_ok}: "
                    "что именно разрабатывал, автоматизировал и доводил до результата."
                ),
                "reason": "Эти навыки чаще всего встречаются в целевых вакансиях базы.",
            }
        )
    if missing:
        top_miss = ", ".join(missing[:3])
        wordings.append(
            {
                "current_topic": f"Частые требования рынка ({top_miss})",
                "suggested_honest_phrasing": (
                    f"Не приписывай коммерческий опыт по {top_miss}: если инструмент близок к твоим задачам, "
                    "добавь небольшой учебный или pet-пример в раздел самостоятельной практики."
                ),
                "reason": "Честная подача защищает на техническом интервью и закрывает первичный скрининг.",
            }
        )
    if not wordings:
        wordings.append(
            {
                "current_topic": str(prof_dict.get("name") or "Ключевой опыт в резюме"),
                "suggested_honest_phrasing": (
                    "Опиши 2-3 реальных проекта по схеме «задача - стек - измеримый итог» без выдуманных метрик."
                ),
                "reason": "Предметные кейсы повышают конверсию откликов в приглашения.",
            }
        )

    search_cfg = prof_dict.get("search") if isinstance(prof_dict.get("search"), dict) else {}
    existing_q = {str(q).strip().lower() for q in (search_cfg.get("queries") or []) if str(q).strip()}
    queries: list[str] = []
    for sk in present[:4]:
        cand = f"{sk} удаленно"
        if cand.lower() not in existing_q:
            queries.append(cand)

    return {
        "missing_high_demand": missing[:8],
        "wording_improvements": wordings[:5],
        "query_suggestions": queries[:6],
    }


def _fallback_generate_interview_prep(
    vacancy: dict[str, Any],
    profile: ProfileConfig | dict[str, Any] | None = None,
) -> dict[str, Any]:
    title = _clean_text(vacancy.get("title") or "Целевая роль")
    company = _clean_text(vacancy.get("company") or "Компания")
    cons = _clean_text(vacancy.get("cons") or vacancy.get("ats_gaps") or "")
    has_test = bool(vacancy.get("has_test"))
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    role_summary = (
        f"Позиция {title} в компании {company}. Сделай упор на подтвержденные практические кейсы из профиля "
        "и заранее обозначь честные границы опыта по смежным инструментам."
    )
    likely_questions = [
        {
            "question": f"Какие задачи из вашего реального опыта ближе всего к позиции «{title}»?",
            "honest_answer_angle": (
                "Разбери 1-2 рабочих проекта из профиля: какая стояла проблема, какие инструменты применял лично и как проверял результат."
            ),
        },
        {
            "question": "Как вы работаете с новыми технологиями, если в проекте есть незнакомый стек?",
            "honest_answer_angle": (
                "Честно обозначь текущий уровень, покажи смежную техническую базу и план быстрого погружения на практической задаче."
            ),
        },
        {
            "question": "Как вы проверяете надежность кода и граничные случаи перед сдачей работы?",
            "honest_answer_angle": (
                "Опиши проверку на реальных входных данных, логирование ошибок и воспроизводимый запуск."
            ),
        },
    ]
    gap_points = [
        (
            f"По замечанию «{cons[:120]}»: прямо подтверди отсутствие коммерческого стажа в этом узле и предложи опору на смежный стек."
            if cons
            else "Не завышай коммерческий стаж по технологиям вне профиля: спокойно переводи разговор в практические задачи испытательного срока."
        ),
        "При обсуждении ИИ-инструментов делай акцент на инженерном контроле архитектуры, безопасности и ручной верификации кода.",
    ]
    questions_to_ask = [
        "Какие конкретные результаты ожидаются от специалиста в первые 30-60 дней работы?",
        "Как устроены постановка задач, код-ревью и приемка результата в команде?",
        "Какой стек и какие интеграции сейчас являются самыми приоритетными в проекте?",
    ]
    test_tips = [
        (
            "По вакансии отмечено тестовое задание: уточни критерии оценки и ожидаемый лимит времени до старта."
            if has_test
            else "Если предложат тестовое задание, согласуй компактный объем (2-4 часа) и формат проверки."
        ),
        "Приложи краткий README с инструкцией запуска и списком проверенных крайних случаев.",
    ]

    return {
        "role_summary": role_summary,
        "likely_questions": likely_questions,
        "gap_talking_points": gap_points,
        "questions_to_ask": questions_to_ask,
        "test_task_tips": test_tips,
        "generated_at": now_iso,
    }


def _fallback_compute_duplicate_clusters(vacancies: list[dict[str, Any]] | None) -> dict[int, dict[str, Any]]:
    if not vacancies:
        return {}
    by_id: dict[int, dict[str, Any]] = {}
    for v in vacancies:
        if not isinstance(v, dict):
            continue
        raw_id = v.get("id")
        try:
            vid = int(raw_id)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        by_id[vid] = v

    buckets: dict[str, list[int]] = defaultdict(list)
    for vid, v in sorted(by_id.items()):
        comp = str(v.get("company") or "")
        title = str(v.get("title") or "")
        url = str(v.get("url") or "").strip().lower().split("?", 1)[0].rstrip("/")
        if is_real_company(comp):
            fp = str(v.get("fingerprint") or "") or make_fingerprint(title, comp)
            key = f"fp:{fp}"
        elif url:
            key = f"url:{url}"
        else:
            key = f"nt:{normalize_title(title)}|{normalize_company(comp)}"
            if key.endswith("|"):
                continue
        buckets[key].append(vid)

    src_prio = {"getmatch": 32, "habr": 30, "hh": 30, "hh_kz": 28, "geekjob": 26, "zarplata": 22, "rabota": 20}
    out: dict[int, dict[str, Any]] = {}
    for vids in buckets.values():
        if len(vids) < 2:
            continue
        ranked = sorted(
            vids,
            key=lambda i: (
                src_prio.get(str(by_id[i].get("source") or "").split(":", 1)[0].lower(), 0),
                int(by_id[i].get("score") or 0),
                -i,
            ),
            reverse=True,
        )
        rec_id = ranked[0]
        h = hashlib.blake2b(",".join(str(x) for x in sorted(vids)).encode("ascii"), digest_size=6).hexdigest()
        cid = f"cl_{h}"
        all_sibs = [
            {
                "id": i,
                "source": str(by_id[i].get("source") or ""),
                "url": str(by_id[i].get("url") or ""),
                "salary": str(by_id[i].get("salary") or ""),
                "score": int(by_id[i].get("score") or 0),
            }
            for i in ranked
        ]
        for i in vids:
            out[i] = {
                "cluster_id": cid,
                "duplicate_count": len(vids),
                "recommended_id": rec_id,
                "siblings": [dict(s) for s in all_sibs if s["id"] != i],
            }
    return out


# --- Защищённые обёртки с ленивым импортом job_radar.v4_intel и нормализацией контрактов ---


def get_ollama_status_safe(*, base_url: str = DEFAULT_OLLAMA_URL, force: bool = False) -> dict[str, Any]:
    """Возвращает статус локальной Ollama через ленивый импорт v4_intel с коротким потокобезопасным кэшем."""
    probe_fn: Callable[..., Any] = _fallback_probe_local_ollama
    try:
        from job_radar.v4_intel import local_ollama_bridge

        cand = getattr(local_ollama_bridge, "probe_local_ollama", None)
        if callable(cand):
            probe_fn = cand
    except Exception as exc:
        logger.debug("Fallback probe_local_ollama (импорт): %s", exc)
        probe_fn = _fallback_probe_local_ollama

    in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
    cache_key = (base_url or DEFAULT_OLLAMA_URL).strip().lower()
    fn_id = id(probe_fn)
    now = time.monotonic()

    if not force and not in_pytest:
        with _OLLAMA_CACHE_LOCK:
            cached = _OLLAMA_STATUS_CACHE.get(cache_key)
            if cached is not None and cached[1] == fn_id and (now - cached[0]) < _OLLAMA_CACHE_TTL_SEC:
                return dict(cached[2])

    try:
        raw = _call_adapted(
            probe_fn,
            {"base_url": base_url, "timeout": 0.35},
            [base_url],
        )
    except Exception as exc:
        logger.debug("Ошибка при опросе локальной Ollama (%s): %s", base_url, exc)
        raw = {"available": False, "models": [], "recommended_model": None}

    raw_dict = raw if isinstance(raw, dict) else {}
    available = bool(raw_dict.get("available"))
    raw_models = raw_dict.get("models")
    models = [str(m).strip() for m in raw_models if str(m or "").strip()] if isinstance(raw_models, list) else []
    rec_raw = raw_dict.get("recommended_model")
    recommended_model = str(rec_raw).strip() if rec_raw else (models[0] if models else None)
    if not available:
        models = []
        recommended_model = None

    normalized = {
        "available": available,
        "models": models,
        "recommended_model": recommended_model,
    }
    if not in_pytest:
        with _OLLAMA_CACHE_LOCK:
            _OLLAMA_STATUS_CACHE[cache_key] = (now, fn_id, dict(normalized))
    return normalized


def compute_market_insights_safe(
    vacancies: list[dict[str, Any]],
    profile: ProfileConfig | dict[str, Any] | None,
) -> dict[str, Any]:
    """Вычисляет рыночную аналитику через job_radar.v4_intel.resume_tailor с защитным fallback."""
    raw: dict[str, Any] | None = None
    try:
        from job_radar.v4_intel import resume_tailor

        fn = getattr(resume_tailor, "compute_market_insights", None)
        if callable(fn):
            res = _call_adapted(
                fn,
                {"vacancies": vacancies, "profile": profile},
                [vacancies, profile],
            )
            if isinstance(res, dict):
                raw = res
    except Exception as exc:
        logger.warning("Fallback compute_market_insights в v4_api: %s", exc)

    if raw is None:
        raw = _fallback_compute_market_insights(vacancies, profile)

    raw_funnel = raw.get("funnel") if isinstance(raw.get("funnel"), dict) else {}
    funnel = {
        "inbox": int(raw_funnel.get("inbox") or 0),
        "applied": int(raw_funnel.get("applied") or 0),
        "interview": int(raw_funnel.get("interview") or 0),
        "offer": int(raw_funnel.get("offer") or 0),
        "rejected": int(raw_funnel.get("rejected") or 0),
        "skipped": int(raw_funnel.get("skipped") or 0),
    }

    skills_out: list[dict[str, Any]] = []
    for item in raw.get("top_demanded_skills") or []:
        if not isinstance(item, dict):
            continue
        name = _clean_text(item.get("name") or item.get("skill") or "")
        if not name:
            continue
        skills_out.append(
            {
                "name": name,
                "count": int(item.get("count") or 0),
                "in_profile": bool(item.get("in_profile", False)),
            }
        )

    sources_out: list[dict[str, Any]] = []
    for row in raw.get("source_funnel") or []:
        if not isinstance(row, dict):
            continue
        src = _clean_text(row.get("source") or "")
        if not src:
            continue
        sources_out.append(
            {
                "source": src,
                "collected": int(row.get("collected") or 0),
                "matched": int(row.get("matched") or 0),
                "applied": int(row.get("applied") or 0),
            }
        )

    def _opt_int(val: Any) -> int | None:
        if val is None or isinstance(val, bool):
            return None
        try:
            iv = int(round(float(val)))
            return iv if iv > 0 else None
        except (TypeError, ValueError):
            return None

    scored_vals = [
        int(v.get("score") or 0)
        for v in vacancies
        if isinstance(v, dict) and int(v.get("score") or 0) > 0
    ]
    avg_score_val = round(sum(scored_vals) / len(scored_vals)) if scored_vals else None

    return {
        "total_analyzed": int(raw.get("total_analyzed") or 0),
        "matched_count": int(raw.get("matched_count") or 0),
        "applied_count": int(raw.get("applied_count") or 0),
        "avg_score": avg_score_val,
        "salary_median_rub": _opt_int(raw.get("salary_median_rub")),
        "salary_p25_rub": _opt_int(raw.get("salary_p25_rub")),
        "salary_p75_rub": _opt_int(raw.get("salary_p75_rub")),
        "salary_samples_count": int(raw.get("salary_samples_count") or 0),
        "top_demanded_skills": skills_out,
        "source_funnel": sources_out,
        "funnel": funnel,
    }


def generate_resume_recommendations_safe(
    market_stats: dict[str, Any],
    profile: ProfileConfig | dict[str, Any] | None,
    router: LLMRouter | None,
) -> dict[str, Any]:
    """Генерирует честные рекомендации по усилению резюме через job_radar.v4_intel.resume_tailor."""
    smart_router = router.for_smart() if (router is not None and hasattr(router, "for_smart")) else router
    raw: dict[str, Any] | None = None
    try:
        from job_radar.v4_intel import resume_tailor

        fn = getattr(resume_tailor, "generate_resume_recommendations", None)
        if callable(fn):
            res = _call_adapted(
                fn,
                {
                    "market_stats": market_stats,
                    "insights": market_stats,
                    "profile": profile,
                    "router": smart_router,
                },
                [market_stats, profile, smart_router],
            )
            if isinstance(res, dict):
                raw = res
    except Exception as exc:
        logger.warning("Fallback generate_resume_recommendations в v4_api: %s", exc)

    if raw is None:
        raw = _fallback_generate_resume_recommendations(market_stats, profile)

    missing = [_clean_text(x) for x in (raw.get("missing_high_demand") or []) if _clean_text(x)]
    wordings: list[dict[str, str]] = []
    for item in raw.get("wording_improvements") or []:
        if not isinstance(item, dict):
            continue
        topic = _clean_text(item.get("current_topic") or item.get("title") or "")
        phrasing = _clean_text(item.get("suggested_honest_phrasing") or item.get("phrase") or "")
        reason = _clean_text(item.get("reason") or "")
        if topic and phrasing:
            wordings.append(
                {
                    "current_topic": topic,
                    "suggested_honest_phrasing": phrasing,
                    "reason": reason,
                }
            )
    queries = [_clean_text(q) for q in (raw.get("query_suggestions") or []) if _clean_text(q)]

    # Обогащаем missing_skills реальными счётчиками упоминаний из market_stats для UI Потока 3
    skill_counts_map: dict[str, int] = {}
    for sk_item in (market_stats.get("top_demanded_skills") or []) if isinstance(market_stats, dict) else []:
        if isinstance(sk_item, dict):
            sk_label = _clean_text(sk_item.get("name") or sk_item.get("skill") or "").lower()
            if sk_label:
                skill_counts_map[sk_label] = int(sk_item.get("count") or 0)
    missing_skills_rich = [
        {"skill": s, "count": skill_counts_map[s.lower()]} if s.lower() in skill_counts_map else {"skill": s}
        for s in missing
    ]

    # Dual-contract совместимость: сохраняем 100% ключей контракта Потока 2 + зеркала для frontend/src/utils/v4.ts
    suggested_honest_alias = [
        {
            "id": f"phrase-{idx}",
            "title": w["current_topic"],
            "phrase": w["suggested_honest_phrasing"],
            "reason": w["reason"],
        }
        for idx, w in enumerate(wordings)
    ]
    return {
        "missing_high_demand": missing,
        "wording_improvements": wordings,
        "query_suggestions": queries,
        "missing_skills": missing_skills_rich,
        "suggested_honest_phrasing": suggested_honest_alias,
    }


def _normalize_interview_prep_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Приводит пакет подготовки к собеседованию к контракту Потока 2 и совместимому виду для UI Потока 3."""
    role_summary = _clean_text(raw.get("role_summary") or raw.get("summary") or "")
    likely_questions: list[dict[str, str]] = []
    for item in raw.get("likely_questions") or raw.get("questions_and_answers") or []:
        if not isinstance(item, dict):
            continue
        q = _clean_text(item.get("question") or "")
        ans = _clean_text(item.get("honest_answer_angle") or item.get("honest_answer") or "")
        if q:
            likely_questions.append(
                {
                    "question": q,
                    "honest_answer_angle": ans,
                    "honest_answer": ans,
                }
            )

    gap_points = [_clean_text(x) for x in (raw.get("gap_talking_points") or []) if _clean_text(x)]
    questions_to_ask = [_clean_text(x) for x in (raw.get("questions_to_ask") or []) if _clean_text(x)]
    test_tips = [_clean_text(x) for x in (raw.get("test_task_tips") or []) if _clean_text(x)]
    exp_points = [_clean_text(x) for x in (raw.get("talking_points") or []) if _clean_text(x)]
    generated_at = _clean_text(raw.get("generated_at") or "") or datetime.now(timezone.utc).isoformat(timespec="seconds")

    return {
        "role_summary": role_summary,
        "likely_questions": likely_questions,
        "gap_talking_points": gap_points,
        "questions_to_ask": questions_to_ask,
        "test_task_tips": test_tips,
        "generated_at": generated_at,
        # Зеркальные поля для frontend/src/utils/v4.ts:parseInterviewPrep
        "summary": role_summary,
        "talking_points": exp_points,
        "gaps": list(gap_points),
        "questions_for_hr": list(questions_to_ask),
    }


def generate_interview_prep_safe(
    vacancy: dict[str, Any],
    profile: ProfileConfig | dict[str, Any] | None,
    router: LLMRouter | None,
) -> dict[str, Any]:
    """Генерирует пакет подготовки к собеседованию через job_radar.v4_intel.interview_copilot с защитным fallback."""
    smart_router = router.for_smart() if (router is not None and hasattr(router, "for_smart")) else router
    raw: dict[str, Any] | None = None
    try:
        from job_radar.v4_intel import interview_copilot

        fn = getattr(interview_copilot, "generate_interview_prep", None)
        if callable(fn):
            res = _call_adapted(
                fn,
                {"vacancy": vacancy, "profile": profile, "router": smart_router},
                [vacancy, profile, smart_router],
            )
            if isinstance(res, dict):
                raw = res
    except Exception as exc:
        logger.warning("Fallback generate_interview_prep в v4_api: %s", exc)

    if raw is None:
        raw = _fallback_generate_interview_prep(vacancy, profile)

    return _normalize_interview_prep_payload(_clean_deep(raw))


def compute_duplicate_clusters_safe(vacancies: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Вычисляет кросс-площадочные кластеры дублей через job_radar.v4_intel.dedup_cluster с защитным fallback."""
    if not vacancies:
        return {}

    # Группируем по profile_id, чтобы одинаковая вакансия в разных профилях пользователя не считалась дублем
    by_profile: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for v in vacancies:
        if isinstance(v, dict):
            pid = str(v.get("profile_id") or "default")
            by_profile[pid].append(v)

    dedup_fn: Callable[[list[dict[str, Any]]], dict[int, dict[str, Any]]] = _fallback_compute_duplicate_clusters
    try:
        from job_radar.v4_intel import dedup_cluster

        cand = getattr(dedup_cluster, "compute_duplicate_clusters", None)
        if callable(cand):
            dedup_fn = cand
    except Exception as exc:
        logger.debug("Fallback compute_duplicate_clusters (импорт): %s", exc)
        dedup_fn = _fallback_compute_duplicate_clusters

    merged: dict[int, dict[str, Any]] = {}
    for prof_vacs in by_profile.values():
        if len(prof_vacs) < 2:
            continue
        try:
            part = dedup_fn(prof_vacs)
        except Exception as exc:
            logger.warning("Fallback compute_duplicate_clusters в v4_api: %s", exc)
            part = _fallback_compute_duplicate_clusters(prof_vacs)
        if not isinstance(part, dict):
            continue
        for raw_vid, c_info in part.items():
            try:
                vid = int(raw_vid)
            except (TypeError, ValueError):
                continue
            if not isinstance(c_info, dict):
                continue
            sibs_clean: list[dict[str, Any]] = []
            for s in c_info.get("siblings") or []:
                if not isinstance(s, dict):
                    continue
                try:
                    sid = int(s.get("id") or 0)
                except (TypeError, ValueError):
                    sid = 0
                sibs_clean.append(
                    {
                        "id": sid,
                        "source": str(s.get("source") or ""),
                        "url": str(s.get("url") or ""),
                        "salary": _clean_text(s.get("salary") or ""),
                        "score": int(s.get("score") or 0),
                    }
                )
            merged[vid] = {
                "cluster_id": str(c_info.get("cluster_id") or f"cl_{vid}"),
                "duplicate_count": max(2, int(c_info.get("duplicate_count") or (len(sibs_clean) + 1))),
                "recommended_id": int(c_info.get("recommended_id") or vid),
                "siblings": sibs_clean,
            }
    return merged


def enrich_vacancies_with_duplicates(
    items: list[dict[str, Any]],
    pool: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Обогащает карточки вакансий полями duplicate_count (default 1) и duplicate_siblings (default [])."""
    if not items:
        return items

    effective_pool = pool if pool is not None else items
    prepared_pool: list[dict[str, Any]] = []
    synth_key_to_id: dict[str, int] = {}
    next_synth_id = -1

    for raw in effective_pool:
        if not isinstance(raw, dict):
            continue
        raw_id = raw.get("id")
        vid: int | None = None
        if raw_id is not None and str(raw_id).strip().lstrip("-").isdigit():
            val = int(str(raw_id).strip())
            if val != 0:
                vid = val
        if vid is None:
            ukey = f"{str(raw.get('profile_id') or '')}|{str(raw.get('source') or '')}|{str(raw.get('url') or '')}"
            if ukey not in synth_key_to_id:
                synth_key_to_id[ukey] = next_synth_id
                next_synth_id -= 1
            vid = synth_key_to_id[ukey]
            cloned = dict(raw)
            cloned["id"] = vid
            prepared_pool.append(cloned)
        else:
            prepared_pool.append(raw)

    clusters = compute_duplicate_clusters_safe(prepared_pool)

    enriched_out: list[dict[str, Any]] = []
    for card in items:
        if not isinstance(card, dict):
            continue
        item_copy = dict(card)
        raw_id = item_copy.get("id")
        lookup_id: int | None = None
        if raw_id is not None and str(raw_id).strip().lstrip("-").isdigit():
            val = int(str(raw_id).strip())
            if val != 0:
                lookup_id = val
        if lookup_id is None:
            ukey = (
                f"{str(item_copy.get('profile_id') or '')}|"
                f"{str(item_copy.get('source') or '')}|"
                f"{str(item_copy.get('url') or '')}"
            )
            lookup_id = synth_key_to_id.get(ukey)

        c_info = clusters.get(lookup_id) if lookup_id is not None else None
        if c_info is not None:
            item_copy["duplicate_count"] = int(c_info["duplicate_count"])
            item_copy["duplicate_siblings"] = [dict(s) for s in c_info["siblings"]]
            item_copy["duplicate_group_id"] = str(c_info["cluster_id"])
            item_copy["duplicate_recommended_id"] = int(c_info["recommended_id"])
        else:
            item_copy["duplicate_count"] = 1
            item_copy["duplicate_siblings"] = []
        enriched_out.append(item_copy)

    return enriched_out


# --- HTTP-обработчики маршрутов /api/v4/* для gui_setup.py ---


def handle_v4_get(
    raw_url_path: str,
    *,
    base_dir: Path,
    resolve_db_fn: Callable[[Path], tuple[VacancyDB, Path]],
    resolve_profile_router_fn: Callable[..., tuple[ProfileConfig, LLMRouter | None, Any]],
    client_ip: str | None = None,
) -> tuple[dict[str, Any], int] | None:
    """Обрабатывает GET-маршруты /api/v4/*. Возвращает (payload, http_status) или None."""
    parsed = urlparse(raw_url_path)
    path = parsed.path
    if not path.startswith("/api/v4/"):
        return None

    qs = parse_qs(parsed.query)
    raw_pid = (qs.get("profile_id") or [""])[0].strip()
    req_pid = None if raw_pid in ("", "__all__", "all", "*") else sanitize_profile_id(raw_pid)
    force_q = (qs.get("force") or ["0"])[0].strip().lower() in ("1", "true", "yes")

    if path == "/api/v4/updates/status":
        if not _is_loopback_client(client_ip):
            return (
                {"ok": False, "error": "Проверка обновлений доступна только локально (127.0.0.1)."},
                HTTPStatus.FORBIDDEN,
            )
        status_payload = check_for_updates(base_dir, force=force_q)
        return (_clean_deep(status_payload), HTTPStatus.OK)

    if path == "/api/v4/ollama-status":
        ollama_info = get_ollama_status_safe(force=force_q)
        return (
            {
                "ok": True,
                "available": ollama_info["available"],
                "models": ollama_info["models"],
                "recommended_model": ollama_info["recommended_model"],
            },
            HTTPStatus.OK,
        )

    if path == "/api/v4/market-insights":
        try:
            db_inst, _ = resolve_db_fn(base_dir)
            profile, _, _ = resolve_profile_router_fn(base_dir, req_pid, require_llm=False)
            target_pid = req_pid or profile.id
            vacancies = db_inst.list_vacancies_for_analytics(
                profile_id=target_pid,
                include_skipped=True,
                include_pending=False,
                desc_max_len=1600,
            )
            insights = compute_market_insights_safe(vacancies, profile)
            ollama_info = get_ollama_status_safe(force=force_q)
            return (
                {
                    "ok": True,
                    "profile_id": target_pid,
                    "insights": insights,
                    "ollama": ollama_info,
                    # Верхнеуровневое зеркало для прямого чтения в frontend/src/utils/v4.ts
                    "total_analyzed": insights["total_analyzed"],
                    "matched_count": insights["matched_count"],
                    "matching_count": insights["matched_count"],
                    "applied_count": insights["applied_count"],
                    "avg_score": insights["avg_score"],
                    "salary_median_rub": insights["salary_median_rub"],
                    "salary_p25_rub": insights["salary_p25_rub"],
                    "salary_p75_rub": insights["salary_p75_rub"],
                    "salary_samples_count": insights["salary_samples_count"],
                    "salary_sample_count": insights["salary_samples_count"],
                    "top_demanded_skills": insights["top_demanded_skills"],
                    "source_funnel": insights["source_funnel"],
                    "funnel": insights["funnel"],
                },
                HTTPStatus.OK,
            )
        except Exception as exc:
            logger.exception("Ошибка GET /api/v4/market-insights")
            return ({"ok": False, "error": _clean_text(exc)}, HTTPStatus.BAD_REQUEST)

    if path == "/api/v4/duplicates":
        try:
            db_inst, _ = resolve_db_fn(base_dir)
            effective_pid = req_pid
            if effective_pid is None and raw_pid == "":
                profile, _, _ = resolve_profile_router_fn(base_dir, None, require_llm=False)
                effective_pid = profile.id
            vacancies = db_inst.list_vacancies_for_analytics(
                profile_id=effective_pid,
                include_skipped=False,
                include_pending=False,
                desc_max_len=2200,
            )
            clusters_int = compute_duplicate_clusters_safe(vacancies)
            clusters_str: dict[str, dict[str, Any]] = {str(k): v for k, v in clusters_int.items()}

            payload: dict[str, Any] = {
                "ok": True,
                "clusters": clusters_str,
            }
            raw_vid = (qs.get("vacancy_id") or [""])[0].strip()
            if raw_vid and raw_vid.lstrip("-").isdigit():
                vid = int(raw_vid)
                c_entry = clusters_int.get(vid)
                payload["vacancy_id"] = vid
                payload["duplicate_group_id"] = c_entry["cluster_id"] if c_entry else None
                payload["duplicate_count"] = int(c_entry["duplicate_count"]) if c_entry else 1
                payload["duplicate_siblings"] = list(c_entry["siblings"]) if c_entry else []
            return (payload, HTTPStatus.OK)
        except Exception as exc:
            logger.exception("Ошибка GET /api/v4/duplicates")
            return ({"ok": False, "error": _clean_text(exc)}, HTTPStatus.BAD_REQUEST)

    v42_get = handle_v42_filters_get(
        raw_url_path,
        base_dir=base_dir,
        resolve_db_fn=resolve_db_fn,
        resolve_profile_router_fn=resolve_profile_router_fn,
    )
    if v42_get is not None:
        return v42_get

    return ({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)


def _parse_bool_flag(value: Any, *, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return bool(value)
    low = str(value).strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off", ""):
        return False
    return default


def _is_loopback_client(client_ip: str | None) -> bool:
    if not client_ip:
        return True
    ip = str(client_ip).strip().lower()
    return ip in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1")


def handle_v4_post(
    raw_url_path: str,
    body: dict[str, Any],
    *,
    base_dir: Path,
    resolve_db_fn: Callable[[Path], tuple[VacancyDB, Path]],
    resolve_profile_router_fn: Callable[..., tuple[ProfileConfig, LLMRouter | None, Any]],
    append_log: Callable[[str], None] | None = None,
    client_ip: str | None = None,
    schedule_shutdown: Callable[[], None] | None = None,
) -> tuple[dict[str, Any], int] | None:
    """Обрабатывает POST-маршруты /api/v4/*. Возвращает (payload, http_status) или None."""
    path = raw_url_path.split("?", 1)[0]
    if not path.startswith("/api/v4/"):
        return None

    safe_body = body if isinstance(body, dict) else {}

    if path.startswith("/api/v4/updates/"):
        if not _is_loopback_client(client_ip):
            return (
                {"ok": False, "error": "Управление обновлениями доступно только локально (127.0.0.1)."},
                HTTPStatus.FORBIDDEN,
            )

        if path == "/api/v4/updates/dismiss":
            version = str(safe_body.get("version") or "").strip()
            try:
                norm_ver = dismiss_update_version(base_dir, version)
                return ({"ok": True, "dismissed_version": norm_ver}, HTTPStatus.OK)
            except UpdaterError as exc:
                return ({"ok": False, "error": _clean_text(exc)}, HTTPStatus.BAD_REQUEST)

        if path == "/api/v4/updates/apply":
            try:
                result = prepare_and_apply_update(base_dir)
                if append_log is not None:
                    append_log(
                        f"[UPDATE] Подготовлено обновление до v{result.get('version', '')}, "
                        "создана резервная копия данных. Выполняем перезапуск..."
                    )
                if schedule_shutdown is not None:
                    schedule_shutdown()
                return (
                    {
                        "ok": True,
                        "status": "applying",
                        "version": str(result.get("version") or ""),
                        "backup_dir": str(result.get("backup_dir") or ""),
                    },
                    HTTPStatus.OK,
                )
            except GitCheckoutBlockedError as exc:
                return (
                    {"ok": False, "reason": "git_repo", "error": _clean_text(exc)},
                    HTTPStatus.BAD_REQUEST,
                )
            except UpdaterError as exc:
                return ({"ok": False, "error": _clean_text(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                logger.exception("Непредвиденная ошибка POST /api/v4/updates/apply")
                return (
                    {"ok": False, "error": _clean_text(exc) or "Не удалось применить обновление"},
                    HTTPStatus.BAD_REQUEST,
                )

        return ({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)

    if path.startswith("/api/v4/keys-bundle/"):
        if not _is_loopback_client(client_ip):
            return (
                {"ok": False, "error": "Операции с файлами ключей доступны только локально (127.0.0.1)."},
                HTTPStatus.FORBIDDEN,
            )

        if path == "/api/v4/keys-bundle/export":
            try:
                passphrase = str(safe_body.get("passphrase") or "")
                include_llm_keys = _parse_bool_flag(safe_body.get("include_llm_keys"), default=True)
                include_telegram = _parse_bool_flag(safe_body.get("include_telegram"), default=False)
                include_app_settings = _parse_bool_flag(safe_body.get("include_app_settings"), default=False)

                result = export_bundle(
                    passphrase,
                    base_dir=base_dir,
                    include_llm_keys=include_llm_keys,
                    include_telegram=include_telegram,
                    include_app_settings=include_app_settings,
                )
                if append_log is not None:
                    prov_count = len(result["summary"].get("llm_providers") or [])
                    append_log(f"[KEYS] Сформирован зашифрованный файл ключей (провайдеров ИИ: {prov_count}).")
                return (
                    {
                        "ok": True,
                        "filename": result["filename"],
                        "content": result["content"],
                        "summary": result["summary"],
                    },
                    HTTPStatus.OK,
                )
            except KeysBundleError as exc:
                return ({"ok": False, "error": _clean_text(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception:
                logger.warning("Непредвиденная ошибка POST /api/v4/keys-bundle/export")
                return (
                    {"ok": False, "error": "Не удалось сформировать зашифрованный файл ключей"},
                    HTTPStatus.BAD_REQUEST,
                )

        if path == "/api/v4/keys-bundle/preview":
            try:
                content = str(safe_body.get("content") or "")
                passphrase = str(safe_body.get("passphrase") or "")
                summary = preview_bundle(content, passphrase)
                return ({"ok": True, "summary": summary}, HTTPStatus.OK)
            except KeysBundleError as exc:
                return ({"ok": False, "error": _clean_text(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception:
                logger.warning("Непредвиденная ошибка POST /api/v4/keys-bundle/preview")
                return ({"ok": False, "error": "Неверный пароль или файл повреждён"}, HTTPStatus.BAD_REQUEST)

        if path == "/api/v4/keys-bundle/import":
            try:
                content = str(safe_body.get("content") or "")
                passphrase = str(safe_body.get("passphrase") or "")
                apply_llm_keys = _parse_bool_flag(safe_body.get("apply_llm_keys"), default=True)
                apply_telegram = _parse_bool_flag(safe_body.get("apply_telegram"), default=False)
                apply_app_settings = _parse_bool_flag(safe_body.get("apply_app_settings"), default=False)

                applied_raw = import_bundle(
                    content,
                    passphrase,
                    base_dir=base_dir,
                    apply_llm_keys=apply_llm_keys,
                    apply_telegram=apply_telegram,
                    apply_app_settings=apply_app_settings,
                )
                applied = {
                    "llm_keys_count": int(applied_raw["llm_keys_count"]),
                    "providers": applied_raw["providers"],
                    "telegram_updated": bool(applied_raw["telegram_updated"]),
                    "settings_updated": bool(applied_raw["settings_updated"]),
                }
                if append_log is not None:
                    append_log(
                        "[KEYS] Загружены ключи из .otklik-keys "
                        f"(ключей ИИ: {applied['llm_keys_count']}, "
                        f"Telegram: {'да' if applied['telegram_updated'] else 'нет'}, "
                        f"настройки: {'да' if applied['settings_updated'] else 'нет'})."
                    )
                return ({"ok": True, "applied": applied}, HTTPStatus.OK)
            except KeysBundleError as exc:
                return ({"ok": False, "error": _clean_text(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception:
                logger.warning("Непредвиденная ошибка POST /api/v4/keys-bundle/import")
                return (
                    {"ok": False, "error": "Не удалось загрузить ключи из файла"},
                    HTTPStatus.BAD_REQUEST,
                )

        return ({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)

    raw_pid = str(safe_body.get("profile_id") or "").strip()
    req_pid = sanitize_profile_id(raw_pid) if raw_pid else None

    if path == "/api/v4/resume-recommendations":
        try:
            db_inst, _ = resolve_db_fn(base_dir)
            profile, router, _ = resolve_profile_router_fn(base_dir, req_pid, require_llm=False)
            target_pid = req_pid or profile.id
            vacancies = db_inst.list_vacancies_for_analytics(
                profile_id=target_pid,
                include_skipped=True,
                include_pending=False,
                desc_max_len=1600,
            )
            market_stats = compute_market_insights_safe(vacancies, profile)
            recs = generate_resume_recommendations_safe(market_stats, profile, router)
            if append_log is not None:
                append_log(f"[V4] Сформированы рекомендации по резюме для профиля «{profile.name}».")
            return (
                {
                    "ok": True,
                    "profile_id": target_pid,
                    "recommendations": recs,
                },
                HTTPStatus.OK,
            )
        except Exception as exc:
            logger.exception("Ошибка POST /api/v4/resume-recommendations")
            return ({"ok": False, "error": _clean_text(exc)}, HTTPStatus.BAD_REQUEST)

    if path == "/api/v4/interview-prep":
        raw_vid = safe_body.get("vacancy_id") if safe_body.get("vacancy_id") is not None else safe_body.get("id")
        try:
            vid = int(str(raw_vid).strip())
        except (TypeError, ValueError):
            return (
                {"ok": False, "error": "Поле vacancy_id обязательно и должно быть целым числом."},
                HTTPStatus.BAD_REQUEST,
            )
        if vid <= 0:
            return (
                {"ok": False, "error": "Поле vacancy_id должно быть положительным числом."},
                HTTPStatus.BAD_REQUEST,
            )

        force = bool(safe_body.get("force") is True or safe_body.get("regenerate") is True)

        try:
            db_inst, _ = resolve_db_fn(base_dir)
            if not force:
                cached_hit = db_inst.get_interview_prep_cache(vid)
                if cached_hit is not None:
                    prep_norm = _normalize_interview_prep_payload(cached_hit["prep"])
                    return (
                        {
                            "ok": True,
                            "vacancy_id": vid,
                            "cached": True,
                            "prep": prep_norm,
                        },
                        HTTPStatus.OK,
                    )

            flight_lock = _get_prep_lock(vid)
            with flight_lock:
                if not force:
                    cached_second = db_inst.get_interview_prep_cache(vid)
                    if cached_second is not None:
                        prep_norm = _normalize_interview_prep_payload(cached_second["prep"])
                        return (
                            {
                                "ok": True,
                                "vacancy_id": vid,
                                "cached": True,
                                "prep": prep_norm,
                            },
                            HTTPStatus.OK,
                        )

                vacancy = db_inst.get_vacancy_by_id(vid)
                if vacancy is None and isinstance(safe_body.get("vacancy"), dict):
                    vacancy = dict(safe_body["vacancy"])
                if vacancy is None:
                    return (
                        {"ok": False, "error": f"Вакансия #{vid} не найдена."},
                        HTTPStatus.NOT_FOUND,
                    )

                vac_pid = sanitize_profile_id(str(vacancy.get("profile_id") or "")) or req_pid
                profile, router, _ = resolve_profile_router_fn(base_dir, vac_pid, require_llm=False)
                prep_generated = generate_interview_prep_safe(vacancy, profile, router)
                saved_entry = db_inst.save_interview_prep_cache(
                    vid,
                    vac_pid or profile.id,
                    prep_generated,
                    updated_at=prep_generated.get("generated_at"),
                )
                if append_log is not None:
                    append_log(
                        f"[V4] Сгенерирована подготовка к собеседованию: "
                        f"{_clean_text(vacancy.get('title') or '')[:50]}"
                    )
                return (
                    {
                        "ok": True,
                        "vacancy_id": vid,
                        "cached": False,
                        "prep": saved_entry["prep"],
                    },
                    HTTPStatus.OK,
                )
        except Exception as exc:
            logger.exception("Ошибка POST /api/v4/interview-prep")
            return ({"ok": False, "error": _clean_text(exc)}, HTTPStatus.BAD_REQUEST)

    if path.startswith("/api/v4/resume-studio/"):
        studio_res = handle_v42_resume_post(
            raw_url_path,
            safe_body,
            base_dir=base_dir,
            resolve_db_fn=resolve_db_fn,
            resolve_profile_router_fn=resolve_profile_router_fn,
            append_log=append_log,
        )
        if studio_res is not None:
            return studio_res

    v42_post = handle_v42_filters_post(
        raw_url_path,
        safe_body,
        base_dir=base_dir,
        resolve_db_fn=resolve_db_fn,
        resolve_profile_router_fn=resolve_profile_router_fn,
        append_log=append_log,
    )
    if v42_post is not None:
        return v42_post

    return ({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)
