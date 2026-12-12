"""Главный оркестратор пайплайна Universal AI Job Radar v2."""

from __future__ import annotations

import logging
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Any

from job_radar.config_schema import ProfileConfig, RuntimeSettings
from job_radar.db import VacancyDB
from job_radar.exporters.file_exporter import export_csv, export_excel
from job_radar.exporters.sheets_exporter import GoogleSheetsExporter
from job_radar.exporters.telegram_notifier import TelegramNotifier, is_quiet_hour
from job_radar.http_client import HttpClient
from job_radar.llm.router import LLMRouter
from job_radar.llm.scorer import TwoPhaseScorer
from job_radar.normalization import (
    has_stop_word,
    is_blacklisted_company,
    is_fuzzy_duplicate,
    is_real_company,
    is_too_old,
    is_wrong_city_office,
    make_fingerprint,
    matches_min_salary,
    normalize_company,
    normalize_title,
    parse_salary_range,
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


def _passes_static_filters(
    vac: Vacancy,
    profile: ProfileConfig,
    currency_rates: dict[str, float],
    *,
    check_geo: bool = False,
) -> str | None:
    """Проверяет статические фильтры. Возвращает причину отсева или None, если вакансия проходит."""
    search = profile.search
    if is_too_old(vac.published_at, search.max_age_days):
        return "age"
    if has_stop_word(vac.title, search.stop_words_title):
        return "stop_title"
    if has_stop_word(vac.description, search.stop_words_description):
        return "stop_desc"
    if is_blacklisted_company(vac.company, search.company_blacklist):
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
    return Vacancy(
        source=str(row["source"]),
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
        description=str(row.get("description") or ""),
        contacts=str(row.get("contacts") or ""),
        hydrated=True,
    )


def run_pipeline(
    settings: RuntimeSettings,
    *,
    profile_filter: str | None = None,
    dry_run: bool = False,
    limit: int | None = None,
    no_ai: bool = False,
    retry_errors_only: bool = False,
) -> dict[str, Any]:
    """Запускает полный пайплайн для всех активных профилей (или выбранного --profile)."""
    cfg = settings.config
    db = VacancyDB(settings.db_path, cfg.tz_offset_hours)
    tz = timezone(timedelta(hours=cfg.tz_offset_hours))
    now = datetime.now(tz)
    now_str = now.strftime("%Y-%m-%d %H:%M")
    run_id = uuid.uuid4().hex[:10]

    profiles = [p for p in cfg.profiles if p.enabled]
    if profile_filter:
        profiles = [p for p in profiles if p.id == profile_filter.lower()]
        if not profiles:
            raise ValueError(f"Активный профиль '{profile_filter}' не найден в конфигурации.")

    logger.info(
        "=== Старт AI Job Radar v2 (%s) | run=%s | профилей=%d | dry_run=%s | no_ai=%s ===",
        now_str,
        run_id,
        len(profiles),
        dry_run,
        no_ai,
    )

    router = None if no_ai else LLMRouter.from_config(cfg.llm)
    if not no_ai and (router is None or not router.is_available):
        logger.warning("Нет доступных API-ключей LLM — переключение в режим без AI-оценки.")

    client = HttpClient(cfg.http)
    dry_run_records: list[dict[str, Any]] = []
    summary_report: dict[str, Any] = {"run_id": run_id, "profiles": {}}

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

            if not retry_errors_only:
                # 2. Параллельный сбор всех включённых источников
                fetch_results = _collect_profile_sources(profile, ctx, cfg.http.max_workers)
                raw_vacancies: list[Vacancy] = []
                for res in fetch_results:
                    raw_vacancies.extend(res.items)
                raw_count = len(raw_vacancies)
                logger.info("[%s] Собрано сырых вакансий: %d", profile.id, raw_count)

                # 3. Быстрая фильтрация + дедупликация v2 (ID + нормализованный FP + RapidFuzz)
                existing_pairs = db.get_recent_dedup_pairs(profile.id, days=30)
                batch_keys: set[tuple[str, str]] = set()
                batch_fps: set[str] = set()
                batch_pairs: list[tuple[str, str]] = []
                skip_stats: dict[str, int] = {
                    "dup": 0,
                    "fuzzy": 0,
                    "age": 0,
                    "stop_title": 0,
                    "stop_desc": 0,
                    "blacklist": 0,
                    "salary": 0,
                }

                for vac in raw_vacancies:
                    key = (vac.source, vac.external_id)
                    fp = make_fingerprint(vac.title, vac.company)
                    real_comp = is_real_company(vac.company)

                    if key in batch_keys or (real_comp and fp in batch_fps):
                        skip_stats["dup"] += 1
                        continue

                    reason = _passes_static_filters(vac, profile, cfg.currency_rates)
                    if reason:
                        skip_stats[reason] += 1
                        continue

                    if db.is_seen(profile.id, vac.source, vac.external_id, vac.title, vac.company):
                        skip_stats["dup"] += 1
                        continue

                    if real_comp and is_fuzzy_duplicate(
                        vac.title,
                        vac.company,
                        existing_pairs + batch_pairs,
                        threshold=profile.search.fuzzy_dedup_threshold,
                    ):
                        skip_stats["fuzzy"] += 1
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

                # 4. Round-robin балансировка + Full-Text Hydration только для кандидатов на скоринг
                balanced = _round_robin_by_source(fresh_vacancies)
                slots_for_new = max(0, max_to_analyze - len(retry_vacancies))
                hydrate_limit = min(len(balanced), max(slots_for_new, profile.search.hydrate_top_n))
                to_hydrate = balanced[:hydrate_limit]

                hydrated_list, hydrated_counts = _hydrate_batch(to_hydrate, ctx, cfg.http.max_workers)

                # Записываем health-метрики каждого источника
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
                    reason = _passes_static_filters(vac, profile, cfg.currency_rates, check_geo=True)
                    if reason is not None:
                        skipped_post += 1
                        if not dry_run:
                            db.save_skipped(profile.id, vac.to_dict(), f"Отсеяно до AI ({reason})")
                        continue
                    if is_real_company(vac.company) and db.is_seen(
                        profile.id, vac.source, vac.external_id, vac.title, vac.company
                    ):
                        continue
                    post_hydrated.append(vac)
                if skipped_post:
                    logger.info("[%s] Отсеяно после чтения полного текста (гео/ЗП/стоп): %d", profile.id, skipped_post)
                fresh_to_score = post_hydrated[:slots_for_new]
            else:
                fresh_to_score = []

            to_analyze = (retry_vacancies + fresh_to_score)[:max_to_analyze]

            # 5. 2-фазный батч-скоринг
            scorer = TwoPhaseScorer(router=router, profile=profile)
            outcomes = scorer.score_vacancies(to_analyze)

            scored_count = 0
            error_count = 0
            for out in outcomes:
                key = (out.vacancy.source, out.vacancy.external_id)
                prev_attempts = attempts_map.get(key, 0)
                new_attempts = prev_attempts + (1 if out.status == "ai_error" else 0)
                if out.status == "scored":
                    scored_count += 1
                else:
                    error_count += 1

                record = {
                    **out.vacancy.to_dict(),
                    "profile_id": profile.id,
                    "status": out.status,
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
                    "created_at": now_str,
                }
                if dry_run:
                    dry_run_records.append(record)
                else:
                    db.upsert_vacancy(record)

            logger.info(
                "[%s] Итог AI-фазы: успешно=%d, ошибок=%d",
                profile.id,
                scored_count,
                error_count,
            )

            # 6. Внешняя доставка строго из очередей БД (не теряем вакансии при лимитах/сбоях!)
            sent_tg = 0
            exported_sheets = 0
            if not dry_run:
                chat_id = profile.telegram_chat_id_override.strip() or settings.telegram_chat_id
                notifier = TelegramNotifier(settings.telegram_bot_token, chat_id)

                if is_quiet_hour(now.hour, cfg.delivery.quiet_hours):
                    logger.info(
                        "[%s] Тихие часы (%s) — карточки накоплены в очереди БД и уйдут позже.",
                        profile.id,
                        cfg.delivery.quiet_hours,
                    )
                else:
                    queue_total = db.count_pending_telegram(profile.id, profile.scoring.min_score)
                    pending_tg = db.get_pending_telegram(
                        profile.id,
                        min_score=profile.scoring.min_score,
                        limit=cfg.delivery.max_telegram_cards,
                    )
                    delivered = notifier.send_digest(
                        profile_name=profile.name,
                        total_collected=raw_count,
                        new_analyzed=scored_count,
                        queue_total=queue_total,
                        cards_to_send=pending_tg,
                        show_profile_header=len(profiles) > 1,
                    )
                    for item in delivered:
                        db.mark_sent_telegram(profile.id, item["source"], item["external_id"])
                    sent_tg = len(delivered)

                    # Health-алерт по деградировавшим парсерам
                    if cfg.delivery.health_alert_threshold > 0:
                        unhealthy = db.get_unhealthy_sources(profile.id, cfg.delivery.health_alert_threshold)
                        if unhealthy:
                            logger.warning("[%s] Деградировавшие источники: %s", profile.id, [u["source"] for u in unhealthy])
                            notifier.send_health_alert(profile.name, unhealthy)

                pending_sheets = db.get_pending_sheets(profile.id, min_score=profile.scoring.min_score)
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
                "scored": scored_count,
                "errors": error_count,
                "sent_tg": sent_tg,
                "exported_sheets": exported_sheets,
            }

        # 7. Локальный Excel/CSV отчёт (в dry_run пишем в отдельный файл, не затирая боевой!)
        if dry_run:
            dry_run_records.sort(key=lambda x: int(x.get("score", 0)), reverse=True)
            if dry_run_records:
                export_csv(dry_run_records, settings.output_dir / "dry_run_vacancies.csv")
                export_excel(dry_run_records, settings.output_dir / "dry_run_vacancies.xlsx")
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
            "=== Готово! В БД всего=%d (оценено=%d, ошибок AI=%d, в Telegram=%d)%s ===",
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
