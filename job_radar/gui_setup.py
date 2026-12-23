"""Локальный GUI-мастер настройки и запуска на встроенном http.server (0 доп. зависимостей).

Открывает лёгкую плавную страницу в браузере на http://127.0.0.1:<свободный_порт>:
- автозагрузка и редактирование текущих .env, config.yaml и профиля;
- автоподстановка gemini-3.5-flash-lite, часового пояса и кнопка «Определить Chat ID сам»;
- загрузка резюме (.pdf/.md/.txt) с автозаполнением формы через AI;
- сохранение, тестовый прогон (dry-run) и боевой запуск с живым логом.
"""

from __future__ import annotations

import base64
import html
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests
import yaml
from dotenv import dotenv_values

from job_radar import __version__
from job_radar.config_schema import (
    LLM_PROVIDER_CATALOG,
    CandidateFactSheet,
    FilterConfig,
    LearningRuleConfig,
    ProfileConfig,
    RuntimeSettings,
    ScoringConfig,
    SkillTiers,
    SourcesConfig,
    default_api_key_env_for_provider,
    default_base_url_for_provider,
    default_model_for_provider,
    infer_provider_kind,
    load_runtime_settings,
    normalize_languages_map,
    sanitize_profile_id,
)
from job_radar.db import (
    VALID_LEARNING_SCOPES,
    VALID_USER_STATUSES,
    VacancyDB,
    extract_audit_verdict,
    passes_precheck,
)
from job_radar.llm.auditor import (
    audit_vacancy,
    generate_cover_letter_for_vacancy,
    generate_followup_for_vacancy,
)
from job_radar.llm.copilot import (
    _build_auto_applied_summary,
    _extract_forbidden_domains,
    _ground_and_clean_profile,
    analyze_resume_with_advice,
    extract_resume_bytes,
    normalize_resume_text,
    review_profile_with_ai,
)
from job_radar.llm.learner import (
    AUTO_REFLECTION_THRESHOLD,
    ingest_critique,
    learn_from_letter_diff,
    maybe_trigger_auto_reflection_async,
    run_auto_reflection,
)
from job_radar.llm.letter_guard import (
    detect_excluded_projects,
    detect_invalid_emails,
    detect_language_overclaims,
    detect_letter_placeholders,
)
from job_radar.llm.providers import short_llm_error_ru, test_llm_connection
from job_radar.llm.router import (
    LLMRouter,
    clear_dead_api_key,
    fetch_live_models,
    get_dead_api_key_info,
    mark_dead_api_key,
    pick_best_chat_model,
)
from job_radar.normalization import parse_published_at
from job_radar.pipeline import rescore_borderline_vacancies, run_pipeline
from job_radar.setup_wizard import (
    DEFAULT_GEMINI_MODEL,
    _extract_chat_from_updates,
    _tg_get,
    detect_local_tz_offset,
)
from job_radar.sources.tg_catalog import discover_channels_for_profile
from job_radar.v4_api import (
    enrich_vacancies_with_duplicates,
    handle_v4_get,
    handle_v4_post,
)
from job_radar.v42_filters_api import compute_source_health
from job_radar.v43_clipper_api import (
    CLIPPER_PORT_POOL,
    CLIPPER_ROUTES,
    DEFAULT_CLIPPER_PORT,
    get_clipper_cors_headers,
    handle_v43_clipper_options,
)

_SUBPROCESS_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0

PROVIDER_PRESETS: dict[str, tuple[str, str, str]] = {
    "Google Gemini (бесплатно)": ("gemini", "", DEFAULT_GEMINI_MODEL),
    "Mistral AI": ("openai_compatible", "https://api.mistral.ai/v1", "mistral-medium-latest"),
    "Groq": ("openai_compatible", "https://api.groq.com/openai/v1", "llama-3.1-8b-instant"),
    "OpenRouter": ("openai_compatible", "https://openrouter.ai/api/v1", "google/gemini-2.5-flash"),
    "OpenAI": ("openai_compatible", "https://api.openai.com/v1", "gpt-4o-mini"),
    "DeepSeek": ("openai_compatible", "https://api.deepseek.com/v1", "deepseek-chat"),
    "Ollama (локально)": ("openai_compatible", "http://localhost:11434/v1", "qwen2.5:7b"),
    "Свой OpenAI-compatible": ("openai_compatible", "", ""),
}

PROVIDER_MODELS: dict[str, list[str]] = {
    "Google Gemini (бесплатно)": [
        DEFAULT_GEMINI_MODEL,
    ],
    "Mistral AI": [
        "mistral-large-latest",
        "mistral-medium-latest",
        "mistral-small-latest",
        "open-mistral-nemo",
    ],
    "Groq": [
        "llama-3.1-8b-instant",
        "qwen/qwen3-32b",
    ],
    "OpenRouter": [
        "google/gemini-2.5-flash",
        "meta-llama/llama-3.3-70b-instruct:free",
        "deepseek/deepseek-chat-v3-0324:free",
    ],
    "OpenAI": [
        "gpt-4o-mini",
        "gpt-4.1-mini",
        "gpt-4o",
    ],
    "DeepSeek": [
        "deepseek-chat",
        "deepseek-reasoner",
    ],
    "Ollama (локально)": [
        "qwen2.5:7b",
        "llama3.1:8b",
        "gemma3:4b",
    ],
    "Свой OpenAI-compatible": [],
}

ALL_SOURCES: list[tuple[str, str]] = [
    ("hh", "hh.ru"),
    ("hh_kz", "hh.kz"),
    ("zarplata", "Зарплата.ру"),
    ("habr", "Хабр Карьера"),
    ("geekjob", "Geekjob"),
    ("getmatch", "Getmatch"),
    ("rabota", "Работа.ру"),
    ("telegram", "Telegram-каналы"),
    ("remotive", "Remotive (EN)"),
    ("remoteok", "RemoteOK (EN)"),
    ("arbeitnow", "Arbeitnow (EN)"),
    ("jobicy", "Jobicy (EN)"),
    ("weworkremotely", "WeWorkRemotely (EN)"),
]

DEFAULT_TG_CHANNELS = [
    "job_python",
    "bot_jobs",
    "remoteit",
    "remote_it",
    "careerspace",
    "normrabota",
    "finder_jobs",
    "remote_jobs_ru",
]

# Потокобезопасный реестр фоновых AI-задач (разбор резюме, настройка профиля, подбор TG-каналов)
_AI_TASKS: dict[str, dict[str, Any]] = {}
_AI_TASKS_LOCK = threading.Lock()
_AI_TASK_TTL_SEC = 1800.0
_AI_TASK_MAX_ITEMS = 120

_AI_SETUP_STEP_TEXTS: tuple[str, ...] = (
    "Читаю и очищаю текст резюме / текущих данных профиля.",
    "Нейросеть анализирует опыт, стек и ограничения (генерация профиля и фильтров).",
    "Проверяю факты на галлюцинации и собираю готовые улучшенные блоки резюме.",
    "Подбираю и проверяю живые Telegram-каналы под профессию.",
    "Сохраняю настройки и обновляю интерфейс.",
)

_TG_DISCOVERY_STEP_TEXTS: tuple[str, ...] = (
    "Анализирую профиль и подбираю кандидатов Telegram-каналов.",
    "Проверяю доступность и свежесть постов на t.me/s/...",
    "Сохраняю обновлённый список каналов.",
)


def _cleanup_old_ai_tasks_locked(now: float) -> None:
    """Очищает завершённые/устаревшие фоновые задачи (вызывается под _AI_TASKS_LOCK)."""
    expired = [
        tid
        for tid, task in _AI_TASKS.items()
        if (now - float(task.get("updated_at") or now)) > _AI_TASK_TTL_SEC
    ]
    for tid in expired:
        _AI_TASKS.pop(tid, None)
    if len(_AI_TASKS) > _AI_TASK_MAX_ITEMS:
        ordered = sorted(_AI_TASKS.items(), key=lambda kv: float(kv[1].get("updated_at") or 0.0))
        for tid, _ in ordered[: len(_AI_TASKS) - _AI_TASK_MAX_ITEMS]:
            _AI_TASKS.pop(tid, None)


def _create_ai_task(
    step_texts: tuple[str, ...] | list[str],
    initial_stage: str,
    initial_percent: int = 5,
) -> str:
    task_id = uuid.uuid4().hex
    now = time.monotonic()
    steps = [
        {"text": txt, "state": "active" if idx == 0 else "pending"}
        for idx, txt in enumerate(step_texts)
    ]
    with _AI_TASKS_LOCK:
        _cleanup_old_ai_tasks_locked(now)
        _AI_TASKS[task_id] = {
            "task_id": task_id,
            "status": "running",
            "percent": max(0, min(100, int(initial_percent))),
            "stage": initial_stage,
            "steps": steps,
            "result": None,
            "error": "",
            "created_at": now,
            "updated_at": now,
        }
    return task_id


def _update_ai_task(
    task_id: str,
    *,
    percent: int | None = None,
    stage: str | None = None,
    active_step: int | None = None,
    status: str | None = None,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    now = time.monotonic()
    with _AI_TASKS_LOCK:
        task = _AI_TASKS.get(task_id)
        if not task:
            return
        if percent is not None:
            task["percent"] = max(0, min(100, int(percent)))
        if stage is not None:
            task["stage"] = stage
        if active_step is not None:
            for idx, st_item in enumerate(task["steps"]):
                if idx < active_step:
                    st_item["state"] = "done"
                elif idx == active_step:
                    st_item["state"] = "active"
                else:
                    st_item["state"] = "pending"
        if status is not None:
            task["status"] = status
            if status == "done":
                task["percent"] = 100
                for st_item in task["steps"]:
                    st_item["state"] = "done"
        if result is not None:
            task["result"] = result
        if error is not None:
            task["error"] = error
        task["updated_at"] = now


def _get_ai_task(task_id: str) -> dict[str, Any] | None:
    with _AI_TASKS_LOCK:
        task = _AI_TASKS.get(task_id)
        if not task:
            return None
        return {
            "task_id": task["task_id"],
            "status": task["status"],
            "percent": task["percent"],
            "stage": task["stage"],
            "steps": [dict(s) for s in task["steps"]],
            "result": task["result"],
            "error": task["error"],
        }


def _clean_error_for_ui(exc: Exception | str) -> str:
    """Очищает текст ошибки для показа пользователю в GUI (убирает сырые dict/JSON от LLM SDK)."""
    raw = str(exc or "").strip()
    if not raw:
        return "Неизвестная ошибка."
    if raw.startswith("Не ответил ни один LLM:"):
        return raw
    if "{'error'" in raw or '{"error"' in raw or any(
        tok in raw for tok in ("UNAVAILABLE", "RESOURCE_EXHAUSTED", "API_KEY_INVALID", "NOT_FOUND", "does not exist")
    ):
        return short_llm_error_ru(raw)
    return raw


def _coerce_facts_dict(raw: Any) -> dict[str, list[str]]:
    """Приводит сырой словарь/модель facts к нормализованному JSON-словарю CandidateFactSheet."""
    if isinstance(raw, CandidateFactSheet):
        return raw.model_dump(mode="json")
    if isinstance(raw, dict):
        try:
            return CandidateFactSheet.model_validate(raw).model_dump(mode="json")
        except Exception:
            pass
    return CandidateFactSheet().model_dump(mode="json")


def _profile_from_gui_state(st: GuiFormState) -> ProfileConfig:
    tg_kw = st.tg_keywords or [q.lower() for q in (st.queries + st.fulltext_queries)]
    return ProfileConfig(
        id=sanitize_profile_id(st.profile_id) or "my_track",
        name=st.profile_name.strip() or "My Profile",
        enabled=bool(st.profile_enabled),
        language="en" if st.language == "en" else "ru",
        bio=st.bio.strip(),
        email=st.email.strip(),
        portfolio_url=st.portfolio_url.strip(),
        telegram_contact=st.telegram_contact.strip(),
        whatsapp_contact=st.whatsapp_contact.strip(),
        salary_expectation=st.salary_expectation.strip(),
        languages=normalize_languages_map(st.languages),
        excluded_projects_for_letters=list(st.excluded_projects_for_letters),
        non_target_roles=list(st.non_target_roles),
        learning_rules=[
            LearningRuleConfig.model_validate(r)
            for r in (st.learning_rules or [])
            if isinstance(r, dict) and str(r.get("rule_text") or "").strip()
        ],
        honesty_rules=st.honesty_rules.strip(),
        projects_bank=st.projects_bank.strip(),
        skill_tiers=SkillTiers.model_validate(_coerce_skill_tiers_dict(st.skill_tiers)),
        real_cases=st.real_cases.strip(),
        facts=CandidateFactSheet.model_validate(_coerce_facts_dict(st.facts)),
        must_have=list(st.must_have),
        nice_to_have=list(st.nice_to_have),
        deal_breakers=list(st.deal_breakers),
        custom_instructions=st.custom_instructions.strip(),
        search=FilterConfig(
            queries=list(st.queries) or ["Python разработчик"],
            fulltext_queries=list(st.fulltext_queries),
            tg_keywords=list(tg_kw),
            stop_words_title=list(st.stop_words_title),
            company_blacklist=list(st.company_blacklist),
            remote_only=bool(st.remote_only),
            allowed_office_cities=list(st.allowed_office_cities),
            min_salary=st.min_salary,
            salary_currency=(st.salary_currency or "RUB").upper(),
        ),
        scoring=ScoringConfig(
            min_score=max(0, min(100, int(st.min_score))),
            max_ai_per_run=max(1, int(st.max_ai_per_run)),
            strict_precheck=bool(st.strict_precheck),
        ),
        sources=SourcesConfig(
            enabled=dict(st.enabled_sources),
            telegram_channels=list(st.telegram_channels) or list(DEFAULT_TG_CHANNELS),
        ),
    )


def _merge_form_into_state(base_dir: Path, body: dict[str, Any]) -> tuple[GuiFormState, str | None]:
    """Собирает GuiFormState, накладывая переданные поля формы поверх текущего сохранённого состояния."""
    current = load_gui_state(base_dir)
    form_raw = body.get("form") if isinstance(body.get("form"), dict) else body
    merged_dict = asdict(current)
    for k, v in form_raw.items():
        if k in merged_dict and v is not None:
            merged_dict[k] = v
    if body.get("custom_instructions") is not None:
        merged_dict["custom_instructions"] = body.get("custom_instructions")
    if body.get("language") is not None:
        merged_dict["language"] = body.get("language")
    prev_pid = str(form_raw.get("previous_profile_id") or body.get("previous_profile_id") or current.profile_id or "").strip() or None
    return state_from_dict(merged_dict), prev_pid


def _load_irrelevant_examples_safe(base_dir: Path, profile_id: str | None = None) -> list[dict[str, Any]]:
    try:
        db_inst, _ = _resolve_db_and_output(base_dir)
        if profile_id:
            res = db_inst.get_feedback_examples(profile_id=profile_id, limit_negative=8).get("negative")
            if res:
                return list(res)
        return list(db_inst.get_feedback_examples(limit_negative=8).get("negative") or [])
    except Exception:
        return []


def _run_ai_setup_worker(
    task_id: str,
    base_dir: Path,
    body: dict[str, Any],
    append_log: Any,
) -> None:
    """Фоновый воркер единой AI-настройки (резюме или текущая форма -> фильтры -> улучшения -> TG-каналы -> сохранение)."""
    try:
        _update_ai_task(task_id, percent=10, stage=_AI_SETUP_STEP_TEXTS[0], active_step=0)
        st, prev_pid = _merge_form_into_state(base_dir, body)
        # Если переданы новые поля подключения / карточки LLM или config.yaml ещё не создан — сохраняем базовую конфигурацию,
        # чтобы LLMRouter гарантированно получил актуальные API-ключи, провайдеры и модели.
        has_any_llm_input = bool(
            st.api_key
            or any(
                str(p.get("api_key") or "").strip() or str(p.get("provider") or "") in ("ollama", "custom")
                for p in st.llm_providers
                if isinstance(p, dict)
            )
        )
        if has_any_llm_input or not (base_dir / "config.yaml").exists():
            save_gui_state(base_dir, st, previous_profile_id=prev_pid)

        filename = str(body.get("filename") or "").strip()
        content_b64 = str(body.get("content_b64") or "").strip()
        resume_text_direct = str(body.get("resume_text") or "").strip()
        has_resume = bool(content_b64 or resume_text_direct)

        resume_text = ""
        if content_b64:
            raw_bytes = base64.b64decode(content_b64)
            resume_text = extract_resume_bytes(filename or "resume.txt", raw_bytes)
        elif resume_text_direct:
            resume_text = normalize_resume_text(resume_text_direct)

        lang = "en" if str(body.get("language") or st.language or "ru").lower().startswith("en") else "ru"
        custom_instr = normalize_resume_text(
            str(body.get("custom_instructions") if body.get("custom_instructions") is not None else st.custom_instructions)
        )
        irrelevant_examples = _load_irrelevant_examples_safe(base_dir, st.profile_id)

        _update_ai_task(task_id, percent=35, stage=_AI_SETUP_STEP_TEXTS[1], active_step=1)
        settings = load_runtime_settings(config_path=base_dir / "config.yaml", base_dir=base_dir)
        router = LLMRouter.from_config(settings.config.llm)
        if not router.is_available:
            raise RuntimeError("Сначала введи API-ключ нейросети на вкладке 1.")

        if has_resume:
            append_log(f"[AI] Запущена полная AI-настройка по резюме {filename or 'текст'}...")

            def _copilot_progress(pct: int, stage_msg: str) -> None:
                step_idx = 2 if pct >= 60 else 1
                _update_ai_task(task_id, percent=pct, stage=stage_msg, active_step=step_idx)

            analysis = analyze_resume_with_advice(
                router,
                resume_text,
                language=lang,
                custom_instructions=custom_instr,
                irrelevant_examples=irrelevant_examples,
                progress_cb=_copilot_progress,
            )
            _update_ai_task(task_id, percent=65, stage=_AI_SETUP_STEP_TEXTS[2], active_step=2)
            profile = analysis.profile
            auto_applied = list(analysis.auto_applied)
            resume_rewrites = [rw.model_dump(mode="json") for rw in analysis.resume_rewrites]
            improved_resume_md = analysis.improved_resume_md
            resume_advice = list(analysis.resume_advice)
            suggested_edits = [e.model_dump(mode="json") for e in analysis.suggested_edits]
            mode_label = "resume"
        else:
            append_log("[AI] Запущена AI-настройка по текущей форме и ограничениям...")
            raw_profile = _profile_from_gui_state(st)
            if custom_instr:
                raw_profile = raw_profile.model_copy(update={"custom_instructions": custom_instr})
            form_payload: dict[str, Any] = {
                "profile_name": raw_profile.name,
                "language": lang,
                "bio": raw_profile.bio,
                "custom_instructions": raw_profile.custom_instructions,
                "queries": raw_profile.search.queries,
                "fulltext_queries": raw_profile.search.fulltext_queries,
                "stop_words_title": raw_profile.search.stop_words_title,
                "allowed_office_cities": raw_profile.search.allowed_office_cities,
                "min_salary": raw_profile.search.min_salary,
                "salary_currency": raw_profile.search.salary_currency,
                "remote_only": raw_profile.search.remote_only,
                "min_score": raw_profile.scoring.min_score,
            }
            review = review_profile_with_ai(
                router,
                form_payload,
                language=lang,
                irrelevant_examples=irrelevant_examples,
            )
            _update_ai_task(task_id, percent=65, stage=_AI_SETUP_STEP_TEXTS[2], active_step=2)
            if review.facts.is_populated():
                raw_profile = raw_profile.model_copy(update={"facts": review.facts})
            source_blob = "\n".join(
                [
                    raw_profile.bio,
                    ", ".join(raw_profile.search.queries),
                    ", ".join(raw_profile.search.fulltext_queries),
                ]
            )
            profile, cleaned_edits = _ground_and_clean_profile(
                raw_profile,
                source_blob,
                custom_instructions=raw_profile.custom_instructions,
                suggested_edits=review.suggested_edits,
            )
            forbidden = _extract_forbidden_domains(profile.custom_instructions)
            auto_applied = _build_auto_applied_summary(
                profile,
                forbidden_domains=forbidden,
                raw_profile=raw_profile,
            )
            resume_rewrites = [rw.model_dump(mode="json") for rw in review.resume_rewrites]
            improved_resume_md = review.improved_resume_md
            resume_advice = list(review.resume_advice)
            suggested_edits = [e.model_dump(mode="json") for e in cleaned_edits]
            mode_label = "profile"

        # Этап 4 (85%): автоподбор и живая проверка Telegram-каналов под профессию
        _update_ai_task(task_id, percent=85, stage=_AI_SETUP_STEP_TEXTS[3], active_step=3)
        verify_channels = bool(body.get("verify_channels", True))
        channels_info = discover_channels_for_profile(
            profile,
            router=router,
            existing_channels=st.telegram_channels,
            expand=False,
            verify=verify_channels,
        )
        discovered_channels: list[str] = list(channels_info.get("channels") or [])
        final_channels = discovered_channels if discovered_channels else list(st.telegram_channels)
        if discovered_channels:
            auto_applied.append(
                f"Подобраны {len(discovered_channels)} живых Telegram-каналов под «{profile.name}»"
            )

        # Этап 5 (100%): обновляем GuiFormState и автосохраняем на диск
        _update_ai_task(task_id, percent=96, stage=_AI_SETUP_STEP_TEXTS[4], active_step=4)
        merged_email = (profile.email or st.email.strip()) if has_resume else (st.email.strip() or profile.email)
        merged_portfolio = (
            (profile.portfolio_url or st.portfolio_url.strip()) if has_resume else (st.portfolio_url.strip() or profile.portfolio_url)
        )
        merged_tg = (
            (profile.telegram_contact or st.telegram_contact.strip()) if has_resume else (st.telegram_contact.strip() or profile.telegram_contact)
        )
        merged_wa = (
            (profile.whatsapp_contact or st.whatsapp_contact.strip()) if has_resume else (st.whatsapp_contact.strip() or profile.whatsapp_contact)
        )
        merged_langs = (
            (dict(profile.languages) if profile.languages else dict(st.languages))
            if has_resume
            else (dict(st.languages) if st.languages else dict(profile.languages))
        )
        updated_state = GuiFormState(
            provider_label=st.provider_label,
            api_key=st.api_key,
            model=st.model,
            base_url=st.base_url,
            llm_providers=[dict(item) for item in st.llm_providers],
            telegram_bot_token=st.telegram_bot_token,
            telegram_chat_id=st.telegram_chat_id,
            tz_offset_hours=st.tz_offset_hours,
            profile_id=profile.id,
            profile_name=profile.name,
            profile_enabled=bool(st.profile_enabled),
            language=profile.language,
            bio=profile.bio,
            email=merged_email,
            portfolio_url=merged_portfolio,
            telegram_contact=merged_tg,
            whatsapp_contact=merged_wa,
            salary_expectation=st.salary_expectation.strip() or profile.salary_expectation,
            languages=merged_langs,
            excluded_projects_for_letters=list(st.excluded_projects_for_letters),
            non_target_roles=list(st.non_target_roles),
            learning_rules=[dict(r) for r in (st.learning_rules or [])],
            honesty_rules=st.honesty_rules.strip() or profile.honesty_rules,
            projects_bank=st.projects_bank.strip() or profile.projects_bank,
            skill_tiers=_coerce_skill_tiers_dict(st.skill_tiers),
            real_cases=st.real_cases.strip() or profile.real_cases,
            facts=profile.facts.model_dump(mode="json"),
            must_have=list(profile.must_have),
            nice_to_have=list(profile.nice_to_have),
            deal_breakers=list(profile.deal_breakers),
            custom_instructions=profile.custom_instructions,
            queries=list(profile.search.queries),
            fulltext_queries=list(profile.search.fulltext_queries),
            tg_keywords=list(profile.search.tg_keywords),
            stop_words_title=list(profile.search.stop_words_title),
            company_blacklist=list(st.company_blacklist or profile.search.company_blacklist),
            remote_only=bool(profile.search.remote_only),
            allowed_office_cities=list(profile.search.allowed_office_cities),
            min_salary=profile.search.min_salary,
            salary_currency=profile.search.salary_currency,
            min_score=st.min_score,
            max_ai_per_run=st.max_ai_per_run,
            strict_precheck=bool(st.strict_precheck),
            enabled_sources=dict(st.enabled_sources),
            telegram_channels=final_channels,
        )
        _, _, prof_p = save_gui_state(base_dir, updated_state, previous_profile_id=prev_pid)
        saved_pid = prof_p.name.removesuffix(".local.yaml")
        updated_state.profile_id = saved_pid
        profile = profile.model_copy(
            update={
                "id": saved_pid,
                "email": updated_state.email,
                "portfolio_url": updated_state.portfolio_url,
                "telegram_contact": updated_state.telegram_contact,
                "whatsapp_contact": updated_state.whatsapp_contact,
                "salary_expectation": updated_state.salary_expectation,
                "languages": dict(updated_state.languages),
                "excluded_projects_for_letters": list(updated_state.excluded_projects_for_letters),
                "non_target_roles": list(updated_state.non_target_roles),
                "honesty_rules": updated_state.honesty_rules,
                "projects_bank": updated_state.projects_bank,
                "sources": profile.sources.model_copy(update={"telegram_channels": final_channels}),
            }
        )

        append_log(
            f"[AI] Профиль «{profile.name}» настроен и сохранён! "
            f"Готовых улучшений резюме: {len(resume_rewrites)}, "
            f"опциональных правок: {len(suggested_edits)}, TG-каналов: {len(final_channels)}."
        )
        _update_ai_task(
            task_id,
            percent=100,
            stage=_AI_SETUP_STEP_TEXTS[4],
            status="done",
            result={
                "mode": mode_label,
                "profile": profile.model_dump(mode="json"),
                "profiles": list_configured_profiles(base_dir),
                "state": asdict(updated_state),
                "auto_applied": auto_applied,
                "resume_rewrites": resume_rewrites,
                "improved_resume_md": improved_resume_md,
                "resume_advice": resume_advice,
                "suggested_edits": suggested_edits,
                "telegram_channels": final_channels,
                "channels_info": channels_info,
            },
        )
    except Exception as exc:
        clean_err = _clean_error_for_ui(exc)
        append_log(f"[ERR] Ошибка AI-настройки: {clean_err}")
        _update_ai_task(
            task_id,
            stage=f"Ошибка: {clean_err}",
            status="error",
            error=clean_err,
        )


def _run_tg_discovery_worker(
    task_id: str,
    base_dir: Path,
    body: dict[str, Any],
    append_log: Any,
) -> None:
    """Фоновый воркер подбора или расширения живых Telegram-каналов под текущий профиль."""
    try:
        expand = str(body.get("mode") or "match").strip().lower() == "expand"
        verify = bool(body.get("verify", True))
        _update_ai_task(task_id, percent=15, stage=_TG_DISCOVERY_STEP_TEXTS[0], active_step=0)

        st, prev_pid = _merge_form_into_state(base_dir, body)
        profile = _profile_from_gui_state(st)

        router: LLMRouter | None = None
        try:
            has_llm_key = bool(
                st.api_key
                or any(str(p.get("api_key") or "").strip() for p in st.llm_providers if isinstance(p, dict))
            )
            if has_llm_key or (base_dir / "config.yaml").exists():
                if has_llm_key:
                    save_gui_state(base_dir, st, previous_profile_id=prev_pid)
                settings = load_runtime_settings(config_path=base_dir / "config.yaml", base_dir=base_dir)
                cand_router = LLMRouter.from_config(settings.config.llm)
                if cand_router.is_available:
                    router = cand_router
        except Exception:
            router = None

        _update_ai_task(task_id, percent=25, stage=_TG_DISCOVERY_STEP_TEXTS[1], active_step=1)

        def _on_verify_progress(checked: int, total: int, username: str, ok: bool) -> None:
            pct = 25 + int((checked / max(1, total)) * 60)
            mark = "живой" if ok else "отсеян"
            _update_ai_task(
                task_id,
                percent=pct,
                stage=f"Проверяю t.me/s/ ({checked}/{total}): @{username} — {mark}",
                active_step=1,
            )

        discovery = discover_channels_for_profile(
            profile,
            router=router,
            existing_channels=st.telegram_channels,
            expand=expand,
            verify=verify,
            progress_cb=_on_verify_progress,
        )

        _update_ai_task(task_id, percent=92, stage=_TG_DISCOVERY_STEP_TEXTS[2], active_step=2)
        if expand:
            final_channels = list(discovery.get("all_channels") or st.telegram_channels)
        else:
            final_channels = list(discovery.get("channels") or []) or list(st.telegram_channels)

        st.telegram_channels = final_channels
        save_gui_state(base_dir, st, previous_profile_id=prev_pid)

        action_lbl = "Расширение" if expand else "Подбор"
        append_log(
            f"[TG] {action_lbl} каналов завершено: найдено живых {len(discovery.get('channels') or [])}, "
            f"отсеяно мёртвых/выдуманных {discovery.get('rejected_count', 0)}, итого в списке {len(final_channels)}."
        )
        _update_ai_task(
            task_id,
            percent=100,
            stage=_TG_DISCOVERY_STEP_TEXTS[2],
            status="done",
            result={
                **discovery,
                "telegram_channels": final_channels,
            },
        )
    except Exception as exc:
        clean_err = _clean_error_for_ui(exc)
        append_log(f"[ERR] Ошибка подбора Telegram-каналов: {clean_err}")
        _update_ai_task(
            task_id,
            stage=f"Ошибка: {clean_err}",
            status="error",
            error=clean_err,
        )


def _coerce_skill_tiers_dict(raw: Any) -> dict[str, list[str]]:
    if isinstance(raw, SkillTiers):
        return raw.model_dump(mode="json")
    if isinstance(raw, dict):
        return SkillTiers.model_validate(raw).model_dump(mode="json")
    return SkillTiers().model_dump(mode="json")


@dataclass
class GuiFormState:
    provider_label: str = "Google Gemini (бесплатно)"
    api_key: str = ""
    model: str = DEFAULT_GEMINI_MODEL
    base_url: str = ""
    llm_providers: list[dict[str, Any]] = field(default_factory=list)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    tz_offset_hours: int = field(default_factory=detect_local_tz_offset)

    profile_id: str = "my_track"
    profile_name: str = "Python / AI Automation"
    profile_enabled: bool = True
    language: str = "ru"
    bio: str = ""
    email: str = ""
    portfolio_url: str = ""
    telegram_contact: str = ""
    whatsapp_contact: str = ""
    salary_expectation: str = ""
    languages: dict[str, str] = field(default_factory=dict)
    excluded_projects_for_letters: list[str] = field(default_factory=list)
    non_target_roles: list[str] = field(default_factory=list)
    learning_rules: list[dict[str, Any]] = field(default_factory=list)
    honesty_rules: str = ""
    projects_bank: str = ""
    skill_tiers: dict[str, list[str]] = field(
        default_factory=lambda: SkillTiers().model_dump(mode="json")
    )
    real_cases: str = ""
    facts: dict[str, list[str]] = field(
        default_factory=lambda: CandidateFactSheet().model_dump(mode="json")
    )
    must_have: list[str] = field(default_factory=list)
    nice_to_have: list[str] = field(default_factory=list)
    deal_breakers: list[str] = field(default_factory=list)
    custom_instructions: str = ""
    queries: list[str] = field(default_factory=lambda: ["Python разработчик", "AI автоматизация", "Telegram бот"])
    fulltext_queries: list[str] = field(default_factory=lambda: ["Python парсинг", "Python автоматизация", "AI автоматизация"])
    tg_keywords: list[str] = field(default_factory=lambda: ["python", "ai", "llm", "telegram", "парсинг", "бот"])
    stop_words_title: list[str] = field(
        default_factory=lambda: ["senior", "head of", "1с", "java", "c++", "ios", "android"]
    )
    company_blacklist: list[str] = field(default_factory=list)
    remote_only: bool = True
    allowed_office_cities: list[str] = field(default_factory=list)
    min_salary: int | None = 80000
    salary_currency: str = "RUB"
    min_score: int = 60
    max_ai_per_run: int = 36
    strict_precheck: bool = True
    enabled_sources: dict[str, bool] = field(
        default_factory=lambda: {
            "hh": True,
            "hh_kz": False,
            "zarplata": True,
            "habr": True,
            "geekjob": True,
            "getmatch": True,
            "rabota": True,
            "telegram": True,
            "remotive": False,
            "remoteok": False,
            "arbeitnow": False,
            "jobicy": False,
            "weworkremotely": False,
        }
    )
    telegram_channels: list[str] = field(default_factory=lambda: list(DEFAULT_TG_CHANNELS))
    gender_mode: str = "auto"
    target_market: str = "ru"
    target_language: str = "ru"
    profession_domain: str = "general"
    notify_desktop: bool = True
    notify_telegram: bool = False
    notify_sound: bool = False


def _to_str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if isinstance(val, str):
        return [x.strip() for x in val.replace("\n", ",").split(",") if x.strip()]
    return []


def _parse_bool(val: Any, default: bool = True) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    low = str(val).strip().lower()
    if low in ("false", "0", "no", "off", ""):
        return False
    if low in ("true", "1", "yes", "on"):
        return True
    return default


def _is_masked_secret(val: str) -> bool:
    s = (val or "").strip()
    if not s:
        return False
    return "•" in s or set(s) == {"*"}


def _provider_label_for_kind(kind: str) -> str:
    norm = infer_provider_kind(kind)
    return str(LLM_PROVIDER_CATALOG[norm]["label"])


def _guess_provider_label(provider: str, base_url: str) -> str:
    return _provider_label_for_kind(infer_provider_kind(provider, base_url))


def _known_default_env_to_provider() -> dict[str, str]:
    return {
        str(meta["default_api_key_env"]): key
        for key, meta in LLM_PROVIDER_CATALOG.items()
    }


def _normalize_llm_providers(
    raw_list: Any,
    *,
    fallback_label: str = "Google Gemini (бесплатно)",
    fallback_key: str = "",
    fallback_model: str = DEFAULT_GEMINI_MODEL,
    fallback_base_url: str = "",
) -> list[dict[str, Any]]:
    """Нормализует список карточек LLM (или собирает primary из legacy-полей) с уникальными id и api_key_env."""
    items: list[dict[str, Any]] = []
    if isinstance(raw_list, list):
        for raw in raw_list:
            if isinstance(raw, dict):
                items.append(dict(raw))

    if not items:
        prov_type, preset_url, preset_model = PROVIDER_PRESETS.get(
            fallback_label, ("openai_compatible", "", "")
        )
        kind = infer_provider_kind(fallback_label if fallback_label else prov_type, fallback_base_url or preset_url)
        items.append(
            {
                "id": "primary",
                "provider": kind,
                "model": (fallback_model or "").strip() or preset_model or default_model_for_provider(kind),
                "api_key_env": default_api_key_env_for_provider(kind),
                "api_key": (fallback_key or "").strip(),
                "base_url": "" if kind == "gemini" else ((fallback_base_url or "").strip() or preset_url or default_base_url_for_provider(kind)),
                "enabled": True,
            }
        )

    default_env_owner = _known_default_env_to_provider()
    used_envs: set[str] = set()
    normalized: list[dict[str, Any]] = []

    for idx, raw in enumerate(items):
        raw_prov = str(raw.get("provider") or raw.get("provider_label") or "gemini").strip()
        raw_url = str(raw.get("base_url") or "").strip()
        kind = infer_provider_kind(raw_prov, raw_url)
        base_url = "" if kind == "gemini" else (raw_url or default_base_url_for_provider(kind))
        model = str(raw.get("model") or "").strip() or default_model_for_provider(kind)
        entry_id = "primary" if idx == 0 else f"backup_{idx}"

        cand_env = re.sub(r"[^A-Za-z0-9_]+", "_", str(raw.get("api_key_env") or "").strip()).upper().strip("_")
        # Если env-переменная принадлежала другому провайдеру (например GEMINI_API_KEY после смены на groq) — сбрасываем
        if cand_env:
            base_cand = re.sub(r"_\d+$", "", cand_env)
            owner = default_env_owner.get(base_cand)
            if owner and owner != kind:
                cand_env = ""

        if not cand_env or cand_env in used_envs:
            base_env = default_api_key_env_for_provider(kind)
            cand_env = base_env
            suffix = 2
            while cand_env in used_envs:
                cand_env = f"{base_env}_{suffix}"
                suffix += 1
        used_envs.add(cand_env)

        normalized.append(
            {
                "id": entry_id,
                "provider": kind,
                "model": model,
                "api_key_env": cand_env,
                "api_key": str(raw.get("api_key") or "").strip(),
                "base_url": base_url,
                "enabled": _parse_bool(raw.get("enabled"), True),
            }
        )
    return normalized


def _resolve_api_key_from_request(base_dir: Path, body: dict[str, Any], kind: str) -> str:
    """Извлекает API-ключ из тела запроса или подставляет сохранённый ключ из .env по api_key_env."""
    api_key = str(body.get("api_key") or "").strip()
    api_key_env = str(body.get("api_key_env") or "").strip()
    if api_key and not _is_masked_secret(api_key):
        return api_key

    env_vals: dict[str, str] = {}
    env_path = base_dir / ".env"
    if env_path.exists():
        for k, v in dotenv_values(env_path).items():
            if v is not None:
                env_vals[k] = str(v).strip()
    if api_key_env:
        resolved = env_vals.get(api_key_env, "") or os.getenv(api_key_env, "").strip()
        if resolved:
            return resolved
    return _resolve_saved_env_key(
        env_vals,
        kind,
        api_key_env or default_api_key_env_for_provider(kind),
        True,
    )


def _resolve_saved_env_key(env_vals: dict[str, str], kind: str, api_key_env: str, is_primary: bool) -> str:
    """Читает сохранённый API-ключ из .env-словаря с учётом legacy-переменных для primary."""
    if api_key_env:
        val = str(env_vals.get(api_key_env) or "").strip()
        if val:
            return val
        default_env = default_api_key_env_for_provider(kind)
        if api_key_env != default_env or not is_primary:
            return ""
    if kind == "gemini":
        return str(env_vals.get("GEMINI_API_KEY") or env_vals.get("LLM_API_KEY") or "").strip()
    if kind == "openai":
        return str(env_vals.get("OPENAI_API_KEY") or env_vals.get("LLM_API_KEY") or "").strip()
    return str(env_vals.get(default_api_key_env_for_provider(kind)) or env_vals.get("LLM_API_KEY") or "").strip()


def _collect_dead_provider_statuses(base_dir: Path, st: GuiFormState) -> dict[str, dict[str, str]]:
    """Собирает актуальные статусы мёртвых API-ключей (401/402) для отображения во вкладке «Ключи»."""
    out: dict[str, dict[str, str]] = {}
    for card in st.llm_providers or []:
        if not isinstance(card, dict):
            continue
        kind = infer_provider_kind(str(card.get("provider") or "gemini"), str(card.get("base_url") or ""))
        resolved_key = _resolve_api_key_from_request(base_dir, card, kind)
        if not resolved_key:
            continue
        info = get_dead_api_key_info(kind, resolved_key, base_url=str(card.get("base_url") or ""))
        if info is not None:
            out[kind] = info
            cid = str(card.get("id") or "").strip()
            if cid:
                out[cid] = info
    return out


def _apply_profile_to_state(state: GuiFormState, p: ProfileConfig) -> None:
    state.profile_id = p.id
    state.profile_name = p.name
    state.profile_enabled = bool(p.enabled)
    state.language = p.language
    state.bio = p.bio
    state.email = p.email
    state.portfolio_url = p.portfolio_url
    state.telegram_contact = p.telegram_contact
    state.whatsapp_contact = p.whatsapp_contact
    state.salary_expectation = p.salary_expectation
    state.languages = dict(p.languages or {})
    state.excluded_projects_for_letters = list(p.excluded_projects_for_letters or [])
    state.non_target_roles = list(p.non_target_roles or [])
    state.learning_rules = [r.model_dump(mode="json") for r in (p.learning_rules or [])]
    state.honesty_rules = p.honesty_rules
    state.projects_bank = p.projects_bank
    state.skill_tiers = p.skill_tiers.model_dump(mode="json")
    state.real_cases = p.real_cases
    state.facts = p.facts.model_dump(mode="json")
    state.must_have = list(p.must_have)
    state.nice_to_have = list(p.nice_to_have)
    state.deal_breakers = list(p.deal_breakers)
    state.custom_instructions = p.custom_instructions
    state.queries = list(p.search.queries)
    state.fulltext_queries = list(p.search.fulltext_queries)
    state.tg_keywords = list(p.search.tg_keywords)
    state.stop_words_title = list(p.search.stop_words_title)
    state.company_blacklist = list(p.search.company_blacklist)
    state.remote_only = p.search.remote_only
    state.allowed_office_cities = list(p.search.allowed_office_cities)
    state.min_salary = p.search.min_salary
    state.salary_currency = p.search.salary_currency
    state.min_score = p.scoring.min_score
    state.max_ai_per_run = p.scoring.max_ai_per_run
    state.strict_precheck = bool(p.scoring.strict_precheck)
    state.enabled_sources = {k: bool(p.sources.enabled.get(k, False)) for k, _ in ALL_SOURCES}
    if p.sources.telegram_channels:
        state.telegram_channels = list(p.sources.telegram_channels)
    state.gender_mode = str(getattr(p, "gender_mode", "auto") or "auto")
    state.target_market = str(getattr(p, "target_market", "ru") or "ru")
    state.target_language = str(getattr(p, "target_language", p.language) or p.language or "ru")
    state.language = "en" if state.target_language == "en" else "ru"
    state.profession_domain = str(getattr(p, "profession_domain", "general") or "general")
    state.notify_desktop = bool(getattr(p, "notify_desktop", True))
    state.notify_telegram = bool(getattr(p, "notify_telegram", False))
    state.notify_sound = bool(getattr(p, "notify_sound", False))


def list_configured_profiles(base_dir: Path) -> list[dict[str, Any]]:
    """Возвращает список всех зарегистрированных профилей из config.yaml (с фолбэком на GuiFormState)."""
    cfg_path = base_dir / "config.yaml"
    env_path = base_dir / ".env"
    if cfg_path.exists():
        try:
            settings = load_runtime_settings(config_path=cfg_path, base_dir=base_dir, env_file=env_path)
            return [
                {
                    "id": p.id,
                    "name": p.name,
                    "enabled": bool(p.enabled),
                    "email": p.email,
                    "portfolio_url": p.portfolio_url,
                    "telegram_contact": p.telegram_contact,
                    "whatsapp_contact": p.whatsapp_contact,
                    "salary_expectation": p.salary_expectation,
                    "languages": dict(p.languages or {}),
                    "excluded_projects_for_letters": list(p.excluded_projects_for_letters or []),
                    "non_target_roles": list(p.non_target_roles or []),
                    "honesty_rules": p.honesty_rules,
                    "projects_bank": p.projects_bank,
                    "min_score": p.scoring.min_score,
                }
                for p in settings.config.profiles
            ]
        except Exception:
            pass
    st = GuiFormState()
    return [
        {
            "id": st.profile_id,
            "name": st.profile_name,
            "enabled": st.profile_enabled,
            "portfolio_url": st.portfolio_url,
            "telegram_contact": st.telegram_contact,
            "salary_expectation": st.salary_expectation,
            "honesty_rules": st.honesty_rules,
            "projects_bank": st.projects_bank,
            "min_score": st.min_score,
        }
    ]


def _normalize_source_bucket(raw_source: str) -> str:
    """Приводит имя источника (включая tg:@channel) к ключу из ALL_SOURCES."""
    low = str(raw_source or "").strip().lower()
    if low.startswith("tg:") or low.startswith("telegram:"):
        return "telegram"
    return low


def get_source_health_report(base_dir: Path, profile_id: str | None = None) -> list[dict[str, Any]]:
    """Формирует сводку здоровья и реальной воронки источников для локального веб-интерфейса."""
    st = load_gui_state(base_dir, profile_id=profile_id)
    pid = st.profile_id
    min_score = max(0, int(st.min_score or 65))
    db_inst, _ = _resolve_db_and_output(base_dir)
    by_src: dict[str, dict[str, Any]] = {}
    funnel_by_src: dict[str, dict[str, int]] = {}
    try:
        with db_inst._connect() as conn:
            rows = conn.execute(
                """
                SELECT source,
                       COUNT(*) AS runs,
                       SUM(fetched_count) AS total_fetched,
                       SUM(error_count) AS total_errors,
                       MAX(id) AS last_id
                FROM source_runs
                WHERE profile_id = ?
                GROUP BY source
                """,
                (pid,),
            ).fetchall()
            for r in rows:
                last_row = conn.execute(
                    "SELECT fetched_count, last_error, created_at FROM source_runs WHERE id = ?",
                    (int(r["last_id"]),),
                ).fetchone()
                src_key = _normalize_source_bucket(str(r["source"]))
                by_src[src_key] = {
                    "runs": int(r["runs"] or 0),
                    "total_fetched": int(r["total_fetched"] or 0),
                    "total_errors": int(r["total_errors"] or 0),
                    "last_fetched": int(last_row["fetched_count"] or 0) if last_row else 0,
                    "last_error": str(last_row["last_error"] or "") if last_row else "",
                    "last_run": str(last_row["created_at"] or "") if last_row else "",
                }

            vac_rows = conn.execute(
                """
                SELECT source,
                       COUNT(*) AS collected,
                       SUM(
                           CASE
                               WHEN status NOT IN ('skipped', 'pending')
                                    AND COALESCE(user_status, 'new') != 'irrelevant'
                                    AND score >= ?
                                    AND py_audit_verdict(deep_audit_json) != 'high_risk'
                               THEN 1 ELSE 0
                           END
                       ) AS matched,
                       SUM(
                           CASE
                               WHEN user_status IN ('applied', 'interview', 'offer', 'rejected')
                               THEN 1 ELSE 0
                           END
                       ) AS applied
                FROM vacancies
                WHERE profile_id = ?
                GROUP BY source
                """,
                (min_score, pid),
            ).fetchall()
            for vr in vac_rows:
                bucket = _normalize_source_bucket(str(vr["source"]))
                entry = funnel_by_src.setdefault(bucket, {"collected": 0, "matched": 0, "applied": 0})
                entry["collected"] += int(vr["collected"] or 0)
                entry["matched"] += int(vr["matched"] or 0)
                entry["applied"] += int(vr["applied"] or 0)
    except Exception:
        pass

    report: list[dict[str, Any]] = []
    for key, label in ALL_SOURCES:
        info = by_src.get(key, {})
        fn = funnel_by_src.get(key, {})
        enabled_flag = bool(st.enabled_sources.get(key, False))
        collected_cnt = int(fn.get("collected") or 0)
        matched_cnt = int(fn.get("matched") or 0)
        last_err_str = str(info.get("last_error") or "")
        health_meta = compute_source_health(
            collected=collected_cnt,
            matched=matched_cnt,
            enabled=enabled_flag,
            last_error=last_err_str,
        )
        report.append(
            {
                "source": key,
                "label": label,
                "enabled": enabled_flag,
                "runs": int(info.get("runs") or 0),
                "total_fetched": int(info.get("total_fetched") or 0),
                "total_errors": int(info.get("total_errors") or 0),
                "last_fetched": int(info.get("last_fetched") or 0),
                "last_error": last_err_str,
                "last_run": str(info.get("last_run") or ""),
                "collected": collected_cnt,
                "matched": matched_cnt,
                "applied": int(fn.get("applied") or 0),
                **health_meta,
            }
        )
    return report


def load_gui_state(base_dir: Path, profile_id: str | None = None) -> GuiFormState:
    """Загружает текущие .env и config.yaml/профиль в GuiFormState (с поддержкой выбора профиля)."""
    state = GuiFormState()
    env_path = base_dir / ".env"
    env_vals: dict[str, str] = {}
    if env_path.exists():
        raw_env = dotenv_values(env_path)
        env_vals = {k: str(v).strip() for k, v in raw_env.items() if v is not None}

    prov = env_vals.get("LLM_PROVIDER", "gemini").lower()
    base_url = env_vals.get("LLM_BASE_URL", "")
    state.provider_label = _guess_provider_label(prov, base_url)
    state.base_url = base_url
    if prov == "gemini":
        state.api_key = env_vals.get("GEMINI_API_KEY") or env_vals.get("LLM_API_KEY", "")
        state.model = env_vals.get("GEMINI_MODEL") or env_vals.get("LLM_MODEL") or DEFAULT_GEMINI_MODEL
    else:
        kind = infer_provider_kind(prov, base_url)
        state.api_key = _resolve_saved_env_key(env_vals, kind, default_api_key_env_for_provider(kind), True)
        _, _, preset_model = PROVIDER_PRESETS.get(state.provider_label, ("openai_compatible", "", ""))
        state.model = env_vals.get("LLM_MODEL") or preset_model

    state.telegram_bot_token = env_vals.get("TELEGRAM_BOT_TOKEN", "")
    state.telegram_chat_id = env_vals.get("TELEGRAM_CHAT_ID", "")
    if env_vals.get("TZ_OFFSET_HOURS", "").lstrip("+-").isdigit():
        state.tz_offset_hours = int(env_vals["TZ_OFFSET_HOURS"])

    loaded_llm_cards: list[dict[str, Any]] = []
    cfg_path = base_dir / "config.yaml"
    if cfg_path.exists():
        try:
            settings = load_runtime_settings(config_path=cfg_path, base_dir=base_dir, env_file=env_path)
            for idx, entry in enumerate(settings.config.llm.resolved_providers()):
                loaded_llm_cards.append(
                    {
                        "id": entry.id,
                        "provider": entry.provider,
                        "model": entry.model,
                        "api_key_env": entry.api_key_env,
                        "api_key": _resolve_saved_env_key(env_vals, entry.provider, entry.api_key_env, idx == 0),
                        "base_url": entry.base_url,
                        "enabled": bool(entry.enabled),
                    }
                )
            if settings.config.profiles:
                req_pid = sanitize_profile_id(profile_id or "") or sanitize_profile_id(settings.config.active_profile_id or "")
                chosen = next((prof for prof in settings.config.profiles if prof.id == req_pid), None) if req_pid else None
                if chosen is None:
                    chosen = next((prof for prof in settings.config.profiles if prof.enabled), settings.config.profiles[0])
                _apply_profile_to_state(state, chosen)
                prof_fields_set = getattr(chosen, "model_fields_set", set())
                cfg_fields_set = getattr(settings.config, "model_fields_set", set())
                for attr_name in (
                    "gender_mode",
                    "target_market",
                    "target_language",
                    "profession_domain",
                    "notify_desktop",
                    "notify_telegram",
                    "notify_sound",
                ):
                    if attr_name not in prof_fields_set and attr_name in cfg_fields_set:
                        setattr(state, attr_name, getattr(settings.config, attr_name))
                if "notify_telegram" not in prof_fields_set and "notify_telegram" not in cfg_fields_set:
                    state.notify_telegram = bool(state.telegram_bot_token and state.telegram_chat_id)
                state.language = "en" if state.target_language == "en" else "ru"
        except Exception:
            pass

    state.llm_providers = _normalize_llm_providers(
        loaded_llm_cards,
        fallback_label=state.provider_label,
        fallback_key=state.api_key,
        fallback_model=state.model,
        fallback_base_url=state.base_url,
    )
    first_card = state.llm_providers[0]
    state.provider_label = _provider_label_for_kind(first_card["provider"])
    state.api_key = first_card["api_key"]
    state.model = first_card["model"]
    state.base_url = first_card["base_url"]

    return state


def state_from_dict(data: dict[str, Any]) -> GuiFormState:
    min_sal_raw = data.get("min_salary")
    min_sal: int | None = None
    if min_sal_raw is not None and str(min_sal_raw).strip().isdigit():
        min_sal = int(str(min_sal_raw).strip())

    tz_raw = str(data.get("tz_offset_hours", detect_local_tz_offset())).strip()
    tz_val = int(tz_raw) if tz_raw.lstrip("+-").isdigit() else detect_local_tz_offset()

    min_sc_raw = str(data.get("min_score", 60)).strip()
    max_ai_raw = str(data.get("max_ai_per_run", 36)).strip()

    enabled_in = data.get("enabled_sources") or {}
    enabled_clean = {k: bool(enabled_in.get(k, False)) for k, _ in ALL_SOURCES}

    raw_label = str(data.get("provider_label") or "Google Gemini (бесплатно)")
    raw_key = str(data.get("api_key") or "").strip()
    raw_model = str(data.get("model") or DEFAULT_GEMINI_MODEL).strip()
    raw_url = str(data.get("base_url") or "").strip()

    norm_cards = _normalize_llm_providers(
        data.get("llm_providers"),
        fallback_label=raw_label,
        fallback_key=raw_key,
        fallback_model=raw_model,
        fallback_base_url=raw_url,
    )
    first = norm_cards[0]

    raw_gm = str(data.get("gender_mode") or "auto").strip().lower()
    gender_mode = raw_gm if raw_gm in ("auto", "female", "male", "neutral") else "auto"

    raw_tm = str(data.get("target_market") or "ru").strip().lower()
    target_market = raw_tm if raw_tm in ("ru", "cis", "global_en") else "ru"

    raw_tl = str(
        data.get("target_language")
        or data.get("language")
        or ("en" if target_market == "global_en" else "ru")
    ).strip().lower()
    target_language = "en" if raw_tl == "en" else "ru"

    raw_pd = str(data.get("profession_domain") or "general").strip().lower()
    profession_domain = raw_pd if raw_pd in ("general", "it", "business_ved", "creative") else "general"

    tg_tok_clean = str(data.get("telegram_bot_token") or "").strip()
    tg_chat_clean = str(data.get("telegram_chat_id") or "").strip()
    notify_desktop = _parse_bool(data.get("notify_desktop"), True)
    notify_telegram = _parse_bool(data.get("notify_telegram"), bool(tg_tok_clean and tg_chat_clean))
    notify_sound = _parse_bool(data.get("notify_sound"), False)

    return GuiFormState(
        provider_label=_provider_label_for_kind(first["provider"]),
        api_key=first["api_key"],
        model=first["model"],
        base_url=first["base_url"],
        llm_providers=norm_cards,
        telegram_bot_token=tg_tok_clean,
        telegram_chat_id=tg_chat_clean,
        tz_offset_hours=tz_val,
        profile_id=str(data.get("profile_id") or "my_track").strip(),
        profile_name=str(data.get("profile_name") or "My Profile").strip(),
        profile_enabled=_parse_bool(data.get("profile_enabled"), True),
        language=target_language,
        bio=str(data.get("bio") or "").strip(),
        email=str(data.get("email") or "").strip(),
        portfolio_url=str(data.get("portfolio_url") or "").strip(),
        telegram_contact=str(data.get("telegram_contact") or "").strip(),
        whatsapp_contact=str(data.get("whatsapp_contact") or "").strip(),
        salary_expectation=str(data.get("salary_expectation") or "").strip(),
        languages=normalize_languages_map(data.get("languages")),
        excluded_projects_for_letters=_to_str_list(data.get("excluded_projects_for_letters")),
        non_target_roles=[
            ln.strip(" -•*\t")
            for ln in (
                data.get("non_target_roles")
                if isinstance(data.get("non_target_roles"), list)
                else str(data.get("non_target_roles") or "").splitlines()
            )
            if str(ln or "").strip(" -•*\t")
        ],
        learning_rules=[
            dict(r)
            for r in (data.get("learning_rules") or [])
            if isinstance(r, dict) and str(r.get("rule_text") or "").strip()
        ],
        honesty_rules=str(data.get("honesty_rules") or "").strip(),
        projects_bank=str(data.get("projects_bank") or "").strip(),
        skill_tiers=_coerce_skill_tiers_dict(data.get("skill_tiers")),
        real_cases=str(data.get("real_cases") or "").strip(),
        facts=_coerce_facts_dict(data.get("facts")),
        must_have=_to_str_list(data.get("must_have")),
        nice_to_have=_to_str_list(data.get("nice_to_have")),
        deal_breakers=_to_str_list(data.get("deal_breakers")),
        custom_instructions=str(data.get("custom_instructions") or "").strip(),
        queries=_to_str_list(data.get("queries")),
        fulltext_queries=_to_str_list(data.get("fulltext_queries")),
        tg_keywords=_to_str_list(data.get("tg_keywords")),
        stop_words_title=_to_str_list(data.get("stop_words_title")),
        company_blacklist=_to_str_list(data.get("company_blacklist") or data.get("exclude_companies")),
        remote_only=bool(data.get("remote_only", True)),
        allowed_office_cities=_to_str_list(data.get("allowed_office_cities")),
        min_salary=min_sal,
        salary_currency=str(data.get("salary_currency") or "RUB").strip().upper(),
        min_score=int(min_sc_raw) if min_sc_raw.isdigit() else 60,
        max_ai_per_run=int(max_ai_raw) if max_ai_raw.isdigit() else 36,
        strict_precheck=_parse_bool(data.get("strict_precheck"), True),
        enabled_sources=enabled_clean,
        telegram_channels=_to_str_list(data.get("telegram_channels")) or list(DEFAULT_TG_CHANNELS),
        gender_mode=gender_mode,
        target_market=target_market,
        target_language=target_language,
        profession_domain=profession_domain,
        notify_desktop=notify_desktop,
        notify_telegram=notify_telegram,
        notify_sound=notify_sound,
    )


def _cleanup_stale_local_profiles(
    profiles_dir: Path,
    registered_paths: list[Path],
    replaced_paths: list[Path],
) -> None:
    """Удаляет переименованные файлы и деактивирует бесхозные .local.yaml, не зарегистрированные в config.yaml."""
    reg_resolved = {p.resolve() for p in registered_paths}
    profiles_root = profiles_dir.resolve()

    for old_path in replaced_paths:
        try:
            old_resolved = old_path.resolve()
            if old_resolved in reg_resolved:
                continue
            if old_resolved.parent == profiles_root and old_resolved.name.endswith(".local.yaml") and old_resolved.exists():
                old_resolved.unlink()
        except OSError:
            continue

    # Деактивируем только незарегистрированные «сиротские» файлы .local.yaml
    for candidate in profiles_dir.glob("*.local.yaml"):
        try:
            if candidate.resolve() in reg_resolved:
                continue
            raw = yaml.safe_load(candidate.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("enabled", True):
                raw["enabled"] = False
                candidate.write_text(
                    yaml.safe_dump(raw, allow_unicode=True, sort_keys=False, width=110),
                    encoding="utf-8",
                )
        except Exception:
            continue


def save_gui_state(
    base_dir: Path,
    state: GuiFormState,
    *,
    previous_profile_id: str | None = None,
    is_new_profile: bool = False,
) -> tuple[Path, Path, Path]:
    """Сохраняет .env, профиль profiles/<id>.local.yaml и мультипрофильный config.yaml + синхронизирует БД."""
    llm_entries = _normalize_llm_providers(
        state.llm_providers,
        fallback_label=state.provider_label,
        fallback_key=state.api_key,
        fallback_model=state.model,
        fallback_base_url=state.base_url,
    )
    state.llm_providers = llm_entries
    primary_entry = next((e for e in llm_entries if e["enabled"]), llm_entries[0])
    prov_type = "gemini" if primary_entry["provider"] == "gemini" else "openai_compatible"
    model = primary_entry["model"] or default_model_for_provider(primary_entry["provider"]) or DEFAULT_GEMINI_MODEL

    env_map: dict[str, str] = {}
    env_path = base_dir / ".env"
    if env_path.exists():
        for k, v in dotenv_values(env_path).items():
            if v is not None:
                env_map[k] = str(v)

    # Сохраняем ключ каждой карточки в её уникальную переменную окружения
    for entry in llm_entries:
        env_name = entry["api_key_env"]
        key_val = entry["api_key"].strip()
        if not _is_masked_secret(key_val):
            env_map[env_name] = key_val
        elif env_name in env_map:
            entry["api_key"] = env_map[env_name]

    # Обратная совместимость со старыми плоскими ключами .env (от основного провайдера)
    primary_key_val = env_map.get(primary_entry["api_key_env"], primary_entry["api_key"].strip())
    env_map["LLM_PROVIDER"] = prov_type
    if prov_type == "gemini":
        env_map["GEMINI_API_KEY"] = primary_key_val
        env_map["GEMINI_MODEL"] = model
        env_map["LLM_MODEL"] = model
        env_map["LLM_BASE_URL"] = ""
    else:
        env_map["LLM_API_KEY"] = primary_key_val
        env_map["LLM_MODEL"] = model
        env_map["LLM_BASE_URL"] = primary_entry["base_url"].strip()

    env_map["TELEGRAM_BOT_TOKEN"] = state.telegram_bot_token.strip()
    env_map["TELEGRAM_CHAT_ID"] = state.telegram_chat_id.strip()
    env_map["TZ_OFFSET_HOURS"] = str(int(state.tz_offset_hours))

    env_path.write_text("\n".join(f"{k}={v}" for k, v in env_map.items()) + "\n", encoding="utf-8")
    for k, v in env_map.items():
        os.environ[k] = v

    tg_kw = state.tg_keywords or [q.lower() for q in (state.queries + state.fulltext_queries)]
    pid_clean = sanitize_profile_id(state.profile_id) or "my_track"
    existing_yaml_rules: list[LearningRuleConfig] = []
    existing_yaml_blacklist: list[str] = []
    if not is_new_profile:
        cand_existing = base_dir / "profiles" / f"{pid_clean}.local.yaml"
        if cand_existing.exists():
            try:
                raw_old = yaml.safe_load(cand_existing.read_text(encoding="utf-8"))
                if isinstance(raw_old, dict):
                    if not state.learning_rules and isinstance(raw_old.get("learning_rules"), list):
                        existing_yaml_rules = [
                            LearningRuleConfig.model_validate(r)
                            for r in raw_old["learning_rules"]
                            if isinstance(r, dict) and str(r.get("rule_text") or "").strip()
                        ]
                    old_search = raw_old.get("search")
                    if not state.company_blacklist and isinstance(old_search, dict):
                        existing_yaml_blacklist = _to_str_list(
                            old_search.get("company_blacklist") or old_search.get("exclude_companies")
                        )
            except Exception:
                existing_yaml_rules = []
                existing_yaml_blacklist = []
    resolved_rules = [
        LearningRuleConfig.model_validate(r)
        for r in (state.learning_rules or [])
        if isinstance(r, dict) and str(r.get("rule_text") or "").strip()
    ] or existing_yaml_rules
    resolved_blacklist = list(state.company_blacklist) or existing_yaml_blacklist

    eff_lang = "en" if (state.target_language == "en" or state.language == "en") else "ru"
    profile = ProfileConfig(
        id=pid_clean,
        name=state.profile_name.strip() or "My Profile",
        enabled=bool(state.profile_enabled),
        language=eff_lang,
        gender_mode=state.gender_mode,  # type: ignore[arg-type]
        target_market=state.target_market,  # type: ignore[arg-type]
        target_language=eff_lang,
        profession_domain=state.profession_domain,  # type: ignore[arg-type]
        notify_desktop=bool(state.notify_desktop),
        notify_telegram=bool(state.notify_telegram),
        notify_sound=bool(state.notify_sound),
        bio=state.bio.strip(),
        email=state.email.strip(),
        portfolio_url=state.portfolio_url.strip(),
        telegram_contact=state.telegram_contact.strip(),
        whatsapp_contact=state.whatsapp_contact.strip(),
        salary_expectation=state.salary_expectation.strip(),
        languages=normalize_languages_map(state.languages),
        excluded_projects_for_letters=list(state.excluded_projects_for_letters),
        non_target_roles=list(state.non_target_roles),
        learning_rules=resolved_rules,
        honesty_rules=state.honesty_rules.strip(),
        projects_bank=state.projects_bank.strip(),
        skill_tiers=SkillTiers.model_validate(_coerce_skill_tiers_dict(state.skill_tiers)),
        real_cases=state.real_cases.strip(),
        facts=CandidateFactSheet.model_validate(_coerce_facts_dict(state.facts)),
        must_have=state.must_have,
        nice_to_have=state.nice_to_have,
        deal_breakers=state.deal_breakers,
        custom_instructions=state.custom_instructions.strip(),
        search=FilterConfig(
            queries=state.queries or ["Python разработчик"],
            fulltext_queries=state.fulltext_queries,
            tg_keywords=tg_kw,
            stop_words_title=state.stop_words_title,
            company_blacklist=resolved_blacklist,
            remote_only=state.remote_only,
            allowed_office_cities=state.allowed_office_cities,
            min_salary=state.min_salary,
            salary_currency=(state.salary_currency or "RUB").upper(),
        ),
        scoring=ScoringConfig(
            min_score=max(0, min(100, int(state.min_score))),
            max_ai_per_run=max(1, int(state.max_ai_per_run)),
            strict_precheck=bool(state.strict_precheck),
        ),
        sources=SourcesConfig(
            enabled=dict(state.enabled_sources),
            telegram_channels=state.telegram_channels or list(DEFAULT_TG_CHANNELS),
        ),
    )

    cfg_path = base_dir / "config.yaml"
    cfg_example = base_dir / "config.example.yaml"
    replaced_paths: list[Path] = []
    existing_rel_files: list[str] = []
    cfg_raw: dict[str, Any] = {"version": 2}

    if cfg_path.exists():
        try:
            loaded_existing = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded_existing, dict) and loaded_existing.get("version") == 2:
                cfg_raw = loaded_existing
                existing_rel_files = [
                    str(x).replace("\\", "/").strip()
                    for x in (loaded_existing.get("profile_files") or [])
                    if str(x).strip()
                ]
        except Exception:
            cfg_raw = {"version": 2}
    if cfg_raw == {"version": 2} and cfg_example.exists():
        loaded_ex = yaml.safe_load(cfg_example.read_text(encoding="utf-8"))
        if isinstance(loaded_ex, dict):
            cfg_raw = loaded_ex

    profiles_dir = base_dir / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    prof_path = profiles_dir / f"{profile.id}.local.yaml"
    new_rel = f"profiles/{prof_path.name}"

    prev_clean = sanitize_profile_id(previous_profile_id) if (previous_profile_id and not is_new_profile) else ""
    old_rel = f"profiles/{prev_clean}.local.yaml" if (prev_clean and prev_clean != profile.id) else ""
    if old_rel:
        replaced_paths.append(profiles_dir / f"{prev_clean}.local.yaml")

    # Собираем актуальный мультипрофильный список profile_files (сохраняя остальные существующие профили)
    updated_rel_files: list[str] = []
    seen_rels: set[str] = set()
    replaced_in_list = False
    for rel in existing_rel_files:
        if old_rel and rel == old_rel:
            if new_rel not in seen_rels:
                updated_rel_files.append(new_rel)
                seen_rels.add(new_rel)
            replaced_in_list = True
            continue
        cand_file = Path(rel) if Path(rel).is_absolute() else (base_dir / rel)
        if cand_file.exists() and rel not in seen_rels:
            updated_rel_files.append(rel)
            seen_rels.add(rel)

    if new_rel not in seen_rels:
        updated_rel_files.append(new_rel)
        seen_rels.add(new_rel)
    elif old_rel and not replaced_in_list:
        pass

    prof_yaml = yaml.safe_dump(
        profile.model_dump(mode="json"),
        allow_unicode=True,
        sort_keys=False,
        width=110,
    )
    prof_path.write_text(prof_yaml, encoding="utf-8")

    cfg_raw["version"] = 2
    cfg_raw["tz_offset_hours"] = int(state.tz_offset_hours)
    cfg_raw["active_profile_id"] = profile.id
    cfg_raw["gender_mode"] = profile.gender_mode
    cfg_raw["target_market"] = profile.target_market
    cfg_raw["target_language"] = profile.target_language
    cfg_raw["profession_domain"] = profile.profession_domain
    cfg_raw["notify_desktop"] = bool(profile.notify_desktop)
    cfg_raw["notify_telegram"] = bool(profile.notify_telegram)
    cfg_raw["notify_sound"] = bool(profile.notify_sound)
    llm_section = cfg_raw.setdefault("llm", {})
    if not isinstance(llm_section, dict):
        llm_section = {}
        cfg_raw["llm"] = llm_section
    prim_section = llm_section.setdefault("primary", {})
    if not isinstance(prim_section, dict):
        prim_section = {}
        llm_section["primary"] = prim_section
    prim_section["provider"] = prov_type
    prim_section["model"] = model
    prim_section["api_key_env"] = primary_entry["api_key_env"]
    prim_section["base_url"] = "" if prov_type == "gemini" else primary_entry["base_url"].strip()
    llm_section["fallbacks"] = []
    llm_section["providers"] = [
        {
            "id": e["id"],
            "provider": e["provider"],
            "model": e["model"],
            "api_key_env": e["api_key_env"],
            "base_url": "" if e["provider"] == "gemini" else e["base_url"].strip(),
            "enabled": bool(e["enabled"]),
        }
        for e in llm_entries
    ]
    cfg_raw["profile_files"] = updated_rel_files
    cfg_raw["profiles"] = []

    cfg_path.write_text(yaml.safe_dump(cfg_raw, allow_unicode=True, sort_keys=False, width=110), encoding="utf-8")
    registered_abs = [
        (Path(r) if Path(r).is_absolute() else (base_dir / r)) for r in updated_rel_files
    ]
    _cleanup_stale_local_profiles(profiles_dir, registered_abs, replaced_paths)
    loaded_rt = load_runtime_settings(config_path=cfg_path, base_dir=base_dir, env_file=env_path)
    try:
        db_sync = VacancyDB(loaded_rt.db_path, loaded_rt.config.tz_offset_hours)
        db_sync.sync_profiles(loaded_rt.config.profiles)
    except Exception:
        pass
    return env_path, cfg_path, prof_path


def compute_build_badge() -> tuple[str, Path]:
    """Вычисляет строку билда по самому свежему mtime файлов в job_radar/ и короткому git-хэшу."""
    pkg_dir = Path(__file__).resolve().parent
    project_root = pkg_dir.parent
    latest_mtime = 0.0
    for pattern in ("*.py", "web_dist/*.html", "web_dist/assets/*.css", "web_dist/assets/*.js"):
        for src_file in pkg_dir.rglob(pattern):
            try:
                mtime = src_file.stat().st_mtime
                if mtime > latest_mtime:
                    latest_mtime = mtime
            except OSError:
                continue

    dt_str = datetime.fromtimestamp(latest_mtime).strftime("%d.%m %H:%M:%S") if latest_mtime > 0 else "unknown"
    git_hash = ""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(project_root),
            capture_output=True,
            creationflags=_SUBPROCESS_NO_WINDOW,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode == 0:
            git_hash = proc.stdout.strip()
    except Exception:
        git_hash = ""

    badge = f"v{__version__} · билд {dt_str}" + (f" · {git_hash}" if git_hash else "")
    return badge, project_root


USER_STATUS_LABELS: dict[str, str] = {
    "new": "Новая",
    "saved": "Интересно",
    "applied": "Откликнулся",
    "interview": "Диалог / собеседование",
    "offer": "Оффер",
    "rejected": "Отказ",
    "irrelevant": "Мимо (нерелевантно)",
}


def _add_company_to_profile_blacklist(
    base_dir: Path,
    profile_id: str,
    company_name: str,
    db_inst: VacancyDB,
) -> tuple[list[str], int]:
    """Добавляет компанию в company_blacklist профиля (YAML + таблица profiles) и переводит её new-вакансии в skipped."""
    pid = sanitize_profile_id(profile_id) or load_gui_state(base_dir).profile_id
    clean_comp = str(company_name or "").strip()[:120]
    if not clean_comp:
        raise ValueError("Не указано название компании для чёрного списка.")

    bl_list: list[str] = []
    prof_path = base_dir / "profiles" / f"{pid}.local.yaml"
    if prof_path.exists():
        raw = yaml.safe_load(prof_path.read_text(encoding="utf-8")) or {}
        if isinstance(raw, dict):
            search_obj = raw.get("search")
            if not isinstance(search_obj, dict):
                search_obj = {}
                raw["search"] = search_obj
            cur_bl = _to_str_list(search_obj.get("company_blacklist") or search_obj.get("exclude_companies"))
            seen = {x.lower() for x in cur_bl}
            if clean_comp.lower() not in seen:
                cur_bl.append(clean_comp.lower())
            search_obj["company_blacklist"] = cur_bl
            bl_list = cur_bl
            prof_path.write_text(
                yaml.safe_dump(raw, allow_unicode=True, sort_keys=False, width=110),
                encoding="utf-8",
            )
            try:
                cfg_p = base_dir / "config.yaml"
                if cfg_p.exists():
                    rt = load_runtime_settings(config_path=cfg_p, base_dir=base_dir)
                    db_inst.sync_profiles(rt.config.profiles)
            except Exception:
                pass
    else:
        bl_list = [clean_comp.lower()]

    skipped_count = db_inst.block_company_and_skip_new(pid, clean_comp)
    return bl_list, skipped_count


def _remove_company_from_profile_blacklist(
    base_dir: Path,
    profile_id: str,
    company_name: str,
    db_inst: VacancyDB,
) -> list[str]:
    """Удаляет компанию из company_blacklist профиля (YAML + таблица profiles)."""
    pid = sanitize_profile_id(profile_id) or load_gui_state(base_dir).profile_id
    clean_comp = str(company_name or "").strip().lower()
    if not clean_comp:
        raise ValueError("Не указано название компании для удаления из чёрного списка.")

    bl_list: list[str] = []
    prof_path = base_dir / "profiles" / f"{pid}.local.yaml"
    if prof_path.exists():
        raw = yaml.safe_load(prof_path.read_text(encoding="utf-8")) or {}
        if isinstance(raw, dict):
            search_obj = raw.get("search")
            if isinstance(search_obj, dict):
                cur_bl = _to_str_list(search_obj.get("company_blacklist") or search_obj.get("exclude_companies"))
                bl_list = [x for x in cur_bl if x.strip().lower() != clean_comp]
                search_obj["company_blacklist"] = bl_list
                prof_path.write_text(
                    yaml.safe_dump(raw, allow_unicode=True, sort_keys=False, width=110),
                    encoding="utf-8",
                )
                try:
                    cfg_p = base_dir / "config.yaml"
                    if cfg_p.exists():
                        rt = load_runtime_settings(config_path=cfg_p, base_dir=base_dir)
                        db_inst.sync_profiles(rt.config.profiles)
                except Exception:
                    pass
    return bl_list


def _sync_db_learning_rules_to_profile_yaml(base_dir: Path, profile_id: str, db_inst: VacancyDB) -> None:
    """Синхронизирует актуальные правила обучения из БД в файл profiles/<profile_id>.local.yaml."""
    pid = sanitize_profile_id(profile_id)
    if not pid:
        return
    prof_path = base_dir / "profiles" / f"{pid}.local.yaml"
    if not prof_path.exists():
        return
    try:
        raw = yaml.safe_load(prof_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return
        db_rules = db_inst.list_learning_rules(pid, limit=100)
        raw["learning_rules"] = [
            {
                "scope": str(r.get("scope") or "all"),
                "rule_text": str(r.get("rule_text") or "").strip(),
                "enabled": bool(r.get("enabled", True)),
                "origin": str(r.get("origin") or "manual"),
            }
            for r in reversed(db_rules)
            if str(r.get("rule_text") or "").strip()
        ]
        prof_path.write_text(
            yaml.safe_dump(raw, allow_unicode=True, sort_keys=False, width=110),
            encoding="utf-8",
        )
    except Exception:
        pass


def _compute_manual_letter_warnings(
    letter: str,
    *,
    profile: ProfileConfig | None,
    vacancy_description: str = "",
) -> list[str]:
    """Пересчитывает активные предупреждения по отредактированному вручную письму без перезаписи текста."""
    text = str(letter or "").strip()
    if not text:
        return []
    warnings: list[str] = []
    seen: set[str] = set()

    def _add(msg: str) -> None:
        key = msg.lower()
        if key not in seen:
            seen.add(key)
            warnings.append(msg[:300])

    for bad_addr, reason in detect_invalid_emails(text, profile=profile, vacancy_description=vacancy_description):
        _add(f"Проверь email «{bad_addr}»: {reason}")
    for banned in detect_excluded_projects(text, profile):
        _add(f"В письме упомянут запрещённый проект из бан-листа: «{banned}»")
    for lang_w in detect_language_overclaims(text, profile):
        _add(lang_w)
    for ph in detect_letter_placeholders(text):
        if "указать_email" in ph.lower():
            _add("Не заполнен email в тексте письма: [УКАЗАТЬ_EMAIL]")
        elif "написать от руки" in ph.lower():
            _add(f"Нужно дописать вручную: {ph}")
        else:
            _add(f"В письме осталась незаполненная заглушка: {ph}")
    return warnings


def _resolve_profile_and_router(
    base_dir: Path,
    profile_id: str | None = None,
    *,
    require_llm: bool = True,
) -> tuple[ProfileConfig, LLMRouter | None, RuntimeSettings | None]:
    """Загружает ProfileConfig и LLMRouter для операций самообучения (с фоллбэком на GuiFormState)."""
    cfg_path = base_dir / "config.yaml"
    settings: RuntimeSettings | None = None
    router: LLMRouter | None = None
    profile: ProfileConfig | None = None
    req_pid = sanitize_profile_id(str(profile_id or ""))

    if cfg_path.exists():
        try:
            settings = load_runtime_settings(config_path=cfg_path, base_dir=base_dir)
            router = LLMRouter.from_config(settings.config.llm)
            if settings.config.profiles:
                if req_pid:
                    profile = next((p for p in settings.config.profiles if p.id == req_pid), None)
                if profile is None:
                    profile = next(
                        (p for p in settings.config.profiles if p.enabled),
                        settings.config.profiles[0],
                    )
        except Exception:
            settings = None

    if profile is None:
        st = load_gui_state(base_dir, profile_id=req_pid or None)
        profile = _profile_from_gui_state(st)

    if require_llm and (router is None or not router.is_available):
        raise RuntimeError("Сначала сохрани настройки и введи API-ключ нейросети на вкладке 1.")

    return profile, router, settings


def _resolve_db_and_output(base_dir: Path) -> tuple[VacancyDB, Path]:
    """Открывает VacancyDB и определяет папку output/ даже до первого сохранения config.yaml."""
    cfg_path = base_dir / "config.yaml"
    env_path = base_dir / ".env"
    if cfg_path.exists():
        try:
            settings = load_runtime_settings(config_path=cfg_path, base_dir=base_dir, env_file=env_path)
            return VacancyDB(settings.db_path, settings.config.tz_offset_hours), settings.output_dir
        except Exception:
            pass
    return VacancyDB(base_dir / "vacancies.db", detect_local_tz_offset()), base_dir / "output"


def _resolve_or_upsert_vacancy(
    base_dir: Path,
    body: dict[str, Any],
    *,
    persist: bool = True,
) -> tuple[VacancyDB, Path, dict[str, Any] | None]:
    """Единообразно находит вакансию по id/url в SQLite или dry-run JSON и при необходимости сохраняет в БД."""
    url = str(body.get("url") or "").strip()
    vid = body.get("id") if body.get("id") is not None else body.get("vacancy_id")
    vac_payload = body.get("vacancy")
    db_inst, output_dir = _resolve_db_and_output(base_dir)

    vac_record: dict[str, Any] | None = None
    if vid is not None and str(vid).strip().isdigit():
        vac_record = db_inst.get_vacancy_by_id(int(str(vid).strip()))
    if vac_record is None and url:
        vac_record = db_inst.get_vacancy_by_url(url)
    if vac_record is not None:
        return db_inst, output_dir, vac_record

    payload_to_use: dict[str, Any] | None = dict(vac_payload) if isinstance(vac_payload, dict) else None
    if payload_to_use is None and url:
        for item in _load_dry_run_vacancies(output_dir, db_inst):
            if str(item.get("url") or "").strip() == url:
                payload_to_use = dict(item)
                break

    if payload_to_use is None:
        return db_inst, output_dir, None

    if url and not payload_to_use.get("url"):
        payload_to_use["url"] = url
    if not persist:
        return db_inst, output_dir, payload_to_use

    saved = db_inst.upsert_vacancy_from_payload(payload_to_use)
    return db_inst, output_dir, saved


def _load_dry_run_vacancies(output_dir: Path, db: VacancyDB) -> list[dict[str, Any]]:
    """Читает output/dry_run_vacancies.json и подмерживает сохранённые статусы/диалоги из БД по URL."""
    json_path = output_dir / "dry_run_vacancies.json"
    if not json_path.exists():
        return []
    try:
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
    except Exception:
        return []

    urls = [str(item.get("url") or "").strip() for item in raw if isinstance(item, dict) and item.get("url")]
    db_by_url = db.get_vacancies_by_urls(urls)

    merged: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        card = dict(item)
        url = str(card.get("url") or "").strip()
        db_row = db_by_url.get(url)
        if db_row:
            card["id"] = db_row["id"]
            card["user_status"] = db_row.get("user_status") or "new"
            card["feedback_reason"] = db_row.get("feedback_reason") or ""
            card["dialog_log"] = db_row.get("dialog_log") or ""
            card["user_notes"] = db_row.get("user_notes") or ""
            card["applied_at"] = db_row.get("applied_at")
            card["updated_at"] = db_row.get("updated_at")
            if db_row.get("deep_audit_json"):
                card["deep_audit_json"] = db_row["deep_audit_json"]
            else:
                card.setdefault("deep_audit_json", "")
            if db_row.get("cover_letter"):
                card["cover_letter"] = db_row["cover_letter"]
            if db_row.get("original_cover_letter"):
                card["original_cover_letter"] = db_row["original_cover_letter"]
            if len(str(db_row.get("description") or "")) > len(str(card.get("description") or "")):
                card["description"] = db_row["description"]
            card["has_test"] = bool(db_row.get("has_test")) or bool(card.get("has_test"))
        else:
            card.setdefault("user_status", "new")
            card.setdefault("feedback_reason", "")
            card.setdefault("dialog_log", "")
            card.setdefault("user_notes", "")
            card.setdefault("applied_at", None)
            card.setdefault("deep_audit_json", "")
            card["has_test"] = bool(card.get("has_test"))
        card["audit_verdict"] = (
            extract_audit_verdict(card.get("deep_audit_json"))
            or str(card.get("audit_verdict") or "").strip().lower()
        )
        merged.append(card)

    merged.sort(key=lambda x: (int(x.get("score") or 0), int(x.get("id") or 0)), reverse=True)
    return merged


def _vacancy_timestamp(vac: dict[str, Any]) -> float | None:
    """Извлекает UTC-метку времени вакансии из published_at с fallback на created_at."""
    for field_name in ("published_at", "created_at"):
        raw = str(vac.get(field_name) or "").strip()
        if not raw:
            continue
        dt = parse_published_at(raw)
        if dt is not None:
            return dt.timestamp()
    return None


def sort_vacancy_items(
    items: list[dict[str, Any]],
    sort_by: str = "urgent",
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Сортирует карточки вакансий: urgent (свежие + балл), score (по баллу), newest (сначала новые)."""
    mode = (sort_by or "urgent").strip().lower()
    if now is not None:
        ref_dt = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    else:
        ref_dt = datetime.now(timezone.utc)
    ref_ts = ref_dt.timestamp()

    def _key(vac: dict[str, Any]) -> tuple[float, float, int]:
        score = float(int(vac.get("score") or 0))
        vid = int(vac.get("id") or 0)
        ts = _vacancy_timestamp(vac)
        ts_val = ts if ts is not None else 0.0
        if mode == "score":
            return (score, ts_val, vid)
        if mode == "newest":
            return (ts_val, score, vid)
        # urgent: свежие подходящие вакансии получают плавный бонус за свежесть
        if ts is not None:
            age_hours = max(0.0, (ref_ts - ts) / 3600.0)
            freshness_bonus = 18.0 / (1.0 + age_hours / 18.0)
        else:
            freshness_bonus = 0.0
        return (score + freshness_bonus, score, vid)

    return sorted(items, key=_key, reverse=True)


_SCHEDULER_CACHE: dict[str, Any] = {"ts": 0.0, "info": {"configured": False, "next_run": ""}}
_SCHEDULER_TASK_NAMES: tuple[str, ...] = ("UniversalJobRadar", "JobRadar", "UniversalAIJobRadar")


def _get_scheduler_status_cached(*, force_refresh: bool = False) -> dict[str, Any]:
    """Безопасно и с кэшем (120с) проверяет наличие автозапуска радара в Планировщике Windows."""
    now = time.monotonic()
    if not force_refresh and now - float(_SCHEDULER_CACHE.get("ts") or 0.0) < 120.0:
        return dict(_SCHEDULER_CACHE["info"])
    info: dict[str, Any] = {"configured": False, "next_run": "", "task_name": "", "platform": sys.platform}
    if sys.platform == "win32":
        for task_name in _SCHEDULER_TASK_NAMES:
            try:
                proc = subprocess.run(
                    ["schtasks", "/Query", "/TN", task_name, "/FO", "CSV", "/NH"],
                    capture_output=True,
                    creationflags=_SUBPROCESS_NO_WINDOW,
                    text=True,
                    encoding="cp866",
                    errors="replace",
                    timeout=2.0,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    parts = [p.strip().strip('"') for p in proc.stdout.strip().splitlines()[0].split(",")]
                    next_run = parts[1] if len(parts) >= 2 else ""
                    status_str = parts[2] if len(parts) >= 3 else ""
                    if next_run and next_run.upper() not in ("N/A", "DISABLED"):
                        info = {
                            "configured": True,
                            "next_run": next_run,
                            "task_name": task_name,
                            "status": status_str,
                            "platform": sys.platform,
                        }
                        break
            except Exception:
                continue
    _SCHEDULER_CACHE["ts"] = now
    _SCHEDULER_CACHE["info"] = info
    return dict(info)


def _toggle_windows_scheduler(base_dir: Path, action: str, interval_hours: int = 3) -> tuple[bool, str, dict[str, Any]]:
    """Включает или отключает задачу Планировщика Windows (сохраняет имя UniversalJobRadar для совместимости)."""
    if sys.platform != "win32":
        st = _get_scheduler_status_cached(force_refresh=True)
        return False, "Планировщик задач Windows доступен только в Windows.", st

    act = action.strip().lower()
    if act == "enable":
        from job_radar.tg_poller_manager import find_pythonw_executable

        root = Path(base_dir).resolve()
        pythonw = find_pythonw_executable(root)
        main_py = root / "main.py"
        hours = max(1, min(24, int(interval_hours or 3)))
        task_cmd = f'"{pythonw}" "{main_py}" --scheduled'
        proc = subprocess.run(
            [
                "schtasks",
                "/Create",
                "/TN",
                "UniversalJobRadar",
                "/SC",
                "HOURLY",
                "/MO",
                str(hours),
                "/TR",
                task_cmd,
                "/F",
            ],
            capture_output=True,
            text=True,
            encoding="cp866",
            errors="replace",
            timeout=10,
            check=False,
            creationflags=_SUBPROCESS_NO_WINDOW,
        )
        st = _get_scheduler_status_cached(force_refresh=True)
        if proc.returncode == 0:
            return True, f"Задача UniversalJobRadar включена (каждые {hours} ч.).", st
        err = (proc.stderr or proc.stdout or f"код {proc.returncode}").strip()
        return False, f"Не удалось создать задачу Планировщика: {err}", st

    if act == "disable":
        cur = _get_scheduler_status_cached(force_refresh=True)
        target_name = str(cur.get("task_name") or "UniversalJobRadar")
        proc = subprocess.run(
            ["schtasks", "/Delete", "/TN", target_name, "/F"],
            capture_output=True,
            text=True,
            encoding="cp866",
            errors="replace",
            timeout=10,
            check=False,
            creationflags=_SUBPROCESS_NO_WINDOW,
        )
        st = _get_scheduler_status_cached(force_refresh=True)
        if proc.returncode == 0 or not st.get("configured"):
            return True, f"Задача Планировщика {target_name} отключена.", st
        err = (proc.stderr or proc.stdout or f"код {proc.returncode}").strip()
        return False, f"Не удалось удалить задачу Планировщика: {err}", st

    st = _get_scheduler_status_cached(force_refresh=True)
    return False, "Укажи action: 'enable' или 'disable'.", st


def _match_user_status_group(actual_status: str, filter_status: str) -> bool:
    if not filter_status or filter_status == "all":
        return True
    flt = filter_status.strip().lower()
    if flt == "in_progress":
        return actual_status in ("interview", "offer")
    if flt == "archive":
        return actual_status in ("rejected", "irrelevant")
    if "," in flt:
        return actual_status in {s.strip() for s in flt.split(",") if s.strip()}
    return actual_status == flt


def _build_funnel_summary(counts: dict[str, int], new_matching: int = 0) -> dict[str, int]:
    applied = int(counts.get("applied") or 0)
    interview = int(counts.get("interview") or 0)
    offer = int(counts.get("offer") or 0)
    rejected = int(counts.get("rejected") or 0)
    irrelevant = int(counts.get("irrelevant") or 0)
    return {
        "new": int(new_matching if new_matching >= 0 else (counts.get("new") or 0)),
        "applied": applied,
        "interview": interview,
        "offer": offer,
        "in_progress": interview + offer,
        "archive": rejected + irrelevant,
        "rejected": rejected,
        "irrelevant": irrelevant,
    }


def _query_vacancies_view(
    base_dir: Path,
    *,
    mode: str = "",
    user_status: str = "",
    min_score: int = 0,
    source: str = "",
    search: str = "",
    audit_verdict: str = "",
    sort_by: str = "urgent",
    profile_id: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Собирает данные для вкладки «Вакансии» из SQLite или dry_run_vacancies.json (по профилю или всем)."""
    db, output_dir = _resolve_db_and_output(base_dir)
    raw_pid = (profile_id or "").strip()
    effective_pid: str | None = None if raw_pid in ("", "__all__", "all", "*") else raw_pid
    gui_state = load_gui_state(base_dir, profile_id=effective_pid)
    profile_min_score = max(0, int(gui_state.min_score or 60))
    strict_precheck = bool(gui_state.strict_precheck)
    norm_sort = sort_by.strip().lower() if sort_by and sort_by.strip().lower() in ("urgent", "score", "newest") else "urgent"
    prof_names_map = {p["id"]: p["name"] for p in list_configured_profiles(base_dir)}
    for db_p in db.list_profiles():
        prof_names_map.setdefault(str(db_p["id"]), str(db_p["name"]))

    db_probe = db.list_vacancies(profile_id=effective_pid, limit=1)
    has_db = db_probe["total"] > 0
    dry_all = _load_dry_run_vacancies(output_dir, db)
    has_dry_run = len(dry_all) > 0

    req_mode = mode.strip().lower()
    if req_mode == "dry_run":
        active_mode = "dry_run"
    elif req_mode == "db":
        active_mode = "db"
    else:
        active_mode = "db" if has_db else ("dry_run" if has_dry_run else "db")

    av_filter = audit_verdict.strip().lower()

    if active_mode == "db":
        res = db.list_vacancies(
            profile_id=effective_pid,
            user_status=(user_status if user_status and user_status != "all" else None),
            min_score=(min_score if min_score > 0 else None),
            source=(source if source and source != "all" else None),
            search=(search.strip() or None),
            audit_verdict=(av_filter if av_filter and av_filter != "all" else None),
            strict_precheck=strict_precheck,
            limit=limit,
        )
        sorted_db_items = sort_vacancy_items(res["items"], norm_sort)
        dedup_pool = db.list_vacancies_for_analytics(
            profile_id=effective_pid,
            include_skipped=False,
            include_pending=False,
            desc_max_len=2000,
        )
        sorted_db_items = enrich_vacancies_with_duplicates(sorted_db_items, pool=dedup_pool)
        all_matching = db.list_vacancies(
            profile_id=effective_pid,
            min_score=profile_min_score,
            audit_verdict="passed",
            strict_precheck=strict_precheck,
            limit=1000,
        )
        new_matching = db.list_vacancies(
            profile_id=effective_pid,
            user_status="new",
            min_score=profile_min_score,
            audit_verdict="passed",
            strict_precheck=strict_precheck,
            limit=1000,
        )
        # Считаем честные счётчики статусов с учётом активного порога min_score / source / search (без фильтра user_status)
        scope_for_counts = db.list_vacancies(
            profile_id=effective_pid,
            min_score=(min_score if min_score > 0 else None),
            source=(source if source and source != "all" else None),
            search=(search.strip() or None),
            audit_verdict=(av_filter if av_filter and av_filter not in ("all", "flagged") else None),
            strict_precheck=strict_precheck,
            limit=2000,
        )
        filtered_counts: dict[str, int] = {"all": 0, **{st: 0 for st in VALID_USER_STATUSES}}
        for item_row in scope_for_counts["items"]:
            st_key = str(item_row.get("user_status") or "new")
            filtered_counts["all"] += 1
            if st_key in filtered_counts:
                filtered_counts[st_key] += 1

        borderline_count = 0
        awaiting_followup_count = 0
        last_check_at = ""
        try:
            now_utc = datetime.now(timezone.utc)
            with db._connect() as conn:
                if effective_pid:
                    bl_row = conn.execute(
                        "SELECT COUNT(*) AS cnt FROM vacancies WHERE profile_id = ? AND user_status = 'new' AND score >= 35 AND score < ?",
                        (effective_pid, profile_min_score),
                    ).fetchone()
                    app_rows = conn.execute(
                        "SELECT COALESCE(applied_at, updated_at, created_at) AS ts FROM vacancies WHERE profile_id = ? AND user_status = 'applied'",
                        (effective_pid,),
                    ).fetchall()
                    sr_row = conn.execute(
                        "SELECT MAX(created_at) AS last_at FROM source_runs WHERE profile_id = ?",
                        (effective_pid,),
                    ).fetchone()
                else:
                    bl_row = conn.execute(
                        "SELECT COUNT(*) AS cnt FROM vacancies WHERE user_status = 'new' AND score >= 35 AND score < ?",
                        (profile_min_score,),
                    ).fetchone()
                    app_rows = conn.execute(
                        "SELECT COALESCE(applied_at, updated_at, created_at) AS ts FROM vacancies WHERE user_status = 'applied'",
                    ).fetchall()
                    sr_row = conn.execute("SELECT MAX(created_at) AS last_at FROM source_runs").fetchone()

                borderline_count = int(bl_row["cnt"] or 0) if bl_row else 0
                last_check_at = str(sr_row["last_at"] or "") if sr_row else ""
                for ar in app_rows:
                    ts_raw = str(ar["ts"] or "").strip()
                    if not ts_raw:
                        continue
                    try:
                        dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        if (now_utc - dt.astimezone(timezone.utc)).days >= 4:
                            awaiting_followup_count += 1
                    except Exception:
                        continue
        except Exception:
            pass

        return {
            "mode": "db",
            "sort": norm_sort,
            "has_db": has_db,
            "has_dry_run": has_dry_run,
            "items": sorted_db_items,
            "counts": res["counts"],
            "filtered_counts": filtered_counts,
            "funnel_summary": _build_funnel_summary(res["counts"], len(new_matching["items"])),
            "scheduler_info": _get_scheduler_status_cached(),
            "borderline_count": borderline_count,
            "awaiting_followup_count": awaiting_followup_count,
            "last_check_at": last_check_at,
            "suspicious_count": res["suspicious_count"],
            "high_risk_count": res["high_risk_count"],
            "flagged_count": res["flagged_count"],
            "strict_precheck": strict_precheck,
            "sources": res["sources"],
            "total": res["total"],
            "matching_count": len(all_matching["items"]),
            "new_matching_count": len(new_matching["items"]),
            "profile_min_score": profile_min_score,
            "profile_names": prof_names_map,
        }

    # Режим dry_run
    counts: dict[str, int] = {"all": 0, **{st: 0 for st in VALID_USER_STATUSES}}
    src_groups: set[str] = set()
    matching_count = 0
    new_matching_count = 0
    suspicious_count = 0
    high_risk_count = 0
    for card in dry_all:
        if effective_pid and str(card.get("profile_id") or "") != effective_pid:
            continue
        st = str(card.get("user_status") or "new")
        verdict = extract_audit_verdict(card.get("deep_audit_json")) or str(card.get("audit_verdict") or "")
        counts["all"] += 1
        if st in counts:
            counts[st] += 1
        if verdict == "suspicious":
            suspicious_count += 1
        elif verdict == "high_risk":
            high_risk_count += 1
        if int(card.get("score") or 0) >= profile_min_score and passes_precheck(
            verdict, strict_precheck=strict_precheck
        ):
            matching_count += 1
            if st == "new":
                new_matching_count += 1
        raw_src = str(card.get("source") or "")
        if raw_src:
            src_groups.add(raw_src.split(":", 1)[0])

    q_low = search.strip().lower()
    filtered: list[dict[str, Any]] = []
    for card in dry_all:
        if effective_pid and str(card.get("profile_id") or "") != effective_pid:
            continue
        st = str(card.get("user_status") or "new")
        verdict = extract_audit_verdict(card.get("deep_audit_json")) or str(card.get("audit_verdict") or "")
        if not _match_user_status_group(st, user_status):
            continue
        if min_score > 0 and int(card.get("score") or 0) < min_score:
            continue
        if av_filter and av_filter != "all":
            if av_filter in ("clean", "suspicious", "high_risk"):
                if verdict != av_filter:
                    continue
            elif av_filter in ("flagged", "suspicious_or_risk", "rejected_precheck"):
                if verdict not in ("suspicious", "high_risk"):
                    continue
            elif av_filter in ("passed", "trusted"):
                if not passes_precheck(verdict, strict_precheck=strict_precheck):
                    continue
        if source and source != "all":
            raw_src = str(card.get("source") or "")
            if raw_src != source and not raw_src.startswith(f"{source}:"):
                continue
        if q_low:
            haystack = " ".join(
                str(card.get(k) or "")
                for k in ("title", "company", "summary", "description", "user_notes", "dialog_log", "feedback_reason")
            ).lower()
            if q_low not in haystack:
                continue
        filtered.append(card)

    sorted_filtered = sort_vacancy_items(filtered, norm_sort)[: max(1, min(1000, int(limit)))]
    dry_pool = [
        c
        for c in dry_all
        if not effective_pid or str(c.get("profile_id") or "") == effective_pid
    ]
    sorted_filtered = enrich_vacancies_with_duplicates(sorted_filtered, pool=dry_pool)

    return {
        "mode": "dry_run",
        "sort": norm_sort,
        "has_db": has_db,
        "has_dry_run": has_dry_run,
        "items": sorted_filtered,
        "counts": counts,
        "funnel_summary": _build_funnel_summary(counts, new_matching_count),
        "scheduler_info": _get_scheduler_status_cached(),
        "borderline_count": 0,
        "awaiting_followup_count": 0,
        "last_check_at": "",
        "suspicious_count": suspicious_count,
        "high_risk_count": high_risk_count,
        "flagged_count": suspicious_count + high_risk_count,
        "strict_precheck": strict_precheck,
        "sources": sorted(src_groups),
        "total": counts["all"],
        "matching_count": matching_count,
        "new_matching_count": new_matching_count,
        "profile_min_score": profile_min_score,
        "profile_names": prof_names_map,
    }


def build_gemini_brief(state: GuiFormState, vacancy: dict[str, Any]) -> tuple[str, str]:
    """Формирует структурированный Markdown-бриф по вакансии и переписке для вставки в чат Gemini."""
    title = str(vacancy.get("title") or "Без названия").strip()
    company = str(vacancy.get("company") or "Не указана").strip()
    salary = str(vacancy.get("salary") or "Не указана").strip()
    location = str(vacancy.get("location") or "Не указан").strip()
    source = str(vacancy.get("source") or "").strip()
    url = str(vacancy.get("url") or "").strip()
    score = int(vacancy.get("score") or 0)
    summary = str(vacancy.get("summary") or "").strip()
    pros = str(vacancy.get("pros") or "").strip()
    cons = str(vacancy.get("cons") or "").strip()
    red_flags = str(vacancy.get("red_flags") or "").strip()
    ats_gaps = str(vacancy.get("ats_gaps") or "").strip()
    contacts = str(vacancy.get("contacts") or "").strip()
    description = str(vacancy.get("description") or "").strip()
    cover_letter = str(vacancy.get("cover_letter") or "").strip()

    user_status = str(vacancy.get("user_status") or "new").strip()
    status_label = USER_STATUS_LABELS.get(user_status, user_status)
    applied_at = str(vacancy.get("applied_at") or "").strip()
    feedback_reason = str(vacancy.get("feedback_reason") or "").strip()
    user_notes = str(vacancy.get("user_notes") or "").strip()
    dialog_log = str(vacancy.get("dialog_log") or "").strip()

    lines: list[str] = [
        f"# Контекст вакансии для Gemini: {title} ({company})",
        "",
        "## 1. Профиль кандидата",
        f"- **Целевой трек:** {state.profile_name or '(не указан)'}",
        f"- **О кандидате (about):**\n{state.bio.strip() or '(не заполнено)'}",
        f"- **Жёсткие пожелания и ограничения (custom_instructions):**\n"
        f"{state.custom_instructions.strip() or '(не заданы)'}",
    ]
    if state.must_have:
        lines.append(f"- **Must-have:** {', '.join(state.must_have)}")
    if state.deal_breakers:
        lines.append(f"- **Стоп-факторы:** {', '.join(state.deal_breakers)}")

    lines.extend(
        [
            "",
            "## 2. Карточка вакансии",
            f"- **Вакансия:** {title}",
            f"- **Компания:** {company}",
            f"- **Зарплата:** {salary}",
            f"- **Формат / локация:** {location}",
            f"- **Площадка:** {source or '—'}",
            f"- **Ссылка:** {url or '—'}",
            f"- **AI-оценка совпадения:** {score}/100",
            f"- **AI-выжимка:** {summary or '—'}",
            f"- **Плюсы:** {pros or '—'}",
            f"- **Минусы / нюансы:** {cons or '—'}",
            f"- **Красные флаги:** {red_flags or 'нет'}",
            f"- **ATS-подсказки (что подсветить в резюме):** {ats_gaps or '—'}",
            f"- **Контакты HR:** {contacts or '—'}",
        ]
    )
    if description:
        lines.extend(["", "### Полное описание вакансии", description[:5000]])

    raw_audit = vacancy.get("deep_audit_json")
    audit_obj: dict[str, Any] | None = None
    if isinstance(raw_audit, dict):
        audit_obj = raw_audit
    elif isinstance(raw_audit, str) and raw_audit.strip():
        try:
            parsed_audit = json.loads(raw_audit)
            if isinstance(parsed_audit, dict):
                audit_obj = parsed_audit
        except Exception:
            audit_obj = None
    if audit_obj:
        lines.extend(
            [
                "",
                "### Глубокий аудит вакансии",
                f"- **Вердикт:** {audit_obj.get('verdict_label') or audit_obj.get('verdict') or '—'} (`{audit_obj.get('verdict') or '—'}`)",
            ]
        )
        if audit_obj.get("tldr"):
            lines.append(f"- **TL;DR:** {audit_obj['tldr']}")
        if audit_obj.get("application_requirements"):
            lines.append("- **Требования к отклику:** " + "; ".join(str(x) for x in audit_obj["application_requirements"]))
        if audit_obj.get("must_have_gaps"):
            lines.append("- **Обязательные пробелы:** " + ", ".join(str(x) for x in audit_obj["must_have_gaps"]))
        if audit_obj.get("nice_to_have_gaps"):
            lines.append("- **Опциональные пробелы:** " + ", ".join(str(x) for x in audit_obj["nice_to_have_gaps"]))
        if isinstance(audit_obj.get("score_breakdown"), dict) and audit_obj["score_breakdown"]:
            sb = audit_obj["score_breakdown"]
            lines.append(
                f"- **Рубрикатор балла:** стек/задачи {sb.get('stack_tasks', '—')}/25, "
                f"опыт {sb.get('experience_level', '—')}/25, "
                f"условия {sb.get('conditions_fit', '—')}/25, "
                f"ясность компании {sb.get('company_clarity', '—')}/25"
            )
        if audit_obj.get("employer_summary"):
            lines.append(f"- **Работодатель:** {audit_obj['employer_summary']}")
        if audit_obj.get("employer_positives"):
            lines.append("- **Плюсы компании и вакансии:**")
            for ep in audit_obj["employer_positives"]:
                lines.append(f"  - {ep}")
        if audit_obj.get("reality_check"):
            lines.append(f"- **Разбор реальности:** {audit_obj['reality_check']}")
        if audit_obj.get("red_flags"):
            lines.append("- **Подозрительные признаки:**")
            for rf in audit_obj["red_flags"]:
                lines.append(f"  - {rf}")
        if audit_obj.get("honest_fit"):
            lines.append("- **Честная сверка с резюме:**")
            for hf in audit_obj["honest_fit"]:
                lines.append(f"  - {hf}")
        if audit_obj.get("questions_for_hr"):
            lines.append("- **Проверочные вопросы для HR:**")
            for q in audit_obj["questions_for_hr"]:
                lines.append(f"  - {q}")

    lines.extend(
        [
            "",
            "## 3. Сопроводительное письмо",
            cover_letter or "_Сопроводительное письмо ещё не сгенерировано._",
            "",
            "## 4. Статус отклика, заметки и переписка с работодателем",
            f"- **Текущий статус:** {status_label} (`{user_status}`)",
        ]
    )
    if applied_at:
        lines.append(f"- **Дата отклика:** {applied_at}")
    if feedback_reason:
        lines.append(f"- **Комментарий / причина:** {feedback_reason}")
    lines.extend(
        [
            "",
            "### Личные заметки кандидата",
            user_notes or "_Заметок пока нет._",
            "",
            "### Журнал переписки с HR / работодателем",
            dialog_log or "_Переписка пока не велась._",
            "",
            "## 5. Инструкция для Gemini",
            "Проанализируй профиль кандидата, карточку вакансии и переписку с работодателем выше, затем помоги со следующим шагом:",
            "1. Оцени реальные плюсы, скрытые риски и соответствие моим ограничениям (`custom_instructions`).",
            "2. Если в журнале переписки есть последнее сообщение от HR — предложи 2–3 готовых варианта ответа (короткий, деловой подробный и уточняющий по вилке/формату работы).",
            "3. Если переписка ещё не началась — улучши сопроводительное письмо и предложи 3 точных вопроса к HR.",
            "4. Подготовь краткий чек-лист к собеседованию: вероятные вопросы по стеку/пробелам и как выгодно подать мой опыт.",
        ]
    )

    slug_raw = re.sub(r"[^0-9A-Za-zА-Яа-яЁё_-]+", "_", f"{company}_{title}").strip("_")
    safe_name = f"gemini_brief_{slug_raw[:56] or 'vacancy'}.md"
    return "\n".join(lines).strip() + "\n", safe_name


class _ListLogHandler(logging.Handler):
    def __init__(self, target: list[str], lock: threading.Lock) -> None:
        super().__init__()
        self._target = target
        self._lock = lock

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        with self._lock:
            self._target.append(msg)
            if len(self._target) > 400:
                del self._target[:100]


_STATIC_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}

_STATIC_FILE_EXTENSIONS: frozenset[str] = frozenset(_STATIC_MIME_TYPES.keys()) | {".map", ".txt", ".webp"}


def _web_assets_dir() -> Path:
    """Возвращает каталог с предсобранным фронтендом web_dist (работает в исходниках и PyInstaller)."""
    local_dir = Path(__file__).resolve().parent / "web_dist"
    if local_dir.is_dir():
        return local_dir
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        frozen_dir = Path(str(meipass)) / "job_radar" / "web_dist"
        if frozen_dir.is_dir():
            return frozen_dir
    return local_dir


def build_html_page() -> str:
    """Читает собранный index.html из job_radar/web_dist/ (v4.0 Отклик)."""
    web_dir = _web_assets_dir()
    index_path = web_dir / "index.html"
    if index_path.is_file():
        return index_path.read_text(encoding="utf-8")
    return (
        "<!doctype html><html lang='ru'><head><meta charset='UTF-8'><title>Отклик</title></head>"
        "<body><h1>Отклик</h1><p>Фронтенд не собран. Выполните <code>cd frontend && npm run build</code>.</p></body></html>"
    )


def render_gui_html(build_badge: str, project_root: Path) -> str:
    """Подставляет актуальную метку билда и путь проекта в HTML-оболочку."""
    page = build_html_page()
    if "__BUILD_BADGE__" in page or "__PROJECT_ROOT__" in page:
        return (
            page.replace("__BUILD_BADGE__", html.escape(build_badge))
            .replace("__PROJECT_ROOT__", html.escape(str(project_root), quote=True))
        )
    meta_tag = (
        f'<meta name="otklik-build" content="{html.escape(build_badge, quote=True)}" />'
        f'<meta name="otklik-root" content="{html.escape(str(project_root), quote=True)}" />'
    )
    if "</head>" in page:
        return page.replace("</head>", f"    {meta_tag}\n  </head>", 1)
    return page


_HTML_PAGE = build_html_page()


def create_setup_server(base_dir: Path, port: int = 0) -> ThreadingHTTPServer:
    """Создаёт локальный stdlib HTTP-сервер (127.0.0.1) для Отклик v4.0 (web_dist + REST API)."""
    build_badge, project_root = compute_build_badge()
    web_dist_dir = _web_assets_dir().resolve()
    try:
        import hashlib as _hashlib

        _idx_file = web_dist_dir / "index.html"
        startup_web_dist_hash = (
            _hashlib.sha256(_idx_file.read_bytes()).hexdigest()[:16]
            if _idx_file.is_file()
            else ""
        )
    except OSError:
        startup_web_dist_hash = ""
    rendered_html = render_gui_html(build_badge, project_root)
    logs: list[str] = ["Отклик готов к работе. Загрузите резюме или запустите сбор вакансий."]
    log_lock = threading.Lock()
    run_state = {"running": False}
    server_ref: dict[str, ThreadingHTTPServer | None] = {"srv": None}

    def _append_log(msg: str) -> None:
        with log_lock:
            logs.append(msg)

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_no_cache_headers(self) -> None:
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")

        def _send_json(
            self,
            payload: dict[str, Any],
            status: int = HTTPStatus.OK,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if extra_headers:
                for hdr_name, hdr_val in extra_headers.items():
                    self.send_header(hdr_name, hdr_val)
            self._send_no_cache_headers()
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_OPTIONS(self) -> None:
            path = self.path.split("?", 1)[0]
            if path.startswith("/api/v4/clipper/"):
                opt = handle_v43_clipper_options(
                    self.path,
                    origin=self.headers.get("Origin"),
                )
                if opt is not None:
                    headers, status = opt
                    self.send_response(status)
                    for hdr_name, hdr_val in headers.items():
                        self.send_header(hdr_name, hdr_val)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            self.send_response(HTTPStatus.METHOD_NOT_ALLOWED)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def _send_spa_index(self) -> None:
            raw = rendered_html.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self._send_no_cache_headers()
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _serve_static_or_spa(self, raw_path: str) -> None:
            clean_path = raw_path.split("?", 1)[0]
            if clean_path in ("", "/", "/index.html"):
                self._send_spa_index()
                return

            rel = clean_path.lstrip("/")
            if ".." in Path(rel).parts:
                self._send_json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
                return

            candidate = (web_dist_dir / rel).resolve()
            if not candidate.is_relative_to(web_dist_dir):
                self._send_json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
                return

            if candidate.is_file():
                ext = candidate.suffix.lower()
                mime = _STATIC_MIME_TYPES.get(ext, "application/octet-stream")
                data = candidate.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime)
                if rel.startswith("assets/"):
                    self.send_header("Cache-Control", "public, max-age=31536000, immutable")
                else:
                    self._send_no_cache_headers()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            if rel.startswith("assets/") or Path(rel).suffix.lower() in _STATIC_FILE_EXTENSIONS:
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return

            self._send_spa_index()

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send_spa_index()
                return

            if path == "/api/settings":
                qs = parse_qs(urlparse(self.path).query)
                req_pid = (qs.get("profile_id") or [""])[0].strip() or None
                st = load_gui_state(base_dir, profile_id=req_pid)
                st_dict = asdict(st)
                self._send_json(
                    {
                        "ok": True,
                        **st_dict,
                        "state": st_dict,
                        "source_health": get_source_health_report(base_dir, profile_id=st.profile_id),
                    }
                )
                return

            if path == "/api/state":
                qs = parse_qs(urlparse(self.path).query)
                req_pid = (qs.get("profile_id") or [""])[0].strip() or None
                st = load_gui_state(base_dir, profile_id=req_pid)
                db_inst, _ = _resolve_db_and_output(base_dir)
                if st.learning_rules:
                    db_inst.sync_profile_learning_rules(st.profile_id, st.learning_rules)
                self._send_json(
                    {
                        "state": asdict(st),
                        "learning_rules": db_inst.list_learning_rules(st.profile_id, limit=100),
                        "letter_examples": db_inst.list_letter_examples(st.profile_id, limit=50),
                        "unreflected_feedback_count": db_inst.get_unreflected_feedback_count(st.profile_id),
                        "auto_reflection_threshold": AUTO_REFLECTION_THRESHOLD,
                        "dead_providers": _collect_dead_provider_statuses(base_dir, st),
                        "profiles": list_configured_profiles(base_dir),
                        "source_health": get_source_health_report(base_dir, profile_id=st.profile_id),
                        "providers": list(PROVIDER_PRESETS.keys()),
                        "presets": {k: list(v) for k, v in PROVIDER_PRESETS.items()},
                        "models": {k: list(v) for k, v in PROVIDER_MODELS.items()},
                        "llm_catalog": LLM_PROVIDER_CATALOG,
                        "sources": [list(pair) for pair in ALL_SOURCES],
                        "default_tz_offset": detect_local_tz_offset(),
                        "build_badge": build_badge,
                        "app_version": __version__,
                        "web_dist_hash": startup_web_dist_hash,
                        "project_root": str(project_root),
                    }
                )
                return

            if path == "/api/learning-rules":
                try:
                    qs = parse_qs(urlparse(self.path).query)
                    req_pid = sanitize_profile_id((qs.get("profile_id") or [""])[0])
                    if not req_pid:
                        req_pid = load_gui_state(base_dir).profile_id
                    db_inst, _ = _resolve_db_and_output(base_dir)
                    st_cur = load_gui_state(base_dir, profile_id=req_pid)
                    if st_cur.learning_rules:
                        db_inst.sync_profile_learning_rules(req_pid, st_cur.learning_rules)
                    self._send_json(
                        {
                            "ok": True,
                            "profile_id": req_pid,
                            "rules": db_inst.list_learning_rules(req_pid, limit=100),
                            "letter_examples": db_inst.list_letter_examples(req_pid, limit=50),
                            "unreflected_feedback_count": db_inst.get_unreflected_feedback_count(req_pid),
                            "auto_reflection_threshold": AUTO_REFLECTION_THRESHOLD,
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/letter-examples":
                try:
                    qs = parse_qs(urlparse(self.path).query)
                    req_pid = sanitize_profile_id((qs.get("profile_id") or [""])[0])
                    if not req_pid:
                        req_pid = load_gui_state(base_dir).profile_id
                    db_inst, _ = _resolve_db_and_output(base_dir)
                    self._send_json(
                        {
                            "ok": True,
                            "profile_id": req_pid,
                            "letter_examples": db_inst.list_letter_examples(req_pid, limit=50),
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/logs":
                with log_lock:
                    snapshot = list(logs)
                self._send_json({"running": run_state["running"], "logs": snapshot})
                return

            if path in ("/api/ai-setup/status", "/api/tg-channels/status", "/api/rescore-borderline/status"):
                qs = parse_qs(urlparse(self.path).query)
                task_id = (qs.get("task_id") or [""])[0].strip()
                if not task_id:
                    self._send_json({"error": "Не указан task_id."}, HTTPStatus.BAD_REQUEST)
                    return
                task_snapshot = _get_ai_task(task_id)
                if task_snapshot is None:
                    self._send_json({"error": "Задача не найдена."}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(task_snapshot)
                return

            if path == "/api/vacancies":
                try:
                    qs = parse_qs(urlparse(self.path).query)
                    mode = (qs.get("mode") or [""])[0]
                    user_status = (qs.get("user_status") or [""])[0]
                    raw_pid_q = (qs.get("profile_id") or [""])[0].strip()
                    profile_id = None if raw_pid_q in ("", "__all__", "all", "*") else raw_pid_q
                    min_score_raw = (qs.get("min_score") or ["0"])[0].strip().lower()
                    if min_score_raw == "matching":
                        min_score = max(0, int(load_gui_state(base_dir, profile_id=profile_id).min_score or 60))
                    elif min_score_raw.isdigit():
                        min_score = int(min_score_raw)
                    else:
                        min_score = 0
                    source = (qs.get("source") or [""])[0]
                    q = (qs.get("q") or [""])[0]
                    audit_verdict = (qs.get("audit_verdict") or [""])[0]
                    sort_by = (qs.get("sort") or ["urgent"])[0]
                    limit_raw = (qs.get("limit") or ["200"])[0]
                    limit = int(limit_raw) if str(limit_raw).strip().isdigit() else 200
                    payload = _query_vacancies_view(
                        base_dir,
                        mode=mode,
                        user_status=user_status,
                        min_score=min_score,
                        source=source,
                        search=q,
                        audit_verdict=audit_verdict,
                        sort_by=sort_by,
                        profile_id=profile_id,
                        limit=limit,
                    )
                    self._send_json(payload)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/tg-poller/status":
                try:
                    from job_radar.tg_poller_manager import get_poller_status

                    st = get_poller_status(base_dir)
                    self._send_json({"ok": True, **st})
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/scheduler/status":
                try:
                    st = _get_scheduler_status_cached(force_refresh=True)
                    self._send_json({"ok": True, **st})
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path.startswith("/api/v4/"):
                client_ip = str(self.client_address[0]) if getattr(self, "client_address", None) else None
                srv_port = int(getattr(self.server, "server_port", 0) or self.server.server_address[1] or DEFAULT_CLIPPER_PORT)
                v4_res = handle_v4_get(
                    self.path,
                    base_dir=base_dir,
                    resolve_db_fn=_resolve_db_and_output,
                    resolve_profile_router_fn=_resolve_profile_and_router,
                    client_ip=client_ip,
                    server_port=srv_port,
                )
                if v4_res is not None:
                    cors_hdrs = (
                        get_clipper_cors_headers(self.headers.get("Origin"))
                        if path in CLIPPER_ROUTES
                        else None
                    )
                    self._send_json(v4_res[0], v4_res[1], extra_headers=cors_hdrs)
                    return

            if path.startswith("/api/"):
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return

            self._serve_static_or_spa(path)

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            try:
                body = self._read_json()
            except Exception as exc:
                cors_hdrs = (
                    get_clipper_cors_headers(self.headers.get("Origin"))
                    if path in CLIPPER_ROUTES
                    else None
                )
                self._send_json(
                    {"error": f"Некорректный JSON: {exc}"},
                    HTTPStatus.BAD_REQUEST,
                    extra_headers=cors_hdrs,
                )
                return

            if path == "/api/settings":
                try:
                    incoming = body.get("state") if isinstance(body.get("state"), dict) else body
                    incoming_dict = dict(incoming) if isinstance(incoming, dict) else {}
                    req_pid = str(incoming_dict.get("profile_id") or body.get("profile_id") or "").strip() or None
                    base_st = asdict(load_gui_state(base_dir, profile_id=req_pid))
                    merged = {**base_st, **incoming_dict}
                    if isinstance(incoming_dict.get("enabled_sources"), dict):
                        merged["enabled_sources"] = {
                            **(base_st.get("enabled_sources") or {}),
                            **incoming_dict["enabled_sources"],
                        }
                    st = state_from_dict(merged)
                    prev_pid = str(body.get("previous_profile_id") or base_st.get("profile_id") or "").strip() or None
                    _, _, prof_p = save_gui_state(base_dir, st, previous_profile_id=prev_pid)
                    saved_pid = prof_p.name.removesuffix(".local.yaml")
                    reloaded = load_gui_state(base_dir, profile_id=saved_pid)
                    reloaded_dict = asdict(reloaded)
                    self._send_json(
                        {
                            "ok": True,
                            **reloaded_dict,
                            "state": reloaded_dict,
                            "profile_id": saved_pid,
                            "source_health": get_source_health_report(base_dir, profile_id=saved_pid),
                        }
                    )
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/save":
                try:
                    st = state_from_dict(body)
                    prev_pid = str(body.get("previous_profile_id") or "").strip() or None
                    env_p, cfg_p, prof_p = save_gui_state(base_dir, st, previous_profile_id=prev_pid)
                    saved_pid = prof_p.name.removesuffix(".local.yaml")
                    _append_log(
                        f"[OK] Сохранено: {env_p.name}, {cfg_p.name}, {prof_p.name} "
                        f"(LLM-провайдеров: {len(st.llm_providers)})"
                    )
                    self._send_json(
                        {
                            "ok": True,
                            "profile_id": saved_pid,
                            "profile_file": prof_p.name,
                            "profiles": list_configured_profiles(base_dir),
                            "llm_providers": [
                                {
                                    "id": p["id"],
                                    "provider": p["provider"],
                                    "model": p["model"],
                                    "api_key_env": p["api_key_env"],
                                    "base_url": p["base_url"],
                                    "enabled": p["enabled"],
                                }
                                for p in st.llm_providers
                            ],
                        }
                    )
                except Exception as exc:
                    _append_log(f"[ERR] Ошибка сохранения: {exc}")
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/profiles/switch":
                try:
                    target_pid = sanitize_profile_id(str(body.get("profile_id") or ""))
                    if not target_pid:
                        raise ValueError("Не указан ID профиля для переключения.")
                    st = load_gui_state(base_dir, profile_id=target_pid)
                    cfg_path = base_dir / "config.yaml"
                    if cfg_path.exists():
                        raw_cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
                        if isinstance(raw_cfg, dict):
                            raw_cfg["active_profile_id"] = st.profile_id
                            cfg_path.write_text(
                                yaml.safe_dump(raw_cfg, allow_unicode=True, sort_keys=False, width=110),
                                encoding="utf-8",
                            )
                    _append_log(f"[PROFILE] Активный профиль: «{st.profile_name}» ({st.profile_id})")
                    db_inst, _ = _resolve_db_and_output(base_dir)
                    if st.learning_rules:
                        db_inst.sync_profile_learning_rules(st.profile_id, st.learning_rules)
                    self._send_json(
                        {
                            "ok": True,
                            "state": asdict(st),
                            "learning_rules": db_inst.list_learning_rules(st.profile_id, limit=100),
                            "letter_examples": db_inst.list_letter_examples(st.profile_id, limit=50),
                            "unreflected_feedback_count": db_inst.get_unreflected_feedback_count(st.profile_id),
                            "auto_reflection_threshold": AUTO_REFLECTION_THRESHOLD,
                            "profiles": list_configured_profiles(base_dir),
                            "source_health": get_source_health_report(base_dir, profile_id=st.profile_id),
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/profiles/create":
                try:
                    raw_name = str(body.get("name") or "").strip() or "Новый профиль"
                    base_slug = sanitize_profile_id(str(body.get("id") or raw_name)) or "profile"
                    existing_ids = {p["id"] for p in list_configured_profiles(base_dir)}
                    cand_slug = base_slug
                    seq = 2
                    while cand_slug in existing_ids:
                        cand_slug = f"{base_slug}_{seq}"
                        seq += 1

                    cur = load_gui_state(base_dir)
                    new_st = GuiFormState(
                        provider_label=cur.provider_label,
                        api_key=cur.api_key,
                        model=cur.model,
                        base_url=cur.base_url,
                        llm_providers=[dict(x) for x in cur.llm_providers],
                        telegram_bot_token=cur.telegram_bot_token,
                        telegram_chat_id=cur.telegram_chat_id,
                        tz_offset_hours=cur.tz_offset_hours,
                        profile_id=cand_slug,
                        profile_name=raw_name,
                        profile_enabled=True,
                        language="ru",
                        bio="",
                        email=str(body.get("email") or cur.email or "").strip(),
                        portfolio_url=str(body.get("portfolio_url") or cur.portfolio_url or "").strip(),
                        telegram_contact=str(body.get("telegram_contact") or cur.telegram_contact or "").strip(),
                        whatsapp_contact=str(body.get("whatsapp_contact") or cur.whatsapp_contact or "").strip(),
                        salary_expectation=str(body.get("salary_expectation") or "").strip(),
                        languages=dict(cur.languages or {}),
                        excluded_projects_for_letters=list(cur.excluded_projects_for_letters or []),
                        non_target_roles=list(cur.non_target_roles or []),
                        honesty_rules=str(body.get("honesty_rules") or "").strip(),
                        custom_instructions="",
                        queries=[raw_name[:40]] if len(raw_name.split()) <= 2 else ["Специалист"],
                        fulltext_queries=[],
                        tg_keywords=[],
                        stop_words_title=["продажи", "sales", "звонки", "колл-центр", "1с"],
                        remote_only=True,
                        min_salary=None,
                        min_score=60,
                    )
                    save_gui_state(base_dir, new_st, previous_profile_id=None, is_new_profile=True)
                    _append_log(f"[PROFILE] Создан новый профиль: «{raw_name}» ({cand_slug})")
                    self._send_json(
                        {
                            "ok": True,
                            "state": asdict(new_st),
                            "profiles": list_configured_profiles(base_dir),
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/profiles/toggle":
                try:
                    target_pid = sanitize_profile_id(str(body.get("profile_id") or ""))
                    enabled_flag = _parse_bool(body.get("enabled"), True)
                    prof_file = base_dir / "profiles" / f"{target_pid}.local.yaml"
                    if not prof_file.exists():
                        raise FileNotFoundError(f"Файл профиля не найден: {prof_file.name}")
                    raw_prof = yaml.safe_load(prof_file.read_text(encoding="utf-8")) or {}
                    if not isinstance(raw_prof, dict):
                        raise ValueError("Некорректный YAML профиля.")
                    raw_prof["enabled"] = bool(enabled_flag)
                    prof_file.write_text(
                        yaml.safe_dump(raw_prof, allow_unicode=True, sort_keys=False, width=110),
                        encoding="utf-8",
                    )
                    try:
                        rt = load_runtime_settings(config_path=base_dir / "config.yaml", base_dir=base_dir)
                        VacancyDB(rt.db_path, rt.config.tz_offset_hours).sync_profiles(rt.config.profiles)
                    except Exception:
                        pass
                    _append_log(
                        f"[PROFILE] Профиль '{target_pid}': активность={'вкл.' if enabled_flag else 'выкл.'}"
                    )
                    self._send_json({"ok": True, "profiles": list_configured_profiles(base_dir)})
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/profiles/delete":
                try:
                    target_pid = sanitize_profile_id(str(body.get("profile_id") or ""))
                    cfg_path = base_dir / "config.yaml"
                    if not cfg_path.exists():
                        raise ValueError("Конфигурация config.yaml не найдена.")
                    raw_cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
                    rel_files = [str(x).replace("\\", "/") for x in (raw_cfg.get("profile_files") or [])]
                    target_rel = f"profiles/{target_pid}.local.yaml"
                    remaining = [r for r in rel_files if r != target_rel]
                    if not remaining:
                        raise ValueError("Нельзя удалить единственный профиль.")
                    raw_cfg["profile_files"] = remaining
                    next_pid = Path(remaining[0]).name.removesuffix(".local.yaml")
                    raw_cfg["active_profile_id"] = next_pid
                    cfg_path.write_text(
                        yaml.safe_dump(raw_cfg, allow_unicode=True, sort_keys=False, width=110),
                        encoding="utf-8",
                    )
                    old_file = base_dir / target_rel
                    if old_file.exists():
                        old_file.unlink()
                    next_state = load_gui_state(base_dir, profile_id=next_pid)
                    _append_log(f"[PROFILE] Удалён профиль '{target_pid}', активен '{next_pid}'.")
                    self._send_json(
                        {
                            "ok": True,
                            "state": asdict(next_state),
                            "profiles": list_configured_profiles(base_dir),
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/test-all":
                try:
                    results: dict[str, dict[str, Any]] = {}
                    env_vals: dict[str, str] = {}
                    env_file = base_dir / ".env"
                    if env_file.exists():
                        env_vals = {k: str(v).strip() for k, v in dotenv_values(env_file).items() if v is not None}

                    llm_checks = [
                        ("gemini", "gemini-3.5-flash-lite", "", "GEMINI_API_KEY", body.get("gemini_key")),
                        ("mistral", "mistral-medium-latest", "https://api.mistral.ai/v1", "MISTRAL_API_KEY", body.get("mistral_key")),
                        ("groq", "llama-3.1-8b-instant", "https://api.groq.com/openai/v1", "GROQ_API_KEY", body.get("groq_key")),
                    ]
                    for prov_kind, def_model, def_url, env_name, req_key in llm_checks:
                        raw_k = str(req_key or "").strip()
                        if not raw_k or _is_masked_secret(raw_k):
                            raw_k = env_vals.get(env_name, "") or os.getenv(env_name, "").strip()
                        if not raw_k:
                            results[prov_kind] = {
                                "status": "skipped",
                                "message": "Ключ не указан (можно оставить пустым, если работает основной ИИ).",
                            }
                            continue
                        t_res = test_llm_connection(
                            provider=prov_kind,
                            model=def_model,
                            api_key=raw_k,
                            base_url=def_url,
                            timeout_sec=12.0,
                        )
                        if not t_res.get("ok") and prov_kind != "gemini":
                            from job_radar.llm.router import classify_dead_key_error

                            is_dead_err, _ = classify_dead_key_error(str(t_res.get("error") or ""))
                            live = [] if is_dead_err else fetch_live_models(prov_kind, raw_k, base_url=def_url, timeout=8.0)
                            alt_m = pick_best_chat_model(live, exclude={def_model}) if live else None
                            if alt_m:
                                alt_t = test_llm_connection(
                                    provider=prov_kind,
                                    model=alt_m,
                                    api_key=raw_k,
                                    base_url=def_url,
                                    timeout_sec=12.0,
                                )
                                if alt_t.get("ok"):
                                    t_res = {**alt_t, "model": alt_m}
                        if t_res.get("ok"):
                            clear_dead_api_key(prov_kind, raw_k)
                            results[prov_kind] = {
                                "status": "ok",
                                "message": f"Работает ({t_res.get('model')}, {t_res.get('latency_ms', 0)} мс)",
                            }
                        else:
                            err_msg = str(t_res.get("error") or "проверьте ключ")
                            mark_dead_api_key(prov_kind, raw_k, err_msg, model=def_model)
                            results[prov_kind] = {
                                "status": "error",
                                "message": f"Не удалось подключиться: {err_msg}",
                            }

                    tg_tok = str(body.get("telegram_bot_token") or env_vals.get("TELEGRAM_BOT_TOKEN") or "").strip()
                    tg_cid = str(body.get("telegram_chat_id") or env_vals.get("TELEGRAM_CHAT_ID") or "").strip()
                    if not tg_tok:
                        results["telegram"] = {
                            "status": "skipped",
                            "message": "Токен бота не указан (уведомления в Telegram отключены).",
                        }
                    else:
                        me = _tg_get(tg_tok, "getMe")
                        if not me or not isinstance(me.get("result"), dict):
                            results["telegram"] = {
                                "status": "error",
                                "message": "Неверный Bot Token или нет доступа к api.telegram.org — проверь токен от @BotFather.",
                            }
                        else:
                            bot_uname = str(me["result"].get("username") or "")
                            if not tg_cid:
                                auto_cid, _ = _extract_chat_from_updates(_tg_get(tg_tok, "getUpdates?limit=20"))
                                if auto_cid:
                                    tg_cid = auto_cid
                            if not tg_cid:
                                results["telegram"] = {
                                    "status": "error",
                                    "message": f"Бот @{bot_uname} найден, но не указан Chat ID — открой бота, нажми /start и кликни «Найти мой чат».",
                                }
                            else:
                                results["telegram"] = {
                                    "status": "ok",
                                    "chat_id": tg_cid,
                                    "message": f"Бот @{bot_uname} подключён (Chat ID: {tg_cid})",
                                }

                    self._send_json({"ok": True, "results": results})
                except Exception as exc:
                    self._send_json({"error": _clean_error_for_ui(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/llm-models":
                try:
                    raw_provider = str(body.get("provider") or body.get("provider_label") or "gemini").strip()
                    raw_base_url = str(body.get("base_url") or "").strip()
                    kind = infer_provider_kind(raw_provider, raw_base_url)
                    api_key = _resolve_api_key_from_request(base_dir, body, kind)
                    models = fetch_live_models(kind, api_key, base_url=raw_base_url, timeout=8.0)
                    _append_log(f"[LLM] Загрузка списка моделей {kind}: найдено {len(models)}.")
                    self._send_json(
                        {
                            "ok": True,
                            "provider": kind,
                            "models": models,
                            "fallback_models": list(LLM_PROVIDER_CATALOG[kind]["models"]),
                        }
                    )
                except Exception as exc:
                    clean_err = _clean_error_for_ui(exc)
                    _append_log(f"[ERR] Ошибка загрузки моделей: {clean_err}")
                    self._send_json({"ok": False, "models": [], "error": clean_err}, HTTPStatus.OK)
                return

            if path == "/api/test-llm":
                try:
                    raw_provider = str(body.get("provider") or body.get("provider_label") or "gemini").strip()
                    raw_base_url = str(body.get("base_url") or "").strip()
                    kind = infer_provider_kind(raw_provider, raw_base_url)
                    model_name = (
                        DEFAULT_GEMINI_MODEL
                        if kind == "gemini"
                        else (str(body.get("model") or "").strip() or default_model_for_provider(kind))
                    )
                    api_key = _resolve_api_key_from_request(base_dir, body, kind)

                    result = test_llm_connection(
                        provider=kind,
                        model=model_name,
                        api_key=api_key,
                        base_url=raw_base_url,
                        timeout_sec=12.0,
                    )

                    # Если выбранная модель дала 404 / недоступна — автоматически пробуем живую модель с API
                    if not result.get("ok") and kind != "gemini":
                        err_low = str(result.get("error") or "").lower()
                        is_missing_model = any(
                            tok in err_low for tok in ("404", "недоступна", "не найдена", "not_found", "does not exist")
                        )
                        if is_missing_model:
                            live_models = fetch_live_models(kind, api_key, base_url=raw_base_url, timeout=8.0)
                            alt_model: str | None = pick_best_chat_model(live_models, exclude={model_name}) if live_models else None
                            if alt_model:
                                alt_res = test_llm_connection(
                                    provider=kind,
                                    model=alt_model,
                                    api_key=api_key,
                                    base_url=raw_base_url,
                                    timeout_sec=12.0,
                                )
                                if alt_res.get("ok"):
                                    result = {
                                        **alt_res,
                                        "ok": True,
                                        "auto_switched_model": alt_model,
                                        "previous_model": model_name,
                                        "live_models": live_models,
                                    }
                                    _append_log(
                                        f"[LLM] Модель {kind} ({model_name}) недоступна (404) — "
                                        f"автоматически подобрана рабочая {alt_model} за {alt_res.get('latency_ms', 0)} мс."
                                    )
                                    self._send_json(result)
                                    return

                    if result.get("ok"):
                        clear_dead_api_key(kind, api_key)
                        _append_log(
                            f"[LLM] Проверка {kind} ({model_name}) — OK за {result.get('latency_ms', 0)} мс."
                        )
                    else:
                        err_msg = str(result.get("error") or "")
                        mark_dead_api_key(kind, api_key, err_msg, model=model_name)
                        _append_log(f"[LLM] Проверка {kind} ({model_name}) — ошибка: {err_msg}")
                    self._send_json(result)
                except Exception as exc:
                    clean_err = _clean_error_for_ui(exc)
                    _append_log(f"[ERR] Ошибка проверки LLM: {clean_err}")
                    self._send_json({"ok": False, "error": clean_err}, HTTPStatus.OK)
                return

            if path == "/api/detect-chat":
                token = str(body.get("token") or "").strip()
                if not token:
                    msg = "Не указан Telegram Bot Token."
                    _append_log(f"[TG] {msg}")
                    self._send_json({"error": msg}, HTTPStatus.BAD_REQUEST)
                    return

                me = _tg_get(token, "getMe")
                if not me or not isinstance(me.get("result"), dict):
                    msg = "Не удалось проверить токен через getMe — проверь Bot Token и доступ к api.telegram.org."
                    _append_log(f"[TG] {msg}")
                    self._send_json({"chat_id": "", "bot_url": "", "message": msg})
                    return

                bot_user = str(me["result"].get("username") or "").strip()
                cid, uname = _extract_chat_from_updates(_tg_get(token, "getUpdates?limit=20"))
                if cid:
                    test_sent = False
                    send_err = ""
                    try:
                        resp = requests.post(
                            f"https://api.telegram.org/bot{token}/sendMessage",
                            json={"chat_id": cid, "text": f"Отклик v{__version__} подключён к этому чату!"},
                            timeout=10,
                        )
                        test_sent = bool(resp.ok)
                        if not test_sent:
                            send_err = f"HTTP {resp.status_code}"
                    except Exception as exc:
                        send_err = str(exc)

                    if test_sent:
                        msg = f"Chat ID найден: {cid}! Отправлено тестовое сообщение."
                        _append_log(
                            f"[TG] Chat ID определён: {cid}"
                            + (f" (@{uname})" if uname else "")
                            + " — тестовое сообщение отправлено."
                        )
                    else:
                        msg = f"Chat ID найден: {cid}, но тестовое сообщение не доставлено ({send_err})."
                        _append_log(f"[TG] {msg}")
                    self._send_json({"chat_id": cid, "username": uname, "test_sent": test_sent, "message": msg})
                else:
                    msg = (
                        f"Бот @{bot_user} найден, но нет сообщений. Открой https://t.me/{bot_user}, "
                        "нажми /start и снова кликни «Определить сам»."
                        if bot_user
                        else "Не найдено входящих сообщений в getUpdates — напиши боту /start и повтори."
                    )
                    _append_log(f"[TG] {msg}")
                    self._send_json(
                        {
                            "chat_id": "",
                            "bot_url": f"https://t.me/{bot_user}" if bot_user else "",
                            "message": msg,
                        }
                    )
                return

            if path == "/api/telegram/test":
                try:
                    env_vals = (
                        {k: str(v).strip() for k, v in dotenv_values(base_dir / ".env").items() if v is not None}
                        if (base_dir / ".env").exists()
                        else {}
                    )
                    token = str(body.get("token") or env_vals.get("TELEGRAM_BOT_TOKEN") or "").strip()
                    chat_id = str(body.get("chat_id") or env_vals.get("TELEGRAM_CHAT_ID") or "").strip()
                    if not token or not chat_id:
                        self._send_json(
                            {"ok": False, "error": "Укажите Telegram Bot Token и Chat ID."},
                            HTTPStatus.BAD_REQUEST,
                        )
                        return
                    resp = requests.post(
                        f"https://api.telegram.org/bot{token}/sendMessage",
                        json={
                            "chat_id": chat_id,
                            "text": f"Отклик v{__version__} · тестовое уведомление доставлено.",
                        },
                        timeout=10,
                    )
                    if resp.ok:
                        _append_log("[TG] Тестовое сообщение отправлено.")
                        self._send_json({"ok": True, "message": "Тестовое сообщение отправлено в Telegram."})
                    else:
                        self._send_json(
                            {"ok": False, "error": f"Telegram API вернул HTTP {resp.status_code}."},
                            HTTPStatus.BAD_REQUEST,
                        )
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/ai-setup/start":
                task_id = _create_ai_task(
                    _AI_SETUP_STEP_TEXTS,
                    initial_stage=_AI_SETUP_STEP_TEXTS[0],
                    initial_percent=10,
                )
                threading.Thread(
                    target=_run_ai_setup_worker,
                    args=(task_id, base_dir, body, _append_log),
                    daemon=True,
                ).start()
                self._send_json({"task_id": task_id})
                return

            if path == "/api/tg-channels/start":
                task_id = _create_ai_task(
                    _TG_DISCOVERY_STEP_TEXTS,
                    initial_stage=_TG_DISCOVERY_STEP_TEXTS[0],
                    initial_percent=15,
                )
                threading.Thread(
                    target=_run_tg_discovery_worker,
                    args=(task_id, base_dir, body, _append_log),
                    daemon=True,
                ).start()
                self._send_json({"task_id": task_id})
                return

            if path == "/api/import-resume":
                try:
                    filename = str(body.get("filename") or "resume.txt")
                    raw_bytes = base64.b64decode(str(body.get("content_b64") or ""))
                    lang = "en" if str(body.get("language") or "ru") == "en" else "ru"
                    custom_instr = str(body.get("custom_instructions") or "").strip()
                    settings = load_runtime_settings(config_path=base_dir / "config.yaml", base_dir=base_dir)
                    router = LLMRouter.from_config(settings.config.llm)
                    if not router.is_available:
                        raise RuntimeError("Сначала введи API-ключ нейросети на вкладке 1.")
                    _append_log(f"[AI] Разбираю резюме {filename}...")
                    text = extract_resume_bytes(filename, raw_bytes)
                    irrelevant_examples = _load_irrelevant_examples_safe(base_dir)
                    analysis = analyze_resume_with_advice(
                        router,
                        text,
                        language=lang,
                        custom_instructions=custom_instr,
                        irrelevant_examples=irrelevant_examples,
                    )
                    _append_log(
                        f"[AI] Профиль «{analysis.profile.name}» заполнен! "
                        f"Улучшений резюме: {len(analysis.resume_rewrites)}, правок: {len(analysis.suggested_edits)}."
                    )
                    self._send_json(
                        {
                            "profile": analysis.profile.model_dump(mode="json"),
                            "auto_applied": analysis.auto_applied,
                            "resume_rewrites": [rw.model_dump(mode="json") for rw in analysis.resume_rewrites],
                            "improved_resume_md": analysis.improved_resume_md,
                            "resume_advice": analysis.resume_advice,
                            "suggested_edits": [e.model_dump(mode="json") for e in analysis.suggested_edits],
                        }
                    )
                except Exception as exc:
                    clean_err = _clean_error_for_ui(exc)
                    _append_log(f"[ERR] Ошибка импорта резюме: {clean_err}")
                    self._send_json({"error": clean_err}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/ai-review-profile":
                try:
                    lang = "en" if str(body.get("language") or "ru") == "en" else "ru"
                    settings = load_runtime_settings(config_path=base_dir / "config.yaml", base_dir=base_dir)
                    router = LLMRouter.from_config(settings.config.llm)
                    if not router.is_available:
                        raise RuntimeError("Сначала введи API-ключ нейросети на вкладке 1.")
                    _append_log("[AI] Анализирую текущие поля профиля и пожелания...")
                    prof_id = str(body.get("profile_id") or "").strip() or None
                    irrelevant_examples = _load_irrelevant_examples_safe(base_dir, prof_id)
                    review = review_profile_with_ai(
                        router,
                        body,
                        language=lang,
                        irrelevant_examples=irrelevant_examples,
                    )
                    _append_log(
                        f"[AI] Рекомендации готовы: улучшений {len(review.resume_rewrites)}, "
                        f"советов {len(review.resume_advice)}, правок формы {len(review.suggested_edits)}."
                    )
                    self._send_json(
                        {
                            "auto_applied": review.auto_applied,
                            "facts": review.facts.model_dump(mode="json"),
                            "resume_rewrites": [rw.model_dump(mode="json") for rw in review.resume_rewrites],
                            "improved_resume_md": review.improved_resume_md,
                            "resume_advice": review.resume_advice,
                            "suggested_edits": [e.model_dump(mode="json") for e in review.suggested_edits],
                        }
                    )
                except Exception as exc:
                    clean_err = _clean_error_for_ui(exc)
                    _append_log(f"[ERR] Ошибка AI-ревью профиля: {clean_err}")
                    self._send_json({"error": clean_err}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/run":
                with log_lock:
                    if run_state["running"]:
                        self._send_json({"message": "Запуск уже выполняется - дождитесь завершения."})
                        return
                    run_state["running"] = True
                dry_run = bool(body.get("dry_run", False))
                limit_val = body.get("limit")
                limit = int(limit_val) if limit_val is not None else None
                target_val = body.get("target_matches")
                target_matches = int(target_val) if target_val is not None else None
                run_all_active = bool(body.get("run_all_active", False))
                raw_req_pid = str(body.get("profile_id") or "").strip()
                if run_all_active or raw_req_pid in ("", "__all__", "all", "*"):
                    requested_profile_id = None
                else:
                    requested_profile_id = sanitize_profile_id(raw_req_pid) or None
                scope_note = "все активные профили" if requested_profile_id is None else f"профиль {requested_profile_id}"
                if dry_run and target_matches:
                    lbl = f"Тестовый прогон ({target_matches} подходящих, {scope_note}, dry-run)"
                elif dry_run:
                    lbl = f"Тестовый прогон (limit={limit}, {scope_note})"
                else:
                    lbl = f"Боевой запуск ({scope_note})"
                _append_log(f"=== {lbl} запущен... ===")

                def _worker() -> None:
                    handler = _ListLogHandler(logs, log_lock)
                    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))
                    root_logger = logging.getLogger()
                    root_logger.setLevel(logging.INFO)
                    root_logger.addHandler(handler)
                    try:
                        settings = load_runtime_settings(config_path=base_dir / "config.yaml", base_dir=base_dir)
                        all_known_ids = {p.id for p in settings.config.profiles}
                        prof_filter = requested_profile_id if (requested_profile_id and requested_profile_id in all_known_ids) else None
                        summary_report = run_pipeline(
                            settings,
                            profile_filter=prof_filter,
                            dry_run=dry_run,
                            limit=limit,
                            target_matches=target_matches,
                            run_mode="manual",
                        )
                        _append_log(f"=== {lbl} завершён! Отчёты в папке output/ ===")
                        if not dry_run and isinstance(summary_report, dict):
                            try:
                                from desktop.notifications import notify_collection_finished

                                prof_summaries = summary_report.get("profiles") or {}
                                new_matches = sum(
                                    int(rep.get("matched") or 0)
                                    for rep in prof_summaries.values()
                                    if isinstance(rep, dict)
                                )
                                active_prof = next(
                                    (
                                        p
                                        for p in settings.config.profiles
                                        if (prof_filter and p.id == prof_filter) or (not prof_filter and p.enabled)
                                    ),
                                    settings.config.profiles[0] if settings.config.profiles else None,
                                )
                                want_desktop = bool(
                                    getattr(active_prof, "notify_desktop", getattr(settings.config, "notify_desktop", True))
                                )
                                want_sound = bool(
                                    getattr(active_prof, "notify_sound", getattr(settings.config, "notify_sound", False))
                                )
                                notify_collection_finished(
                                    new_matches_count=new_matches,
                                    notify_desktop=want_desktop,
                                    play_sound=want_sound,
                                )
                            except Exception:
                                pass
                    except Exception as exc:
                        _append_log(f"[ERR] Ошибка запуска: {exc}")
                    finally:
                        root_logger.removeHandler(handler)
                        with log_lock:
                            run_state["running"] = False

                threading.Thread(target=_worker, daemon=True).start()
                self._send_json({"message": f"{lbl} запущен! Смотри лог на вкладке «3. Запуск»."})
                return

            if path == "/api/learning-rules":
                try:
                    req_pid = sanitize_profile_id(str(body.get("profile_id") or ""))
                    if not req_pid:
                        req_pid = load_gui_state(base_dir).profile_id
                    rule_text = str(body.get("rule_text") or "").strip()
                    scope = str(body.get("scope") or "all").strip().lower()
                    if scope not in VALID_LEARNING_SCOPES:
                        scope = "all"
                    src_vid = body.get("source_vacancy_id")
                    enabled = _parse_bool(body.get("enabled"), True)
                    db_inst, _ = _resolve_db_and_output(base_dir)
                    created = db_inst.add_learning_rule(
                        req_pid,
                        rule_text,
                        scope=scope,
                        source_vacancy_id=(int(src_vid) if (src_vid is not None and str(src_vid).isdigit()) else None),
                        enabled=enabled,
                    )
                    _sync_db_learning_rules_to_profile_yaml(base_dir, req_pid, db_inst)
                    _append_log(f"[LEARN] Добавлено правило ({scope}): {rule_text[:80]}")
                    self._send_json(
                        {
                            "ok": True,
                            "rule": created,
                            "rules": db_inst.list_learning_rules(req_pid, limit=100),
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/learning-rules/update":
                try:
                    rule_id = int(body.get("id") or 0)
                    if rule_id <= 0:
                        raise ValueError("Не указан id правила обучения.")
                    rule_text = str(body["rule_text"]).strip() if "rule_text" in body and body["rule_text"] is not None else None
                    scope = str(body["scope"]).strip().lower() if "scope" in body and body["scope"] is not None else None
                    enabled = _parse_bool(body["enabled"], True) if "enabled" in body and body["enabled"] is not None else None
                    db_inst, _ = _resolve_db_and_output(base_dir)
                    updated_rule = db_inst.update_learning_rule(
                        rule_id,
                        rule_text=rule_text,
                        scope=scope,
                        enabled=enabled,
                    )
                    if updated_rule is None:
                        self._send_json({"error": "Правило не найдено."}, HTTPStatus.NOT_FOUND)
                        return
                    pid = str(updated_rule.get("profile_id") or "")
                    _sync_db_learning_rules_to_profile_yaml(base_dir, pid, db_inst)
                    self._send_json(
                        {
                            "ok": True,
                            "rule": updated_rule,
                            "rules": db_inst.list_learning_rules(pid, limit=100),
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/learning-rules/delete":
                try:
                    rule_id = int(body.get("id") or 0)
                    if rule_id <= 0:
                        raise ValueError("Не указан id правила обучения.")
                    req_pid = sanitize_profile_id(str(body.get("profile_id") or ""))
                    db_inst, _ = _resolve_db_and_output(base_dir)
                    existing_rules = db_inst.list_learning_rules(limit=200)
                    owner_pid = next((str(r["profile_id"]) for r in existing_rules if int(r["id"]) == rule_id), req_pid)
                    deleted = db_inst.delete_learning_rule(rule_id)
                    if not deleted:
                        self._send_json({"error": "Правило не найдено."}, HTTPStatus.NOT_FOUND)
                        return
                    if owner_pid:
                        _sync_db_learning_rules_to_profile_yaml(base_dir, owner_pid, db_inst)
                    _append_log(f"[LEARN] Удалено правило #{rule_id}")
                    self._send_json(
                        {
                            "ok": True,
                            "rules": db_inst.list_learning_rules(owner_pid or None, limit=100),
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/learning-rules/reflect":
                try:
                    req_pid = sanitize_profile_id(str(body.get("profile_id") or ""))
                    if not req_pid:
                        req_pid = load_gui_state(base_dir).profile_id
                    db_inst, _ = _resolve_db_and_output(base_dir)
                    profile, router, _ = _resolve_profile_and_router(base_dir, req_pid, require_llm=True)
                    _append_log(f"[LEARN] Осмысление истории решений профиля «{profile.name}»...")
                    res = run_auto_reflection(
                        db_inst,
                        profile,
                        router,
                        on_rules_changed=lambda: _sync_db_learning_rules_to_profile_yaml(
                            base_dir, profile.id, db_inst
                        ),
                    )
                    _append_log(
                        f"[LEARN] Рефлексия: +{len(res.get('rules_added') or [])}, "
                        f"~{len(res.get('rules_updated') or [])} | {res.get('summary') or ''}"
                    )
                    self._send_json(
                        {
                            **res,
                            "rules": db_inst.list_learning_rules(profile.id, limit=100),
                            "unreflected_feedback_count": db_inst.get_unreflected_feedback_count(profile.id),
                            "auto_reflection_threshold": AUTO_REFLECTION_THRESHOLD,
                        }
                    )
                except Exception as exc:
                    clean_err = _clean_error_for_ui(exc)
                    _append_log(f"[ERR] Ошибка осмысления решений: {clean_err}")
                    self._send_json({"error": clean_err}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/learning-rules/ingest-critique":
                try:
                    critique_text = str(body.get("critique_text") or "").strip()
                    scope_hint = str(body.get("scope") or "").strip().lower()
                    if scope_hint in ("scoring", "audit", "letter") and critique_text:
                        scope_names = {"scoring": "скоринг", "audit": "аудит компании", "letter": "письма отклика"}
                        critique_text = f"[Целевая область: {scope_names[scope_hint]}]\n{critique_text}"
                    req_pid = sanitize_profile_id(str(body.get("profile_id") or ""))
                    db_inst, _ = _resolve_db_and_output(base_dir)

                    vac_record: dict[str, Any] | None = None
                    if body.get("vacancy_id") is not None or body.get("id") is not None or body.get("url"):
                        _, _, vac_record = _resolve_or_upsert_vacancy(base_dir, body, persist=False)
                        if vac_record and not req_pid:
                            req_pid = sanitize_profile_id(str(vac_record.get("profile_id") or ""))

                    if not req_pid:
                        req_pid = load_gui_state(base_dir).profile_id

                    profile, router, _ = _resolve_profile_and_router(base_dir, req_pid, require_llm=True)
                    _append_log(f"[LEARN] Импорт разбора ошибок от AI для профиля «{profile.name}»...")
                    res = ingest_critique(
                        db_inst,
                        profile,
                        router,
                        critique_text=critique_text,
                        vacancy=vac_record,
                        on_rules_changed=lambda: _sync_db_learning_rules_to_profile_yaml(
                            base_dir, profile.id, db_inst
                        ),
                    )
                    _append_log(
                        f"[LEARN] Разбор усвоен: +{len(res.get('rules_added') or [])}, "
                        f"~{len(res.get('rules_updated') or [])} | {res.get('summary') or ''}"
                    )
                    self._send_json(
                        {
                            "ok": True,
                            "summary": res["summary"],
                            "rules_added": res["rules_added"],
                            "rules_updated": res["rules_updated"],
                            "active_rules": res["active_rules"],
                            "rules": db_inst.list_learning_rules(profile.id, limit=100),
                        }
                    )
                except Exception as exc:
                    clean_err = _clean_error_for_ui(exc)
                    _append_log(f"[ERR] Ошибка импорта разбора: {clean_err}")
                    self._send_json({"error": clean_err}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/letter-examples/delete":
                try:
                    ex_id = int(body.get("id") or 0)
                    if ex_id <= 0:
                        raise ValueError("Не указан id эталонного письма.")
                    req_pid = sanitize_profile_id(str(body.get("profile_id") or ""))
                    if not req_pid:
                        req_pid = load_gui_state(base_dir).profile_id
                    db_inst, _ = _resolve_db_and_output(base_dir)
                    deleted = db_inst.delete_letter_example(ex_id)
                    if not deleted:
                        self._send_json({"error": "Эталонное письмо не найдено."}, HTTPStatus.NOT_FOUND)
                        return
                    _append_log(f"[LEARN] Удалено эталонное письмо #{ex_id}")
                    self._send_json(
                        {
                            "ok": True,
                            "letter_examples": db_inst.list_letter_examples(req_pid, limit=50),
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/companies/blacklist":
                try:
                    req_pid = sanitize_profile_id(str(body.get("profile_id") or ""))
                    comp_raw = str(body.get("company") or "").strip()
                    mode = str(body.get("mode") or "")
                    db_inst, _, vac_record = _resolve_or_upsert_vacancy(base_dir, body, persist=False)
                    if not comp_raw and vac_record:
                        comp_raw = str(vac_record.get("company") or "").strip()
                    if not req_pid:
                        req_pid = sanitize_profile_id(str((vac_record or {}).get("profile_id") or "")) or load_gui_state(base_dir).profile_id
                    if not comp_raw or comp_raw.lower() in ("не указана", "не указано", "unknown"):
                        raise ValueError("Укажи реальное название компании для добавления в чёрный список.")

                    bl_list, skipped_cnt = _add_company_to_profile_blacklist(base_dir, req_pid, comp_raw, db_inst)
                    _append_log(f"[BL] Компания «{comp_raw}» добавлена в ЧС профиля '{req_pid}' (скрыто new-вакансий: {skipped_cnt})")
                    view = _query_vacancies_view(base_dir, mode=mode)
                    self._send_json(
                        {
                            "ok": True,
                            "company": comp_raw,
                            "profile_id": req_pid,
                            "company_blacklist": bl_list,
                            "skipped_count": skipped_cnt,
                            "counts": view["counts"],
                            "new_matching_count": view["new_matching_count"],
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/companies/unblacklist":
                try:
                    req_pid = sanitize_profile_id(str(body.get("profile_id") or "")) or load_gui_state(base_dir).profile_id
                    comp_raw = str(body.get("company") or "").strip()
                    if not comp_raw:
                        raise ValueError("Не указано название компании.")
                    db_inst, _ = _resolve_db_and_output(base_dir)
                    bl_list = _remove_company_from_profile_blacklist(base_dir, req_pid, comp_raw, db_inst)
                    _append_log(f"[BL] Компания «{comp_raw}» удалена из ЧС профиля '{req_pid}'")
                    self._send_json(
                        {
                            "ok": True,
                            "company": comp_raw,
                            "profile_id": req_pid,
                            "company_blacklist": bl_list,
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/vacancies/rescore-borderline":
                try:
                    req_pid = sanitize_profile_id(str(body.get("profile_id") or ""))
                    if not req_pid:
                        req_pid = load_gui_state(base_dir).profile_id
                    min_border = int(body.get("min_border") if body.get("min_border") is not None else 35)
                    max_border = int(body["max_border"]) if body.get("max_border") is not None else None
                    limit_val = int(body["limit"]) if body.get("limit") is not None else None
                    run_async = _parse_bool(body.get("async"), False)

                    cfg_path = base_dir / "config.yaml"
                    if not cfg_path.exists():
                        raise RuntimeError("Сначала сохрани настройки профиля и API-ключ на вкладках 1–2.")
                    settings = load_runtime_settings(config_path=cfg_path, base_dir=base_dir)

                    if run_async:
                        task_id = _create_ai_task(
                            ["Подготовка выборки пограничных вакансий", "Переоценка через движок v4.0", "Сохранение результатов в БД"],
                            "Запускаю переоценку пограничных вакансий...",
                            initial_percent=5,
                        )

                        def _rescore_worker() -> None:
                            try:
                                _update_ai_task(task_id, percent=10, stage="Собираю пограничные вакансии...", active_step=1)

                                def _on_prog(done: int, total: int, stage_txt: str) -> None:
                                    pct = 12 + int((done / max(1, total)) * 84) if total > 0 else 95
                                    _update_ai_task(task_id, percent=pct, stage=stage_txt, active_step=1)

                                res = rescore_borderline_vacancies(
                                    settings,
                                    profile_id=req_pid,
                                    min_border=min_border,
                                    max_border=max_border,
                                    limit=limit_val,
                                    progress_cb=_on_prog,
                                )
                                _append_log(
                                    f"[RESCORE] Переоценено {res['rescored_count']}, "
                                    f"поднялись в >={res['max_border']}: {res['promoted_count']}, "
                                    f"упали: {res['demoted_count']}"
                                )
                                _update_ai_task(
                                    task_id,
                                    percent=100,
                                    stage=f"Переоценено {res['rescored_count']}, поднялись в >={res['max_border']}: {res['promoted_count']}",
                                    status="done",
                                    result=res,
                                )
                            except Exception as w_exc:
                                clean_err = _clean_error_for_ui(w_exc)
                                _append_log(f"[ERR] Ошибка переоценки пограничных: {clean_err}")
                                _update_ai_task(task_id, stage=f"Ошибка: {clean_err}", status="error", error=clean_err)

                        threading.Thread(target=_rescore_worker, name=f"rescore-{req_pid}", daemon=True).start()
                        self._send_json({"ok": True, "task_id": task_id})
                        return

                    res = rescore_borderline_vacancies(
                        settings,
                        profile_id=req_pid,
                        min_border=min_border,
                        max_border=max_border,
                        limit=limit_val,
                    )
                    _append_log(
                        f"[RESCORE] Переоценено {res['rescored_count']}, "
                        f"поднялись в >={res['max_border']}: {res['promoted_count']}"
                    )
                    self._send_json(res)
                except Exception as exc:
                    clean_err = _clean_error_for_ui(exc)
                    _append_log(f"[ERR] Ошибка переоценки пограничных: {clean_err}")
                    self._send_json({"error": clean_err}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/vacancies/feedback":
                try:
                    user_status = str(body.get("user_status") or "").strip()
                    if user_status == "skipped":
                        user_status = "irrelevant"
                    if user_status not in VALID_USER_STATUSES:
                        raise ValueError(
                            f"Недопустимый статус '{user_status}'. Допустимые: {', '.join(VALID_USER_STATUSES)}"
                        )
                    feedback_reason_raw = body.get("feedback_reason")
                    feedback_reason = str(feedback_reason_raw) if feedback_reason_raw is not None else None
                    mode = str(body.get("mode") or "")

                    db_inst, _, vac_record = _resolve_or_upsert_vacancy(base_dir, body, persist=True)
                    if vac_record is None:
                        self._send_json({"error": "Вакансия не найдена."}, HTTPStatus.NOT_FOUND)
                        return

                    updated = db_inst.update_user_feedback(
                        int(vac_record["id"]),
                        user_status,
                        feedback_reason=feedback_reason,
                    )
                    if updated is None:
                        self._send_json({"error": "Не удалось обновить статус вакансии."}, HTTPStatus.NOT_FOUND)
                        return

                    r_pid = str(updated.get("profile_id") or load_gui_state(base_dir).profile_id).strip()
                    saved_rule: dict[str, Any] | None = None
                    rule_txt = str(body.get("learning_rule_text") or "").strip()
                    save_rule_flag = _parse_bool(body.get("save_learning_rule"), bool(rule_txt))
                    if rule_txt and save_rule_flag:
                        r_scope = str(body.get("learning_rule_scope") or "all").strip().lower()
                        if r_scope not in VALID_LEARNING_SCOPES:
                            r_scope = "all"
                        saved_rule = db_inst.add_learning_rule(
                            r_pid,
                            rule_txt,
                            scope=r_scope,
                            source_vacancy_id=int(updated["id"]),
                            enabled=True,
                            origin="manual",
                        )
                        _sync_db_learning_rules_to_profile_yaml(base_dir, r_pid, db_inst)
                        _append_log(f"[LEARN] Сохранено правило из «Мимо» ({r_scope}): {rule_txt[:80]}")

                    unreflected_cnt = db_inst.get_unreflected_feedback_count(r_pid)
                    auto_reflect_started = False
                    if unreflected_cnt >= AUTO_REFLECTION_THRESHOLD:
                        try:
                            prof_bg, router_bg, _ = _resolve_profile_and_router(base_dir, r_pid, require_llm=False)
                            auto_reflect_started = maybe_trigger_auto_reflection_async(
                                db_inst,
                                prof_bg,
                                router_bg,
                                on_rules_changed=lambda: _sync_db_learning_rules_to_profile_yaml(
                                    base_dir, prof_bg.id, db_inst
                                ),
                            )
                            if auto_reflect_started:
                                _append_log(
                                    f"[LEARN] Запущена фоновая авто-рефлексия по {unreflected_cnt} новым решениям..."
                                )
                        except Exception:
                            auto_reflect_started = False

                    reason_note = f" ({feedback_reason.strip()})" if (feedback_reason and feedback_reason.strip()) else ""
                    _append_log(
                        f"[VAC] {updated.get('title', '')[:50]} -> {USER_STATUS_LABELS.get(user_status, user_status)}{reason_note}"
                    )
                    view = _query_vacancies_view(base_dir, mode=mode)
                    self._send_json(
                        {
                            "ok": True,
                            "vacancy": updated,
                            "learning_rule": saved_rule,
                            "unreflected_feedback_count": unreflected_cnt,
                            "auto_reflection_threshold": AUTO_REFLECTION_THRESHOLD,
                            "auto_reflection_triggered": auto_reflect_started,
                            "counts": view["counts"],
                            "new_matching_count": view["new_matching_count"],
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/vacancies/dialog":
                try:
                    dialog_log = str(body.get("dialog_log") or "")
                    user_notes = str(body.get("user_notes") or "")

                    db_inst, _, vac_record = _resolve_or_upsert_vacancy(base_dir, body, persist=True)
                    if vac_record is None:
                        self._send_json({"error": "Вакансия не найдена."}, HTTPStatus.NOT_FOUND)
                        return

                    updated = db_inst.update_vacancy_dialog(int(vac_record["id"]), dialog_log, user_notes)
                    if updated is None:
                        self._send_json({"error": "Не удалось сохранить диалог."}, HTTPStatus.NOT_FOUND)
                        return
                    _append_log(f"[VAC] Сохранён диалог и заметки: {updated.get('title', '')[:50]}")
                    self._send_json({"ok": True, "vacancy": updated})
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/vacancies/export-gemini":
                try:
                    _, _, vac_record = _resolve_or_upsert_vacancy(base_dir, body, persist=False)
                    if vac_record is None:
                        self._send_json({"error": "Вакансия для экспорта не найдена."}, HTTPStatus.NOT_FOUND)
                        return

                    merged_vac = dict(vac_record)
                    if body.get("dialog_log") is not None:
                        merged_vac["dialog_log"] = str(body.get("dialog_log") or "")
                    if body.get("user_notes") is not None:
                        merged_vac["user_notes"] = str(body.get("user_notes") or "")

                    gui_state = load_gui_state(base_dir)
                    md, filename = build_gemini_brief(gui_state, merged_vac)
                    self._send_json({"ok": True, "markdown": md, "filename": filename})
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path in ("/api/vacancies/deep-check", "/api/vacancies/audit"):
                try:
                    db_inst, _, vac_record = _resolve_or_upsert_vacancy(base_dir, body, persist=True)
                    if vac_record is None:
                        self._send_json({"error": "Вакансия для проверки не найдена."}, HTTPStatus.NOT_FOUND)
                        return

                    cfg_path = base_dir / "config.yaml"
                    if not cfg_path.exists():
                        raise RuntimeError("Сначала сохрани настройки профиля и API-ключ на вкладках 1–2.")
                    settings = load_runtime_settings(config_path=cfg_path, base_dir=base_dir)
                    router = LLMRouter.from_config(settings.config.llm)
                    if not router.is_available:
                        raise RuntimeError("Сначала введи API-ключ нейросети на вкладке 1.")

                    prof_id = str(vac_record.get("profile_id") or "").strip().lower()
                    profile = next(
                        (p for p in settings.config.profiles if p.id == prof_id),
                        next((p for p in settings.config.profiles if p.enabled), settings.config.profiles[0]),
                    )
                    _append_log(f"[AUDIT] Глубокая проверка вакансии: {str(vac_record.get('title') or '')[:55]}...")
                    active_rules = db_inst.list_learning_rules(profile.id, enabled_only=True, limit=20)
                    golden_examples = db_inst.list_letter_examples(profile.id, limit=30)
                    audit_res = audit_vacancy(
                        vac_record,
                        profile,
                        router,
                        settings=settings,
                        learning_rules=active_rules,
                        letter_examples=golden_examples,
                    )
                    hydrated_desc = audit_res.pop("_hydrated_description", None)
                    updated = db_inst.update_deep_audit(
                        int(vac_record["id"]),
                        audit_res,
                        description=hydrated_desc,
                    )
                    _append_log(
                        f"[AUDIT] Готово: {str(vac_record.get('title') or '')[:50]} -> "
                        f"{audit_res.get('verdict_label')} ({audit_res.get('verdict')})"
                    )
                    self._send_json({"ok": True, "audit": audit_res, "vacancy": updated})
                except Exception as exc:
                    clean_err = _clean_error_for_ui(exc)
                    _append_log(f"[ERR] Ошибка глубокой проверки: {clean_err}")
                    self._send_json({"error": clean_err}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/vacancies/apply-letter":
                try:
                    raw_letter = body.get("cover_letter")
                    allow_empty = bool(body.get("allow_empty", False))
                    cover_letter = str(raw_letter or "").replace("\r\n", "\n").replace("\r", "\n").strip()
                    if not cover_letter and not allow_empty:
                        raise ValueError("Текст сопроводительного письма пуст.")

                    db_inst, _, vac_record = _resolve_or_upsert_vacancy(base_dir, body, persist=True)
                    if vac_record is None:
                        self._send_json({"error": "Вакансия не найдена."}, HTTPStatus.NOT_FOUND)
                        return

                    prof_for_check: ProfileConfig | None = None
                    try:
                        cfg_p = base_dir / "config.yaml"
                        if cfg_p.exists():
                            rt_chk = load_runtime_settings(config_path=cfg_p, base_dir=base_dir)
                            vpid = str(vac_record.get("profile_id") or "").strip().lower()
                            prof_for_check = next(
                                (p for p in rt_chk.config.profiles if p.id == vpid),
                                rt_chk.config.profiles[0] if rt_chk.config.profiles else None,
                            )
                    except Exception:
                        prof_for_check = None
                    manual_warnings = _compute_manual_letter_warnings(
                        cover_letter,
                        profile=prof_for_check,
                        vacancy_description=str(vac_record.get("description") or ""),
                    )

                    updated = db_inst.set_vacancy_cover_letter(
                        int(vac_record["id"]),
                        cover_letter,
                        letter_warnings=manual_warnings,
                        cover_letter_model=(str(body.get("cover_letter_model") or "").strip() or None),
                    )
                    if updated is None:
                        self._send_json({"error": "Не удалось обновить письмо."}, HTTPStatus.NOT_FOUND)
                        return
                    if not body.get("silent"):
                        _append_log(f"[VAC] Обновлён черновик письма: {str(updated.get('title') or '')[:50]}")
                    self._send_json({"ok": True, "vacancy": updated})
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/vacancies/learn-from-letter":
                try:
                    golden_letter = str(body.get("golden_letter") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
                    if not golden_letter:
                        raise ValueError("Передай текст эталонного письма (golden_letter).")
                    db_inst, _, vac_record = _resolve_or_upsert_vacancy(base_dir, body, persist=True)
                    if vac_record is None:
                        self._send_json({"error": "Вакансия не найдена."}, HTTPStatus.NOT_FOUND)
                        return

                    prof_id = str(vac_record.get("profile_id") or "").strip().lower()
                    profile, router, _ = _resolve_profile_and_router(base_dir, prof_id, require_llm=False)
                    _append_log(f"[LEARN] Обучение на эталонном письме: {str(vac_record.get('title') or '')[:50]}...")
                    res = learn_from_letter_diff(
                        db_inst,
                        profile,
                        router,
                        vacancy=vac_record,
                        golden_letter=golden_letter,
                        on_rules_changed=lambda: _sync_db_learning_rules_to_profile_yaml(
                            base_dir, profile.id, db_inst
                        ),
                    )
                    updated_vac = db_inst.get_vacancy_by_id(int(vac_record["id"]))
                    _append_log(
                        f"[LEARN] Эталон #{res['saved_example_id']} сохранён "
                        f"(+{len(res.get('rules_added') or [])} / ~{len(res.get('rules_updated') or [])} правил): "
                        f"{res.get('learned_summary') or ''}"
                    )
                    self._send_json(
                        {
                            "ok": True,
                            "saved_example_id": res["saved_example_id"],
                            "example": res["example"],
                            "learned_summary": res["learned_summary"],
                            "rules_added": res["rules_added"],
                            "rules_updated": res["rules_updated"],
                            "active_rules": res["active_rules"],
                            "rules": db_inst.list_learning_rules(profile.id, limit=100),
                            "letter_examples": db_inst.list_letter_examples(profile.id, limit=50),
                            "vacancy": updated_vac,
                        }
                    )
                except Exception as exc:
                    clean_err = _clean_error_for_ui(exc)
                    _append_log(f"[ERR] Ошибка обучения на письме: {clean_err}")
                    self._send_json({"error": clean_err}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/vacancies/generate-letter":
                try:
                    db_inst, _, vac_record = _resolve_or_upsert_vacancy(base_dir, body, persist=True)
                    if vac_record is None:
                        self._send_json({"error": "Вакансия не найдена."}, HTTPStatus.NOT_FOUND)
                        return

                    cfg_path = base_dir / "config.yaml"
                    if not cfg_path.exists():
                        raise RuntimeError("Сначала сохрани настройки и ключ нейросети на вкладке 1.")
                    settings = load_runtime_settings(config_path=cfg_path, base_dir=base_dir)
                    router = LLMRouter.from_config(settings.config.llm)
                    if not router.is_available:
                        raise RuntimeError("Сначала введи API-ключ нейросети на вкладке 1.")

                    prof_id = str(vac_record.get("profile_id") or "").strip().lower()
                    profile = next(
                        (p for p in settings.config.profiles if p.id == prof_id),
                        next((p for p in settings.config.profiles if p.enabled), settings.config.profiles[0]),
                    )
                    is_regen = bool(body.get("regenerate", False))
                    style_hint = str(body.get("style_hint") or "").strip()
                    if is_regen and not style_hint:
                        style_hint = (
                            "свежая живая формулировка (800–1600 символов, с разбивкой на абзацы и списками), "
                            "адресный подбор 2–3 самых релевантных проектов из базы и закрытие всех условий из конца вакансии"
                        )

                    act_lbl = "Перегенерация" if is_regen else "Генерация"
                    _append_log(f"[LETTER] {act_lbl} письма: {str(vac_record.get('title') or '')[:55]}...")
                    active_rules = db_inst.list_learning_rules(profile.id, enabled_only=True, limit=20)
                    golden_examples = db_inst.list_letter_examples(profile.id, limit=30)
                    gen = generate_cover_letter_for_vacancy(
                        vac_record,
                        profile,
                        router,
                        settings=settings,
                        style_hint=style_hint,
                        learning_rules=active_rules,
                        letter_examples=golden_examples,
                    )
                    letter_txt = str(gen.get("cover_letter") or "").strip()
                    if not letter_txt:
                        raise RuntimeError("Модель вернула пустой текст письма.")

                    updated = db_inst.set_vacancy_cover_letter(
                        int(vac_record["id"]),
                        letter_txt,
                        has_apply_checklist=bool(gen.get("has_apply_checklist")),
                        apply_checklist=list(gen.get("apply_checklist") or []),
                        letter_warnings=list(gen.get("letter_warnings") or []),
                        description=gen.get("hydrated_description"),
                        cover_letter_model=str(gen.get("llm_model") or "").strip(),
                        is_bot_draft=True,
                    )
                    _append_log(
                        f"[LETTER] Готово ({gen.get('llm_model', '')}, редактор: {gen.get('editor_passes', 0)}): "
                        f"{str(vac_record.get('title') or '')[:45]}"
                    )
                    self._send_json(
                        {
                            "ok": True,
                            "cover_letter": letter_txt,
                            "cover_letter_model": str(gen.get("llm_model") or ""),
                            "editor_passes": int(gen.get("editor_passes") or 0),
                            "violations_caught": list(gen.get("initial_violations") or []),
                            "letter_warnings": list(gen.get("letter_warnings") or []),
                            "has_apply_checklist": bool(gen.get("has_apply_checklist")),
                            "apply_checklist": list(gen.get("apply_checklist") or []),
                            "vacancy": updated,
                        }
                    )
                except Exception as exc:
                    clean_err = _clean_error_for_ui(exc)
                    _append_log(f"[ERR] Ошибка генерации письма: {clean_err}")
                    self._send_json({"error": clean_err}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/vacancies/generate-followup":
                try:
                    db_inst, _, vac_record = _resolve_or_upsert_vacancy(base_dir, body, persist=True)
                    if vac_record is None:
                        self._send_json({"error": "Вакансия не найдена."}, HTTPStatus.NOT_FOUND)
                        return

                    cfg_path = base_dir / "config.yaml"
                    if not cfg_path.exists():
                        raise RuntimeError("Сначала сохрани настройки и ключ нейросети на вкладке 1.")
                    settings = load_runtime_settings(config_path=cfg_path, base_dir=base_dir)
                    router = LLMRouter.from_config(settings.config.llm)
                    if not router.is_available:
                        raise RuntimeError("Сначала введи API-ключ нейросети на вкладке 1.")

                    prof_id = str(vac_record.get("profile_id") or "").strip().lower()
                    profile = next(
                        (p for p in settings.config.profiles if p.id == prof_id),
                        next((p for p in settings.config.profiles if p.enabled), settings.config.profiles[0]),
                    )
                    _append_log(f"[FOLLOWUP] Генерация напоминания HR: {str(vac_record.get('title') or '')[:55]}...")
                    gen = generate_followup_for_vacancy(vac_record, profile, router)
                    _append_log(
                        f"[FOLLOWUP] Готово ({gen.get('llm_model', '')}): {str(vac_record.get('title') or '')[:45]}"
                    )
                    self._send_json(
                        {
                            "ok": True,
                            "followup_text": str(gen.get("followup_text") or "").strip(),
                            "llm_model": str(gen.get("llm_model") or ""),
                            "warnings": list(gen.get("warnings") or []),
                        }
                    )
                except Exception as exc:
                    clean_err = _clean_error_for_ui(exc)
                    _append_log(f"[ERR] Ошибка генерации напоминания HR: {clean_err}")
                    self._send_json({"error": clean_err}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/open-output":
                try:
                    _, output_dir = _resolve_db_and_output(base_dir)
                    output_dir.mkdir(parents=True, exist_ok=True)
                    if hasattr(os, "startfile"):
                        os.startfile(str(output_dir))  # type: ignore[attr-defined]
                    elif sys.platform == "darwin":
                        subprocess.Popen(["open", str(output_dir)])
                    else:
                        subprocess.Popen(["xdg-open", str(output_dir)])
                    self._send_json({"ok": True, "path": str(output_dir)})
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/sync-github":
                try:
                    def _run_git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
                        return subprocess.run(
                            ["git", *args],
                            cwd=str(base_dir),
                            capture_output=True,
                            creationflags=_SUBPROCESS_NO_WINDOW,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=60,
                            check=check,
                        )

                    # 1. Сбрасываем локальные изменения vacancies.db, чтобы не конфликтовать с GitHub Actions
                    db_tracked = _run_git("ls-files", "--error-unmatch", "vacancies.db", check=False)
                    if db_tracked.returncode == 0:
                        _run_git("checkout", "--", "vacancies.db", check=False)

                    # 2. Добавляем только уже отслеживаемые не-игнорируемые файлы профилей/конфига
                    _run_git("add", "-u", "profiles/", check=False)
                    cfg_tracked = _run_git("ls-files", "--error-unmatch", "config.yaml", check=False)
                    if cfg_tracked.returncode == 0:
                        _run_git("add", "config.yaml", check=False)

                    # 3. Коммитим изменения настроек, если они есть
                    diff_res = _run_git("diff", "--cached", "--quiet", check=False)
                    committed = False
                    if diff_res.returncode != 0:
                        _run_git("commit", "-m", "chore: update settings from GUI")
                        committed = True

                    # 4. Проверяем remote origin и синхронизируемся с main
                    remote_res = _run_git("remote", "get-url", "origin", check=False)
                    if remote_res.returncode != 0:
                        raise RuntimeError("Не настроен remote 'origin' для GitHub.")
                    remote_url = (remote_res.stdout or "").strip()
                    repo_match = re.search(r"github\.com[:/]([^/]+/[^/\s]+?)(?:\.git)?$", remote_url)
                    repo_slug = repo_match.group(1) if repo_match else ""

                    pull_res = _run_git("pull", "--rebase", "--autostash", "origin", "main", check=False)
                    if pull_res.returncode != 0:
                        err_txt = (pull_res.stderr or pull_res.stdout or "").strip()
                        raise RuntimeError(f"Ошибка git pull: {err_txt or 'конфликт или нет доступа к репозиторию'}")

                    push_res = _run_git("push", "origin", "main", check=False)
                    if push_res.returncode != 0:
                        err_txt = (push_res.stderr or push_res.stdout or "").strip()
                        raise RuntimeError(f"Ошибка git push: {err_txt or 'проверьте права доступа к репозиторию'}")

                    # 5. Обновляем GitHub Secrets из .env через gh CLI (если установлен и авторизован)
                    secrets_updated = 0
                    gh_exe = shutil.which("gh") or (
                        r"C:\Program Files\GitHub CLI\gh.exe"
                        if Path(r"C:\Program Files\GitHub CLI\gh.exe").exists()
                        else ""
                    )
                    env_file = base_dir / ".env"
                    if gh_exe and env_file.exists():
                        env_map = dotenv_values(env_file)
                        for sec_name in ("GEMINI_API_KEY", "MISTRAL_API_KEY", "GROQ_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
                            sec_val = str(env_map.get(sec_name) or "").strip()
                            if not sec_val:
                                continue
                            gh_cmd = [gh_exe, "secret", "set", sec_name]
                            if repo_slug:
                                gh_cmd.extend(["-R", repo_slug])
                            sec_res = subprocess.run(
                                gh_cmd,
                                cwd=str(base_dir),
                                input=sec_val,
                                creationflags=_SUBPROCESS_NO_WINDOW,
                                capture_output=True,
                                text=True,
                                encoding="utf-8",
                                timeout=30,
                                check=False,
                            )
                            if sec_res.returncode == 0:
                                secrets_updated += 1

                    base_msg = (
                        "Настройки сохранены и отправлены в GitHub (main)."
                        if committed
                        else "Синхронизация с GitHub завершена (новых изменений настроек не было)."
                    )
                    msg = f"{base_msg} Обновлено секретов: {secrets_updated}." if secrets_updated else base_msg
                    _append_log(f"[GIT] {msg}")
                    self._send_json({"ok": True, "message": msg})
                except Exception as exc:
                    err_msg = f"Ошибка синхронизации с GitHub: {exc}"
                    _append_log(f"[ERR] {err_msg}")
                    self._send_json({"error": err_msg}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/pull-db":
                ok, msg = _pull_db_from_github(base_dir)
                if ok:
                    _append_log(f"[GIT] {msg}")
                    self._send_json({"ok": True, "message": msg})
                else:
                    _append_log(f"[WARN] {msg}")
                    self._send_json({"error": msg}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/tg-poller/toggle":
                try:
                    from job_radar.tg_poller_manager import (
                        start_poller_daemon,
                        stop_poller_daemon,
                    )

                    action = str(body.get("action") or "").strip().lower()
                    if action == "stop":
                        ok, msg, st = stop_poller_daemon(base_dir)
                    elif action == "start":
                        ok, msg, st = start_poller_daemon(base_dir)
                    else:
                        self._send_json({"ok": False, "error": "Укажи action: 'start' или 'stop'."}, HTTPStatus.BAD_REQUEST)
                        return
                    _append_log(f"[TG] {msg}")
                    self._send_json({"ok": ok, "message": msg, **st}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/tg-poller/autostart":
                try:
                    from job_radar.tg_poller_manager import (
                        get_poller_status,
                        set_autostart_enabled,
                    )

                    enabled = bool(body.get("enabled", False))
                    ok, msg = set_autostart_enabled(enabled, base_dir)
                    st = get_poller_status(base_dir)
                    _append_log(f"[TG] {msg}")
                    self._send_json({"ok": ok, "message": msg, **st}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/scheduler/toggle":
                try:
                    action = str(body.get("action") or "").strip().lower()
                    interval_hours = int(body.get("interval_hours") or 3)
                    ok, msg, st = _toggle_windows_scheduler(base_dir, action, interval_hours)
                    _append_log(f"[SCHED] {msg}")
                    self._send_json({"ok": ok, "message": msg, **st}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path.startswith("/api/v4/"):
                client_ip = str(self.client_address[0]) if getattr(self, "client_address", None) else None

                def _schedule_soft_shutdown() -> None:
                    def _worker() -> None:
                        time.sleep(0.5)
                        srv_local = server_ref["srv"]
                        if srv_local is not None:
                            srv_local.shutdown()

                    threading.Thread(target=_worker, daemon=True).start()

                v4_res = handle_v4_post(
                    self.path,
                    body,
                    base_dir=base_dir,
                    resolve_db_fn=_resolve_db_and_output,
                    resolve_profile_router_fn=_resolve_profile_and_router,
                    append_log=_append_log,
                    client_ip=client_ip,
                    schedule_shutdown=_schedule_soft_shutdown,
                )
                if v4_res is not None:
                    cors_hdrs = (
                        get_clipper_cors_headers(self.headers.get("Origin"))
                        if path in CLIPPER_ROUTES
                        else None
                    )
                    self._send_json(v4_res[0], v4_res[1], extra_headers=cors_hdrs)
                    return

            if path == "/api/shutdown":
                self._send_json({"ok": True})
                srv = server_ref["srv"]
                if srv is not None:
                    threading.Thread(target=srv.shutdown, daemon=True).start()
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    srv = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    server_ref["srv"] = srv
    return srv


def create_setup_server_preferred_port(
    base_dir: Path,
    preferred_port: int | None = None,
    port_pool: tuple[int, ...] | list[int] = CLIPPER_PORT_POOL,
) -> ThreadingHTTPServer:
    """Пробует занять порт из пула 18765-18769 (для Отклик Клиппера), иначе откатывается на системный порт 0."""
    log = logging.getLogger(__name__)
    candidates: list[int] = []
    if preferred_port is not None:
        candidates.append(int(preferred_port))
    for p in port_pool:
        port_int = int(p)
        if port_int not in candidates:
            candidates.append(port_int)
    if not candidates:
        candidates.append(int(DEFAULT_CLIPPER_PORT))

    for cand in candidates:
        try:
            return create_setup_server(base_dir, port=cand)
        except OSError as exc:
            log.info(
                "Порт %s занят (%s), пробуем следующий порт из пула.",
                cand,
                exc,
            )

    log.info("Все порты пула %s заняты, выбираем свободный системный порт.", candidates)
    return create_setup_server(base_dir, port=0)


def _pull_db_from_github(base_dir: Path) -> tuple[bool, str]:
    """Безопасно подтягивает только vacancies.db из origin/main, не затирая локальные конфиги."""
    try:
        for suf in ("vacancies.db-wal", "vacancies.db-shm"):
            p = base_dir / suf
            if p.exists():
                try:
                    p.unlink()
                except Exception:
                    pass

        fetch_res = subprocess.run(
            ["git", "fetch", "origin", "main"],
            cwd=str(base_dir),
            capture_output=True,
            creationflags=_SUBPROCESS_NO_WINDOW,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        if fetch_res.returncode != 0:
            err = (fetch_res.stderr or fetch_res.stdout or "").strip()
            return False, f"Не удалось подтянуть базу с GitHub (git fetch): {err or 'нет сети или доступа'}"

        co_res = subprocess.run(
            ["git", "checkout", "origin/main", "--", "vacancies.db"],
            cwd=str(base_dir),
            capture_output=True,
            creationflags=_SUBPROCESS_NO_WINDOW,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        if co_res.returncode != 0:
            err = (co_res.stderr or co_res.stdout or "").strip()
            return False, f"Не удалось обновить vacancies.db из origin/main: {err or 'ошибка git checkout'}"

        return True, "База vacancies.db обновлена с GitHub (origin/main)."
    except Exception as exc:
        return False, f"Предупреждение при обновлении базы с GitHub: {exc}"


def run_gui_app(base_dir: Path) -> int:
    """Поднимает локальный stdlib HTTP-сервер и открывает GUI в браузере пользователя."""
    srv = create_setup_server_preferred_port(base_dir)
    port = srv.server_address[1]
    url = f"http://127.0.0.1:{port}"

    poller = None
    try:
        from job_radar.exporters.telegram_notifier import TelegramCallbackPoller

        env_path = base_dir / ".env"
        env_vals = dotenv_values(env_path) if env_path.exists() else {}
        tg_token = str(env_vals.get("TELEGRAM_BOT_TOKEN") or "").strip()
        tg_chat_id = str(env_vals.get("TELEGRAM_CHAT_ID") or "").strip()
        if tg_token and tg_chat_id:
            db_poll, _ = _resolve_db_and_output(base_dir)
            poller = TelegramCallbackPoller(
                tg_token,
                tg_chat_id,
                db_poll,
                poll_timeout=25,
                base_dir=base_dir,
            )
            poller.start()
    except Exception as exc:
        print(f"[WARN] Не удалось запустить фоновый поллер Telegram: {exc}")

    print(f"=== Отклик v{__version__} открыт в браузере: {url} ===")
    print("Для остановки сервера закройте это окно или нажмите Ctrl+C")
    webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if poller is not None:
            poller.stop(timeout=2.0)
        srv.server_close()
    return 0
