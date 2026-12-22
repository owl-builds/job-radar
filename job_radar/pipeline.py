"""Главный оркестратор пайплайна Отклик (Otklik) v4.0.0."""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Any

from job_radar.config_schema import ProfileConfig, RuntimeSettings
from job_radar.db import VacancyDB
from job_radar.exporters.file_exporter import export_csv, export_excel, export_json
from job_radar.exporters.sheets_exporter import GoogleSheetsExporter
from job_radar.exporters.telegram_notifier import (
    TelegramNotifier,
    drain_telegram_callbacks,
    is_quiet_hour,
)
from job_radar.http_client import HttpClient
from job_radar.llm.auditor import generate_cover_letter_for_vacancy
from job_radar.llm.learner import maybe_trigger_auto_reflection_async
from job_radar.llm.router import LLMRouter
from job_radar.llm.scorer import TwoPhaseScorer, is_outcome_match
from job_radar.normalization import (
    has_stop_word,
    is_blacklisted_company,
    is_fuzzy_duplicate,
    is_kazakhstan_or_kzt_vacancy,
    is_real_company,
    is_too_old,
    is_wrong_city_office,
    make_fingerprint,
    matches_min_salary,
    normalize_company,
    normalize_title,
    parse_salary_range,
    should_restrict_ru_market,
)
from job_radar.sources.base import BaseSource, SourceContext, SourceFetchResult, Vacancy
from job_radar.sources.registry import ensure_builtin_sources_loaded, get_source

logger = logging.getLogger("pipeline")


def _collect_profile_sources(
    profile: ProfileConfig,
    ctx: SourceContext,
    max_workers: int,
) -> list[SourceFetchResult]:
    """Параллельно опрашивает все включённые источники профиля."""
    ensure_builtin_sources_loaded()
    active_sources: list[BaseSource] = []
    for src_name, is_on in profile.sources.enabled.items():
        if not is_on:
            continue
        inst = get_source(src_name)
        if inst is None:
            logger.warning("[%s] Неизвестный источник в конфиге: '%s'", profile.id, src_name)
            continue
        active_sources.append(inst)

    if not active_sources:
        return []

    results: list[SourceFetchResult] = []
    workers = min(max_workers, len(active_sources))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(src.fetch, ctx): src.name for src in active_sources}
        for fut in as_completed(futures):
            src_name = futures[fut]
            try:
                results.append(fut.result())
            except Exception as exc:
                logger.warning("[%s] Сбой воркера источника '%s': %s", profile.id, src_name, exc)
                results.append(SourceFetchResult(source_name=src_name, errors=[str(exc)]))
    return results


_PRESCORE_NOISE_MARKERS: tuple[str, ...] = (
    "#ищуработу",
    "#резюме",
    "ищу работу",
    "мое резюме",
    "рассмотрю предложения",
    "готов к проектам",
    "вебинар",
    "бесплатный курс",
    "розыгрыш",
    "подписывайся",
    "подписывайтесь",
    "казино",
    "ставки",
    "криптообмен",
    "подработка без опыта",
    "холодные звонки",
    "обзвон клиентов",
    "оператор call",
    "оператор колл",
    "курьер",
    "грузчик",
    "водитель",
    "охранник",
)

_PRESCORE_STOP_TOKENS: frozenset[str] = frozenset(
    {
        "для",
        "или",
        "под",
        "без",
        "про",
        "при",
        "над",
        "the",
        "and",
        "for",
        "with",
        "from",
        "into",
    }
)


def _contains_marker(haystack: str, marker: str) -> bool:
    """Аккуратно проверяет наличие маркера в тексте (для коротких латинских слов — по границам токена)."""
    m = marker.strip().lower().replace("ё", "е")
    if not m or not haystack:
        return False
    if len(m) <= 3 and re.fullmatch(r"[a-z0-9.+#_-]+", m):
        return bool(re.search(rf"(?<![a-zа-я0-9]){re.escape(m)}(?![a-zа-я0-9])", haystack))
    return m in haystack


def prescore_vacancy(vac: Vacancy, profile: ProfileConfig) -> float:
    """Дешёвая локальная оценка приоритета кандидата до AI-скоринга."""
    title_norm = (vac.title or "").lower().replace("ё", "е").strip()
    desc_raw = (vac.description or "").strip()
    desc_norm = desc_raw.lower().replace("ё", "е")
    full_norm = f"{title_norm} {desc_norm}".strip()
    src_base = vac.source.split(":", 1)[0].lower()

    score = 0.0

    # 1. Совпадения заголовка с profile.search.queries
    exact_q_bonus = 0.0
    matched_q_tokens: set[str] = set()
    for q in profile.search.queries:
        q_norm = q.strip().lower().replace("ё", "е")
        if not q_norm:
            continue
        if _contains_marker(title_norm, q_norm):
            exact_q_bonus = min(44.0, exact_q_bonus + 28.0)
        else:
            for tok in re.split(r"[\s,/\\()\[\]:;–—-]+", q_norm):
                if len(tok) >= 3 and tok not in _PRESCORE_STOP_TOKENS and tok not in matched_q_tokens:
                    if _contains_marker(title_norm, tok):
                        matched_q_tokens.add(tok)
    score += exact_q_bonus + min(21.0, len(matched_q_tokens) * 7.0)

    # 2. Совпадения по тексту и заголовку с profile.search.fulltext_queries
    ft_text_bonus = 0.0
    ft_title_bonus = 0.0
    seen_ft: set[str] = set()
    for ft in profile.search.fulltext_queries:
        ft_norm = ft.strip().lower().replace("ё", "е")
        if not ft_norm or ft_norm in seen_ft:
            continue
        seen_ft.add(ft_norm)
        if _contains_marker(full_norm, ft_norm):
            ft_text_bonus = min(42.0, ft_text_bonus + 14.0)
            if _contains_marker(title_norm, ft_norm):
                ft_title_bonus = min(18.0, ft_title_bonus + 6.0)
    score += ft_text_bonus + ft_title_bonus

    # 3. Дополнительный мягкий сигнал по tg_keywords
    tg_bonus = 0.0
    seen_tg: set[str] = set()
    for kw in profile.search.tg_keywords:
        kw_norm = kw.strip().lower().replace("ё", "е")
        if not kw_norm or kw_norm in seen_tg:
            continue
        seen_tg.add(kw_norm)
        if _contains_marker(full_norm, kw_norm):
            tg_bonus = min(10.0, tg_bonus + 2.5)
    score += tg_bonus

    # 4. Качество и полнота описания
    desc_len = len(desc_raw)
    strict_desc_penalty = vac.hydrated or src_base == "telegram"
    if desc_len >= 400:
        score += 10.0
    elif desc_len >= 150:
        score += 6.0
    elif desc_len >= 60:
        score += 2.0
    elif desc_len == 0:
        score -= 14.0 if strict_desc_penalty else 4.0
    else:
        score -= 7.0 if strict_desc_penalty else 2.0

    # 5. Наличие указанной зарплаты
    sal_txt = (vac.salary or "").strip().lower()
    has_salary = bool(
        (vac.salary_min_norm and vac.salary_min_norm > 0)
        or (vac.salary_max_norm and vac.salary_max_norm > 0)
        or (sal_txt and "не указан" not in sal_txt and re.search(r"\d", sal_txt))
    )
    if has_salary:
        score += 8.0

    # 6. Штрафы за шум, нецелевые посты и deal_breakers
    noise_penalty = 0.0
    for marker in _PRESCORE_NOISE_MARKERS:
        if marker in full_norm:
            noise_penalty = min(35.0, noise_penalty + 25.0)
    score -= noise_penalty

    if len(title_norm) < 5 or desc_raw.count("#") >= 8:
        score -= 8.0

    db_penalty = 0.0
    for item in profile.deal_breakers:
        d_norm = item.strip().lower().replace("ё", "е")
        if len(d_norm) < 3:
            continue
        if _contains_marker(title_norm, d_norm):
            db_penalty = min(28.0, db_penalty + 20.0)
        elif _contains_marker(desc_norm, d_norm):
            db_penalty = min(28.0, db_penalty + 8.0)
    score -= db_penalty

    return round(score, 2)


def prioritize_candidates(
    vacancies: list[Vacancy],
    profile: ProfileConfig,
    *,
    source_rank_decay: float = 3.5,
    max_decay: float = 28.0,
) -> list[Vacancy]:
    """Локально ранжирует кандидатов перед hydration/AI, сохраняя разнообразие источников и стабильность."""
    if len(vacancies) <= 1:
        return list(vacancies)

    buckets: dict[str, list[tuple[int, float, Vacancy]]] = {}
    for idx, vac in enumerate(vacancies):
        bkey = vac.source.split(":", 1)[0]
        buckets.setdefault(bkey, []).append((idx, prescore_vacancy(vac, profile), vac))

    ranked: list[tuple[float, int, int, Vacancy]] = []
    for items in buckets.values():
        items.sort(key=lambda pair: (-pair[1], pair[0]))
        for rank_in_source, (orig_idx, raw_score, vac) in enumerate(items):
            if raw_score > 0:
                decay = min(rank_in_source * source_rank_decay, max_decay)
                eff_score = max(0.01, raw_score - decay)
            else:
                eff_score = raw_score
            ranked.append((eff_score, rank_in_source, orig_idx, vac))

    ranked.sort(key=lambda row: (-row[0], row[1], row[2]))
    return [row[3] for row in ranked]


def _round_robin_by_source(vacancies: list[Vacancy]) -> list[Vacancy]:
    buckets: dict[str, list[Vacancy]] = {}
    for vac in vacancies:
        bkey = vac.source.split(":")[0]
        buckets.setdefault(bkey, []).append(vac)
    balanced: list[Vacancy] = []
    while any(buckets.values()):
        for key in list(buckets.keys()):
            if buckets[key]:
                balanced.append(buckets[key].pop(0))
    return balanced


_STATIC_SKIP_LABELS: dict[str, str] = {
    "country_currency": "Другая страна или валюта",
    "stop_title": "Стоп-слова или чёрный список",
    "stop_desc": "Стоп-слова или чёрный список",
    "blacklist": "Стоп-слова или чёрный список",
    "geo": "Офис / не подходит формат",
    "salary": "Тестовое задание или фильтр (зарплата ниже порога)",
    "age": "Тестовое задание или фильтр (устаревшая вакансия)",
    "dup": "Дубликат",
    "fuzzy": "Дубликат",
}


def _format_static_skip_reason(reason: str) -> str:
    return _STATIC_SKIP_LABELS.get(reason, "Тестовое задание или фильтр")


def _passes_static_filters(
    vac: Vacancy,
    profile: ProfileConfig,
    currency_rates: dict[str, float],
    *,
    check_geo: bool = False,
    extra_blacklist: Sequence[str] = (),
) -> str | None:
    """Проверяет статические фильтры. Возвращает причину отсева или None, если вакансия проходит."""
    search = profile.search
    if should_restrict_ru_market(profile) and is_kazakhstan_or_kzt_vacancy(
        salary=vac.salary,
        salary_currency=vac.salary_currency,
        location=vac.location,
        url=vac.url,
        title=vac.title,
    ):
        return "country_currency"
    if is_too_old(vac.published_at, search.max_age_days):
        return "age"
    if has_stop_word(vac.title, search.stop_words_title):
        return "stop_title"
    if has_stop_word(vac.description, search.stop_words_description):
        return "stop_desc"
    effective_blacklist = [*search.company_blacklist, *(profile.company_blacklist or []), *extra_blacklist]
    if is_blacklisted_company(vac.company, effective_blacklist, title=vac.title):
        return "blacklist"
    if search.min_salary:
        sal_parsed = parse_salary_range(
            vac.salary,
            raw_from=vac.salary_min_norm,
            raw_to=vac.salary_max_norm,
            currency_hint="RUB" if (vac.salary_min_norm or vac.salary_max_norm) else vac.salary_currency,
            rates=currency_rates,
        )
        if not matches_min_salary(sal_parsed, search.min_salary, search.salary_currency, currency_rates):
            return "salary"
    if check_geo and is_wrong_city_office(
        vac.location,
        vac.title,
        vac.description,
        allowed_office_cities=search.allowed_office_cities,
        remote_only=search.remote_only,
    ):
        return "geo"
    return None


def _hydrate_batch(
    vacancies: list[Vacancy],
    ctx: SourceContext,
    max_workers: int,
) -> tuple[list[Vacancy], dict[str, int]]:
    """Параллельно дозагружает полные карточки вакансий через source.hydrate()."""
    if not vacancies:
        return [], {}

    hydrated_counts: dict[str, int] = {}

    def _do_one(vac: Vacancy) -> Vacancy:
        if vac.hydrated:
            return vac
        src_key = vac.source.split(":")[0]
        src = get_source(src_key)
        if src is None:
            return vac
        updated = src.hydrate(vac, ctx)
        if updated.hydrated:
            hydrated_counts[src_key] = hydrated_counts.get(src_key, 0) + 1
        return updated

    workers = min(max_workers, max(1, len(vacancies)))
    hydrated: list[Vacancy] = [None] * len(vacancies)  # type: ignore[list-item]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        fut_map = {pool.submit(_do_one, v): idx for idx, v in enumerate(vacancies)}
        for fut in as_completed(fut_map):
            idx = fut_map[fut]
            try:
                hydrated[idx] = fut.result()
            except Exception as exc:
                logger.debug("Hydrate ошибка: %s", exc)
                hydrated[idx] = vacancies[idx]
    return hydrated, hydrated_counts


def _record_from_db_row(row: dict[str, Any]) -> Vacancy:
    desc = str(row.get("description") or "")
    src = str(row["source"])
    is_pending = str(row.get("status") or "") == "pending"
    already_hydrated = (not is_pending) or len(desc) >= 600 or src.startswith("telegram") or src == "getmatch"
    return Vacancy(
        source=src,
        external_id=str(row["external_id"]),
        title=str(row["title"]),
        company=str(row.get("company") or "Не указана"),
        url=str(row["url"]),
        salary=str(row.get("salary") or "Не указана"),
        salary_min_norm=row.get("salary_min_norm"),
        salary_max_norm=row.get("salary_max_norm"),
        salary_currency=str(row.get("salary_currency") or ""),
        location=str(row.get("location") or "Не указан"),
        published_at=str(row.get("published_at") or ""),
        description=desc,
        contacts=str(row.get("contacts") or ""),
        has_test=bool(int(row.get("has_test") or 0)),
        hydrated=already_hydrated,
    )


def run_pipeline(
    settings: RuntimeSettings,
    *,
    profile_filter: str | None = None,
    dry_run: bool = False,
    limit: int | None = None,
    target_matches: int | None = None,
    no_ai: bool = False,
    retry_errors_only: bool = False,
    run_mode: str = "manual",
) -> dict[str, Any]:
    """Запускает полный пайплайн для всех активных профилей (или выбранного --profile)."""
    cfg = settings.config
    db = VacancyDB(settings.db_path, cfg.tz_offset_hours)
    if not dry_run:
        db.sync_profiles(cfg.profiles)
        if settings.telegram_bot_token and settings.telegram_chat_id:
            try:
                drained = drain_telegram_callbacks(
                    settings.telegram_bot_token,
                    settings.telegram_chat_id,
                    db,
                    base_dir=settings.base_dir,
                )
                if drained:
                    logger.info("Telegram: обработано %d отложенных нажатий кнопок.", drained)
            except Exception as exc:
                logger.debug("Не удалось разобрать отложенные callback Telegram: %s", exc)
    tz = timezone(timedelta(hours=cfg.tz_offset_hours))
    now = datetime.now(tz)
    now_str = now.strftime("%Y-%m-%d %H:%M")
    time_hm = now.strftime("%H:%M")
    run_id = uuid.uuid4().hex[:10]

    clean_filter = (profile_filter or "").strip().lower()
    if clean_filter in ("", "__all__", "all", "*"):
        profiles = [p for p in cfg.profiles if p.enabled]
    else:
        # При явном локальном выборе конкретного профиля разрешаем запуск даже если флаг авто-расписания у него выключен
        profiles = [p for p in cfg.profiles if p.id == clean_filter]
        if not profiles:
            raise ValueError(f"Профиль '{profile_filter}' не найден в конфигурации.")

    goal_matches = target_matches if (target_matches is not None and target_matches > 0) else None
    logger.info(
        "=== Старт Отклик (Otklik) v4.0.0 (%s) | run=%s | профилей=%d | dry_run=%s | target_matches=%s | no_ai=%s ===",
        now_str,
        run_id,
        len(profiles),
        dry_run,
        goal_matches if goal_matches is not None else "off",
        no_ai,
    )

    router = None if no_ai else LLMRouter.from_config(cfg.llm)
    if not no_ai and (router is None or not router.is_available):
        logger.warning("Нет доступных API-ключей LLM — переключение в режим без AI-оценки.")

    client = HttpClient(cfg.http)
    dry_run_records: list[dict[str, Any]] = []
    summary_report: dict[str, Any] = {"run_id": run_id, "run_mode": run_mode, "profiles": {}}
    tg_batches_by_chat: dict[str, dict[str, Any]] = {}

    try:
        for profile in profiles:
            logger.info("--- Профиль: %s (%s) ---", profile.name, profile.id)
            ctx = SourceContext(
                profile=profile,
                client=client,
                hh_access_token=settings.hh_access_token,
                currency_rates=cfg.currency_rates,
            )

            max_to_analyze = limit if limit is not None else profile.scoring.max_ai_per_run

            # 1. Забираем ранее упавшие вакансии (status='ai_error') на повторный анализ
            retry_rows = db.get_retry_candidates(
                profile.id,
                max_attempts=profile.scoring.max_ai_retries,
                limit=max_to_analyze,
            )
            attempts_map: dict[tuple[str, str], int] = {
                (str(r["source"]), str(r["external_id"])): int(r.get("ai_attempts") or 0)
                for r in retry_rows
            }
            retry_vacancies = [_record_from_db_row(r) for r in retry_rows]
            if retry_vacancies:
                logger.info("[%s] В очереди на повторный AI-анализ: %d вакансий", profile.id, len(retry_vacancies))

            raw_count = 0
            fresh_vacancies: list[Vacancy] = []
            queued_pending_vacs: list[Vacancy] = []

            if not retry_errors_only:
                if not dry_run:
                    pending_rows = db.get_pending_scoring_candidates(profile.id, limit=400)
                    queued_pending_vacs = [_record_from_db_row(r) for r in pending_rows]
                    if queued_pending_vacs:
                        logger.info(
                            "[%s] В очереди дооценки с прошлых запусков: %d вакансий",
                            profile.id,
                            len(queued_pending_vacs),
                        )

                # 2. Параллельный сбор всех включённых источников
                fetch_results = _collect_profile_sources(profile, ctx, cfg.http.max_workers)
                raw_vacancies: list[Vacancy] = []
                for res in fetch_results:
                    raw_vacancies.extend(res.items)
                raw_count = len(raw_vacancies)
                logger.info("[%s] Собрано сырых вакансий: %d", profile.id, raw_count)

                # 3. Быстрая фильтрация + дедупликация v2 (ID + нормализованный FP + RapidFuzz)
                db_blocked_companies = [
                    str(b.get("company_raw") or b.get("company_norm") or "").strip()
                    for b in db.get_blocked_companies(profile.id)
                    if str(b.get("company_raw") or b.get("company_norm") or "").strip()
                ]
                existing_pairs = db.get_recent_dedup_pairs(profile.id, days=30)
                batch_keys: set[tuple[str, str]] = {(v.source, v.external_id) for v in queued_pending_vacs}
                batch_fps: set[str] = {
                    make_fingerprint(v.title, v.company)
                    for v in queued_pending_vacs
                    if is_real_company(v.company)
                }
                batch_pairs: list[tuple[str, str]] = [
                    (normalize_title(v.title), normalize_company(v.company))
                    for v in queued_pending_vacs
                    if is_real_company(v.company)
                ]
                skip_stats: dict[str, int] = {
                    "dup": 0,
                    "fuzzy": 0,
                    "age": 0,
                    "stop_title": 0,
                    "stop_desc": 0,
                    "blacklist": 0,
                    "salary": 0,
                    "country_currency": 0,
                }

                for vac in raw_vacancies:
                    key = (vac.source, vac.external_id)
                    fp = make_fingerprint(vac.title, vac.company)
                    real_comp = is_real_company(vac.company)

                    if key in batch_keys or (real_comp and fp in batch_fps):
                        skip_stats["dup"] += 1
                        if not dry_run and key not in batch_keys:
                            db.save_skipped(profile.id, vac.to_dict(), "Дубликат")
                        continue

                    reason = _passes_static_filters(
                        vac,
                        profile,
                        cfg.currency_rates,
                        extra_blacklist=db_blocked_companies,
                    )
                    if reason:
                        skip_stats[reason] = skip_stats.get(reason, 0) + 1
                        if not dry_run:
                            db.save_skipped(profile.id, vac.to_dict(), _format_static_skip_reason(reason))
                        continue

                    if db.is_seen(profile.id, vac.source, vac.external_id, vac.title, vac.company):
                        skip_stats["dup"] += 1
                        if not dry_run and db.is_fingerprint_seen_elsewhere(
                            profile.id, vac.source, vac.external_id, vac.title, vac.company
                        ):
                            db.save_skipped(profile.id, vac.to_dict(), "Дубликат")
                        continue

                    if real_comp and is_fuzzy_duplicate(
                        vac.title,
                        vac.company,
                        existing_pairs + batch_pairs,
                        threshold=profile.search.fuzzy_dedup_threshold,
                    ):
                        skip_stats["fuzzy"] += 1
                        if not dry_run:
                            db.save_skipped(profile.id, vac.to_dict(), "Дубликат")
                        continue

                    batch_keys.add(key)
                    if real_comp:
                        batch_fps.add(fp)
                        batch_pairs.append((normalize_title(vac.title), normalize_company(vac.company)))
                    fresh_vacancies.append(vac)

                logger.info(
                    "[%s] Новых после фильтрации: %d (дубли=%d, fuzzy=%d, стоп=%d, blacklist=%d, ЗП=%d, старые=%d)",
                    profile.id,
                    len(fresh_vacancies),
                    skip_stats["dup"],
                    skip_stats["fuzzy"],
                    skip_stats["stop_title"] + skip_stats["stop_desc"],
                    skip_stats["blacklist"],
                    skip_stats["salary"],
                    skip_stats["age"],
                )

                # 4. Локальная предсортировка (включая накопленную очередь pending) + Full-Text Hydration
                combined_pool = queued_pending_vacs + fresh_vacancies
                balanced = prioritize_candidates(combined_pool, profile)
                slots_for_new = max(0, max_to_analyze - len(retry_vacancies))
                hydrate_limit = min(len(balanced), max(slots_for_new, profile.search.hydrate_top_n))
                to_hydrate = balanced[:hydrate_limit]
                unhydrated_overflow = balanced[hydrate_limit:]

                if not dry_run and unhydrated_overflow:
                    saved_overflow = db.enqueue_pending_vacancies(
                        profile.id,
                        [{**v.to_dict(), "created_at": now_str} for v in unhydrated_overflow],
                    )
                    if saved_overflow:
                        logger.info(
                            "[%s] Сохранено в очередь дооценки (до гидратации): %d вакансий",
                            profile.id,
                            saved_overflow,
                        )

                hydrated_list, hydrated_counts = _hydrate_batch(to_hydrate, ctx, cfg.http.max_workers)

                # Записываем health-метрики каждого источника (только в БД для логов и UI, без спама в Telegram)
                if not dry_run:
                    for res in fetch_results:
                        db.record_source_run(
                            run_id=run_id,
                            profile_id=profile.id,
                            source=res.source_name,
                            fetched_count=len(res.items),
                            hydrated_count=hydrated_counts.get(res.source_name, 0),
                            error_count=len(res.errors),
                            duration_ms=res.duration_ms,
                            last_error="; ".join(res.errors[:2]),
                        )

                # Повторная проверка фильтров (включая гео-фильтр по полному описанию) после hydration;
                # отсеянные сохраняем со status='skipped', чтобы не скачивать их заново на следующем прогоне
                post_hydrated: list[Vacancy] = []
                skipped_post = 0
                for vac in hydrated_list:
                    reason = _passes_static_filters(
                        vac,
                        profile,
                        cfg.currency_rates,
                        check_geo=True,
                        extra_blacklist=db_blocked_companies,
                    )
                    if reason is not None:
                        skipped_post += 1
                        if not dry_run:
                            db.save_skipped(profile.id, vac.to_dict(), _format_static_skip_reason(reason))
                        continue
                    if db.is_fingerprint_seen_elsewhere(
                        profile.id, vac.source, vac.external_id, vac.title, vac.company
                    ):
                        if not dry_run:
                            db.save_skipped(profile.id, vac.to_dict(), "Дубликат")
                        continue
                    post_hydrated.append(vac)
                if skipped_post:
                    logger.info("[%s] Отсеяно после чтения полного текста (гео/ЗП/стоп): %d", profile.id, skipped_post)
                # Повторная предсортировка уже по полным описаниям перед передачей в TwoPhaseScorer
                prioritized_post = prioritize_candidates(post_hydrated, profile)
                fresh_to_score = prioritized_post[:slots_for_new]
                hydrated_overflow = prioritized_post[slots_for_new:]
                if not dry_run and hydrated_overflow:
                    db.enqueue_pending_vacancies(
                        profile.id,
                        [{**v.to_dict(), "created_at": now_str} for v in hydrated_overflow],
                    )
            else:
                fresh_to_score = []

            to_analyze = (retry_vacancies + fresh_to_score)[:max_to_analyze]

            # 5. 2-фазный батч-скоринг с самообучением по прошлым решениям, эталонным письмам и правилам пользователя
            feedback_examples = db.get_feedback_examples(profile.id)
            learning_rules = db.list_learning_rules(profile.id, enabled_only=True, limit=20)
            decided_vacancies = db.get_decided_vacancies(profile.id, limit=250)
            letter_examples = db.list_letter_examples(profile.id, limit=30)
            if not dry_run and router is not None and router.is_available:
                maybe_trigger_auto_reflection_async(db, profile, router)
            pos_fb = len(feedback_examples.get("positive") or [])
            neg_fb = len(feedback_examples.get("negative") or [])
            if pos_fb or neg_fb or learning_rules or letter_examples:
                logger.info(
                    "[%s] Калибровка AI: +%d понравившихся, -%d мимо, прецедентов=%d, правил=%d, эталонов писем=%d",
                    profile.id,
                    pos_fb,
                    neg_fb,
                    len(decided_vacancies),
                    len(learning_rules),
                    len(letter_examples),
                )
            scorer = TwoPhaseScorer(
                router=router,
                profile=profile,
                feedback_examples=feedback_examples,
                learning_rules=learning_rules,
                decided_vacancies=decided_vacancies,
                letter_examples=letter_examples,
            )
            outcomes = scorer.score_vacancies(to_analyze, target_matches=goal_matches)

            scored_count = 0
            matched_count = 0
            error_count = 0
            min_score_threshold = profile.scoring.min_score
            strict_precheck = bool(profile.scoring.strict_precheck)
            processed_keys: set[tuple[str, str]] = set()
            for out in outcomes:
                key = (out.vacancy.source, out.vacancy.external_id)
                processed_keys.add(key)
                prev_attempts = attempts_map.get(key, 0)
                new_attempts = prev_attempts + (1 if out.status == "ai_error" else 0)
                is_match = is_outcome_match(
                    out,
                    min_score=min_score_threshold,
                    strict_precheck=strict_precheck,
                )
                if out.status == "scored":
                    scored_count += 1
                    if is_match:
                        matched_count += 1
                else:
                    error_count += 1

                record = {
                    **out.vacancy.to_dict(),
                    "profile_id": profile.id,
                    "status": out.status,
                    "is_match": is_match,
                    "ai_attempts": new_attempts,
                    "ai_error_msg": out.error_msg,
                    "llm_model": out.llm_model,
                    "score": out.score,
                    "summary": out.summary,
                    "pros": out.pros,
                    "cons": out.cons,
                    "red_flags": out.red_flags,
                    "ats_gaps": out.ats_gaps,
                    "cover_letter": out.cover_letter,
                    "original_cover_letter": out.original_cover_letter or out.cover_letter,
                    "cover_letter_model": out.cover_letter_model,
                    "deep_audit_json": out.deep_audit_json,
                    "audit_verdict": out.audit_verdict,
                    "has_apply_checklist": out.has_apply_checklist,
                    "apply_checklist": out.apply_checklist or [],
                    "letter_warnings": out.letter_warnings or [],
                    "created_at": now_str,
                }
                if dry_run:
                    dry_run_records.append(record)
                else:
                    db.upsert_vacancy(record)

            # Если target_matches остановил скорер раньше конца батча — гарантированно сохраняем остаток в очередь pending
            if not dry_run:
                unprocessed_fresh = [
                    v for v in fresh_to_score if (v.source, v.external_id) not in processed_keys
                ]
                if unprocessed_fresh:
                    db.enqueue_pending_vacancies(
                        profile.id,
                        [{**v.to_dict(), "created_at": now_str} for v in unprocessed_fresh],
                    )

            # 5b. Автодогенерация писем для вакансий БД, проходящих текущий min_score, но с пустым cover_letter
            backfilled_letters = 0
            if (
                not dry_run
                and not no_ai
                and router is not None
                and router.is_available
                and profile.scoring.generate_cover_letter
            ):
                missing_letter_rows = db.get_missing_cover_letter_candidates(
                    profile.id,
                    min_score=min_score_threshold,
                    limit=min(15, max(3, max_to_analyze)),
                    strict_precheck=strict_precheck,
                )
                if missing_letter_rows:
                    logger.info(
                        "[%s] Автодогенерация сопроводительных писем для %d подходящих вакансий без письма...",
                        profile.id,
                        len(missing_letter_rows),
                    )
                    for vac_row in missing_letter_rows:
                        if vac_row.get("has_test"):
                            continue
                        try:
                            gen = generate_cover_letter_for_vacancy(
                                vac_row,
                                profile,
                                router,
                                settings=settings,
                                learning_rules=learning_rules,
                                letter_examples=letter_examples,
                            )
                            letter_txt = str(gen.get("cover_letter") or "").strip()
                            if letter_txt:
                                db.set_vacancy_cover_letter(
                                    int(vac_row["id"]),
                                    letter_txt,
                                    has_apply_checklist=bool(gen.get("has_apply_checklist")),
                                    apply_checklist=list(gen.get("apply_checklist") or []),
                                    letter_warnings=list(gen.get("letter_warnings") or []),
                                    description=gen.get("hydrated_description"),
                                    cover_letter_model=str(gen.get("llm_model") or ""),
                                    is_bot_draft=True,
                                )
                                backfilled_letters += 1
                        except Exception as exc:
                            logger.warning(
                                "[%s] Не удалось автодогенерировать письмо для '%s': %s",
                                profile.id,
                                str(vac_row.get("title") or "")[:50],
                                exc,
                            )

            rej_suspicious = scorer.last_stats.get("rejected_suspicious", 0)
            rej_high_risk = scorer.last_stats.get("rejected_high_risk", 0)
            if goal_matches is not None:
                logger.info(
                    "[%s] Итог AI-фазы: подходящих %d/%d "
                    "(проверено AI: %d, отсеяно предпроверкой: %d сомнительных, %d риск, ошибок=%d)",
                    profile.id,
                    matched_count,
                    goal_matches,
                    len(outcomes),
                    rej_suspicious,
                    rej_high_risk,
                    error_count,
                )
            else:
                logger.info(
                    "[%s] Итог AI-фазы: успешно=%d, подходящих=%d "
                    "(проверено AI: %d, отсеяно предпроверкой: %d сомнительных, %d риск, ошибок=%d)",
                    profile.id,
                    scored_count,
                    matched_count,
                    len(outcomes),
                    rej_suspicious,
                    rej_high_risk,
                    error_count,
                )

            # 6. Накопление данных для единого Telegram-отчёта и экспорт в Google Sheets
            exported_sheets = 0
            if not dry_run:
                # Диагностика здоровья источников: лог + компактный алерт в Telegram (не в тихие часы)
                chat_id = profile.telegram_chat_id_override.strip() or settings.telegram_chat_id
                quiet_now = is_quiet_hour(now.hour, cfg.delivery.quiet_hours)
                if cfg.delivery.health_alert_threshold > 0:
                    ensure_builtin_sources_loaded()
                    active_source_names = {
                        name
                        for name, is_on in profile.sources.enabled.items()
                        if is_on and get_source(name) is not None
                    }
                    unhealthy = db.get_unhealthy_sources(
                        profile.id,
                        cfg.delivery.health_alert_threshold,
                        active_sources=active_source_names,
                    )
                    if unhealthy:
                        logger.warning(
                            "[%s] Диагностика источников: %s",
                            profile.id,
                            [f"{u['source']}: {u['last_error']}" for u in unhealthy],
                        )
                        if not quiet_now and settings.telegram_bot_token and chat_id:
                            alert_notifier = TelegramNotifier(settings.telegram_bot_token, chat_id)
                            alert_notifier.send_source_alert(
                                unhealthy,
                                run_time_str=time_hm,
                                db=db,
                            )

                prof_fields_set = getattr(profile, "model_fields_set", set())
                cfg_fields_set = getattr(cfg, "model_fields_set", set())
                tg_enabled = (
                    bool(profile.notify_telegram)
                    if "notify_telegram" in prof_fields_set
                    else (bool(cfg.notify_telegram) if "notify_telegram" in cfg_fields_set else True)
                )
                if quiet_now:
                    logger.info(
                        "[%s] Тихие часы (%s) - вакансии накоплены в БД и войдут в следующий отчёт.",
                        profile.id,
                        cfg.delivery.quiet_hours,
                    )
                elif tg_enabled:
                    tg_limit = max(int(cfg.delivery.max_telegram_cards or 10), 100)
                    queue_total = db.count_pending_telegram(
                        profile.id,
                        profile.scoring.min_score,
                        strict_precheck=strict_precheck,
                    )
                    pending_tg = db.get_pending_telegram(
                        profile.id,
                        min_score=profile.scoring.min_score,
                        limit=tg_limit,
                        strict_precheck=strict_precheck,
                    )
                    for item in pending_tg:
                        item["_profile_id"] = profile.id
                        item["_profile_name"] = profile.name
                        item["_min_score"] = profile.scoring.min_score
                        item["_strict_precheck"] = strict_precheck

                    batch = tg_batches_by_chat.setdefault(
                        chat_id or "__default__",
                        {
                            "chat_id": chat_id,
                            "profile_names": [],
                            "profile_ids": [],
                            "total_collected": 0,
                            "total_scored": 0,
                            "total_matched": 0,
                            "cards": [],
                        },
                    )
                    batch["profile_names"].append(profile.name)
                    batch["profile_ids"].append(profile.id)
                    batch["total_collected"] += raw_count
                    batch["total_scored"] += scored_count
                    batch["total_matched"] += max(matched_count, queue_total)
                    batch["cards"].extend(pending_tg)

                pending_sheets = db.get_pending_sheets(
                    profile.id,
                    min_score=profile.scoring.min_score,
                    strict_precheck=strict_precheck,
                )
                if pending_sheets:
                    sheets = GoogleSheetsExporter(
                        sheet_id=settings.google_sheets_id,
                        credentials_source=settings.google_credentials_json,
                        base_dir=settings.base_dir,
                    )
                    exported = sheets.append_vacancies(pending_sheets)
                    for item in exported:
                        db.mark_exported_sheets(profile.id, item["source"], item["external_id"])
                    exported_sheets = len(exported)

            summary_report["profiles"][profile.id] = {
                "raw": raw_count,
                "checked": len(outcomes),
                "scored": scored_count,
                "matched": matched_count,
                "backfilled_letters": backfilled_letters,
                "pending_queue": 0 if dry_run else db.count_pending_scoring(profile.id),
                "rejected_suspicious": rej_suspicious,
                "rejected_high_risk": rej_high_risk,
                "errors": error_count,
                "sent_tg": 0,
                "exported_sheets": exported_sheets,
            }

        # 6b. Отправка ЕДИНОГО структурированного отчёта в Telegram за весь запуск
        if not dry_run and tg_batches_by_chat:
            for batch in tg_batches_by_chat.values():
                notifier = TelegramNotifier(settings.telegram_bot_token, batch["chat_id"])
                delivered = notifier.send_unified_report(
                    profile_names=batch["profile_names"],
                    total_collected=batch["total_collected"],
                    total_scored=batch["total_scored"],
                    total_matched=batch["total_matched"],
                    cards_to_send=batch["cards"],
                    run_mode=run_mode,
                    run_time_str=time_hm,
                    show_profile_header=len(batch["profile_names"]) > 1,
                    db=db,
                )
                for item in delivered:
                    pid = str(item.get("_profile_id") or item.get("profile_id") or "")
                    db.mark_sent_telegram(pid, str(item["source"]), str(item["external_id"]))
                    if pid in summary_report["profiles"]:
                        summary_report["profiles"][pid]["sent_tg"] += 1

        # 7. Локальный Excel/CSV отчёт (в dry_run пишем в отдельный файл, не затирая боевой!)
        if dry_run:
            dry_run_records.sort(key=lambda x: int(x.get("score", 0)), reverse=True)
            if dry_run_records:
                export_csv(dry_run_records, settings.output_dir / "dry_run_vacancies.csv")
                export_excel(dry_run_records, settings.output_dir / "dry_run_vacancies.xlsx")
                export_json(dry_run_records, settings.output_dir / "dry_run_vacancies.json")
                logger.info("Режим --dry-run: топ-5 оценённых вакансий:")
                for item in dry_run_records[:5]:
                    logger.info(
                        "  [%s | score=%d] %s | %s | %s",
                        item["profile_id"],
                        item["score"],
                        item["title"][:55],
                        item["source"],
                        item["url"],
                    )
        else:
            all_rows = db.get_all_vacancies(limit=cfg.delivery.export_limit)
            src_summary = db.get_source_summary()
            if all_rows:
                export_csv(all_rows, settings.output_dir / "vacancies.csv")
                export_excel(all_rows, settings.output_dir / "vacancies.xlsx", source_summary=src_summary)

        stats = db.get_stats()
        usage_msg = ""
        if router is not None and router.usage.calls > 0:
            usage_msg = (
                f" | LLM вызовов={router.usage.calls}, "
                f"токенов in={router.usage.input_tokens}/out={router.usage.output_tokens}"
            )
        logger.info(
            "=== Готово! В БД всего=%d | оценено успешно=%d | не удалось оценить (оставлено на авто-повтор)=%d | в Telegram=%d%s ===",
            stats["total"],
            stats["scored"],
            stats["ai_errors"],
            stats["sent_to_telegram"],
            usage_msg,
        )
        summary_report["db_stats"] = stats
        return summary_report
    finally:
        client.close()


def rescore_borderline_vacancies(
    settings: RuntimeSettings,
    *,
    profile_id: str | None = None,
    min_border: int = 35,
    max_border: int | None = None,
    limit: int | None = None,
    router: LLMRouter | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Переоценивает пограничные вакансии со статусом user_status='new' (min_border <= score < max_border) через v10.

    - НЕ трогает applied / interview / offer / rejected / irrelevant / skipped;
    - Берёт только активные источники профиля (исключая выключенные rabota/superjob);
    - Поднявшиеся в >= min_score автоматически прогоняет через Фазу 2 (аудит + письмо с letter_guard + original_cover_letter);
    - НЕ отправляет уведомления в Telegram и НЕ экспортирует в Sheets.
    """
    cfg = settings.config
    db = VacancyDB(settings.db_path, cfg.tz_offset_hours)
    db.sync_profiles(cfg.profiles)

    clean_pid = (profile_id or "").strip().lower()
    if clean_pid:
        profile = next((p for p in cfg.profiles if p.id == clean_pid), None)
        if profile is None:
            raise ValueError(f"Профиль '{profile_id}' не найден в конфигурации.")
    else:
        profile = next((p for p in cfg.profiles if p.enabled), cfg.profiles[0] if cfg.profiles else None)
        if profile is None:
            raise ValueError("В конфигурации нет настроенных профилей.")

    active_router = router if router is not None else LLMRouter.from_config(cfg.llm)
    if active_router is None or not active_router.is_available:
        raise RuntimeError("Нет настроенного LLM-провайдера для переоценки вакансий.")

    low_bound = max(0, int(min_border))
    threshold = int(max_border if max_border is not None else profile.scoring.min_score)
    if threshold <= low_bound:
        raise ValueError(f"Верхний порог ({threshold}) должен быть больше нижнего ({low_bound}).")

    active_sources = [
        src_name
        for src_name, is_on in profile.sources.enabled.items()
        if is_on and src_name not in ("rabota", "superjob")
    ]
    raw_candidates = db.get_borderline_vacancies(
        profile.id,
        min_score_low=low_bound,
        max_score_high=threshold,
        active_sources=active_sources,
        limit=limit,
    )

    # Исключаем компании из ЧС (и из YAML, и из blocked_companies), переводя их в skipped без траты LLM
    db_blocked = [
        str(b.get("company_raw") or b.get("company_norm") or "").strip()
        for b in db.get_blocked_companies(profile.id)
        if str(b.get("company_raw") or b.get("company_norm") or "").strip()
    ]
    effective_blacklist = [*profile.search.company_blacklist, *db_blocked]
    candidates: list[dict[str, Any]] = []
    skipped_blacklist = 0
    for row in raw_candidates:
        if is_blacklisted_company(str(row.get("company") or ""), effective_blacklist, title=str(row.get("title") or "")):
            db.block_company_and_skip_new(profile.id, str(row.get("company") or row.get("title") or ""))
            skipped_blacklist += 1
            continue
        candidates.append(row)

    total = len(candidates)
    if total == 0:
        if progress_cb:
            progress_cb(0, 0, "Подходящих пограничных вакансий не найдено.")
        return {
            "ok": True,
            "profile_id": profile.id,
            "min_border": low_bound,
            "max_border": threshold,
            "total_candidates": 0,
            "skipped_blacklist": skipped_blacklist,
            "rescored_count": 0,
            "promoted_count": 0,
            "demoted_count": 0,
            "errors_count": 0,
            "promoted": [],
            "top_dropped": [],
            "changes": [],
        }

    feedback_examples = db.get_feedback_examples(profile.id)
    learning_rules = db.list_learning_rules(profile.id, enabled_only=True, limit=20)
    decided_vacancies = db.get_decided_vacancies(profile.id, limit=250)
    letter_examples = db.list_letter_examples(profile.id, limit=30)

    logger.info(
        "[%s] Переоценка пограничных (%d..%d): кандидатов=%d (ЧС=%d), правил=%d, прецедентов=%d, эталонов=%d",
        profile.id,
        low_bound,
        threshold - 1,
        total,
        skipped_blacklist,
        len(learning_rules),
        len(decided_vacancies),
        len(letter_examples),
    )

    scorer = TwoPhaseScorer(
        router=active_router,
        profile=profile,
        feedback_examples=feedback_examples,
        learning_rules=learning_rules,
        decided_vacancies=decided_vacancies,
        letter_examples=letter_examples,
    )

    batch_size = max(1, int(profile.scoring.batch_size or 6))
    changes: list[dict[str, Any]] = []
    rescored_count = 0
    errors_count = 0
    processed = 0

    for offset in range(0, total, batch_size):
        chunk_rows = candidates[offset : offset + batch_size]
        chunk_vacs = [_record_from_db_row(r) for r in chunk_rows]
        if progress_cb:
            progress_cb(
                processed,
                total,
                f"Оцениваю батч {offset + 1}–{min(offset + len(chunk_rows), total)} из {total}...",
            )

        outcomes = scorer.score_vacancies(chunk_vacs)
        for row, out in zip(chunk_rows, outcomes, strict=True):
            processed += 1
            vid = int(row["id"])
            old_score = int(row.get("score") or 0)
            if out.status != "scored":
                errors_count += 1
                continue

            new_score = int(out.score)
            cover_txt = str(out.cover_letter or "").strip()
            orig_cover = str(out.original_cover_letter or cover_txt).strip()
            deep_audit_json = str(out.deep_audit_json or "").strip()
            has_cl = bool(out.has_apply_checklist)
            apply_cl = list(out.apply_checklist or [])
            letter_warns = list(out.letter_warnings or [])
            cl_model = str(out.cover_letter_model or out.llm_model or "").strip()

            # Если порог переоценки отличается от profile.scoring.min_score, но вакансия поднялась >= threshold без письма — догенерируем Фазу 2
            if new_score >= threshold and profile.scoring.generate_cover_letter and not cover_txt and not bool(row.get("has_test")):
                try:
                    gen = generate_cover_letter_for_vacancy(
                        {**row, "summary": out.summary, "pros": out.pros, "cons": out.cons},
                        profile,
                        active_router,
                        settings=settings,
                        learning_rules=learning_rules,
                        letter_examples=letter_examples,
                    )
                    cover_txt = str(gen.get("cover_letter") or "").strip()
                    orig_cover = cover_txt
                    has_cl = bool(gen.get("has_apply_checklist"))
                    apply_cl = list(gen.get("apply_checklist") or [])
                    letter_warns = list(gen.get("letter_warnings") or [])
                    cl_model = str(gen.get("llm_model") or cl_model).strip()
                except Exception as exc:
                    logger.warning("[%s] Не удалось догенерировать письмо для поднятой вакансии #%d: %s", profile.id, vid, exc)

            db.update_rescored_vacancy(
                vid,
                {
                    "score": new_score,
                    "summary": out.summary,
                    "pros": out.pros,
                    "cons": out.cons,
                    "red_flags": out.red_flags,
                    "ats_gaps": out.ats_gaps,
                    "llm_model": out.llm_model,
                    "cover_letter": cover_txt,
                    "original_cover_letter": orig_cover,
                    "cover_letter_model": cl_model,
                    "deep_audit_json": deep_audit_json,
                    "has_apply_checklist": has_cl,
                    "apply_checklist": apply_cl,
                    "letter_warnings": letter_warns,
                },
            )
            rescored_count += 1
            delta = new_score - old_score
            reason = (
                (out.pros or out.summary)
                if new_score >= threshold
                else (out.red_flags or out.cons or out.summary)
            )
            changes.append(
                {
                    "id": vid,
                    "title": str(row.get("title") or ""),
                    "company": str(row.get("company") or ""),
                    "source": str(row.get("source") or ""),
                    "url": str(row.get("url") or ""),
                    "old_score": old_score,
                    "new_score": new_score,
                    "delta": delta,
                    "promoted": new_score >= threshold,
                    "has_letter": bool(cover_txt),
                    "reason": str(reason or "").strip()[:260],
                }
            )

        if progress_cb:
            promoted_so_far = sum(1 for c in changes if c["promoted"])
            progress_cb(
                processed,
                total,
                f"Обработано {processed}/{total} (поднялись в >={threshold}: {promoted_so_far})",
            )

    promoted = sorted(
        [c for c in changes if c["promoted"]],
        key=lambda x: (-int(x["new_score"]), -int(x["delta"])),
    )
    dropped = sorted(
        [c for c in changes if int(c["delta"]) < 0],
        key=lambda x: (int(x["delta"]), int(x["new_score"])),
    )
    demoted_count = sum(1 for c in changes if int(c["delta"]) < 0)

    logger.info(
        "[%s] Переоценка завершена: переоценено=%d, поднялись в >=%d: %d, упали: %d, ошибок=%d",
        profile.id,
        rescored_count,
        threshold,
        len(promoted),
        demoted_count,
        errors_count,
    )
    return {
        "ok": True,
        "profile_id": profile.id,
        "min_border": low_bound,
        "max_border": threshold,
        "total_candidates": total,
        "skipped_blacklist": skipped_blacklist,
        "rescored_count": rescored_count,
        "promoted_count": len(promoted),
        "demoted_count": demoted_count,
        "errors_count": errors_count,
        "promoted": promoted,
        "top_dropped": dropped[:5],
        "changes": changes,
    }
