"""Точка входа CLI для Отклик (Otklik) v4.3.0.

Примеры запуска:
  python main.py --gui                                 # Простое GUI-окно настройки, правки и запуска
  python main.py --setup                               # Консольный мастер быстрой настройки
  python main.py --import-resume cv.pdf --out p.yaml   # Генерация YAML-профиля из PDF/MD/TXT резюме
  python main.py --check-config                        # Валидация конфигурации (v2 или legacy v1)
  python main.py --dry-run --no-ai --limit 10          # Быстрая проверка парсеров без LLM и отправки
  python main.py --dry-run --limit 6                   # Тест с 2-фазным AI-скорингом (в dry_run_*.xlsx)
  python main.py                                       # Боевой запуск всех активных профилей
  python main.py --profile my_track                    # Запуск только одного профиля
  python main.py --retry-errors                        # Повторная оценка только упавших (ai_error)
  python main.py --stats                               # Сводка по БД и здоровью источников
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from job_radar.config_schema import RuntimeSettings, load_runtime_settings, resolve_base_dir
from job_radar.db import VacancyDB
from job_radar.llm.copilot import extract_resume_file, generate_profile_from_resume
from job_radar.llm.router import LLMRouter
from job_radar.pipeline import rescore_borderline_vacancies, run_pipeline


def _is_headless_pythonw() -> bool:
    """Определяет фоновый запуск без консоли (pythonw.exe / Планировщик Windows)."""
    exe_name = Path(sys.executable or "").name.lower()
    if "pythonw" in exe_name:
        return True
    return sys.stdout is None


def setup_logging(settings: RuntimeSettings, verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    log_file = settings.logs_dir / "job_radar.log"
    handlers: list[logging.Handler] = [logging.FileHandler(log_file, encoding="utf-8")]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def _print_check_config(settings: RuntimeSettings) -> None:
    cfg = settings.config
    router = LLMRouter.from_config(cfg.llm)
    print(f"OK: конфиг валиден ({settings.config_path})")
    if settings.is_legacy_migrated:
        print("  Формат: legacy v1 (автоматически мигрирован в v2)")
    else:
        print(f"  Формат: v{cfg.version}")
    print(f"  Профилей: {len(cfg.profiles)} (активных: {sum(1 for p in cfg.profiles if p.enabled)})")
    for p in cfg.profiles:
        enabled_src = [k for k, v in p.sources.enabled.items() if v]
        print(
            f"    - [{p.id}] {p.name} | queries={len(p.search.queries)}+{len(p.search.fulltext_queries)}ft "
            f"| min_score={p.scoring.min_score} | batch={p.scoring.batch_size} | sources={', '.join(enabled_src)}"
        )
    print(
        f"  LLM primary: {cfg.llm.primary.provider}:{cfg.llm.primary.model} "
        f"(ключ найден: {'да' if bool(cfg.llm.primary.resolve_api_key()) else 'нет'})"
    )
    print(f"  Активных провайдеров в роутере (с fallback): {len(router.providers)}")
    print(f"  Telegram настроен: {'да' if bool(settings.telegram_bot_token and settings.telegram_chat_id) else 'нет'}")
    print(f"  Google Sheets настроен: {'да' if bool(settings.google_sheets_id) else 'нет'}")


def _print_stats(settings: RuntimeSettings, profile_filter: str | None = None) -> None:
    db = VacancyDB(settings.db_path, settings.config.tz_offset_hours)
    stats = db.get_stats(profile_id=profile_filter)
    print(f"БД: {settings.db_path}")
    print(
        f"Всего записей: {stats['total']} | Оценено AI: {stats['scored']} | "
        f"Ошибок AI: {stats['ai_errors']} | В Telegram: {stats['sent_to_telegram']} | "
        f"В Sheets: {stats['exported_to_sheets']}"
    )
    rows = db.get_source_summary(profile_id=profile_filter)
    if rows:
        print("\nСводка по источникам:")
        print(f"{'Источник':<16} {'Всего':>7} {'Оцен.':>7} {'Ошиб.':>7} {'Ср.балл':>9} {'Макс':>6} {'В TG':>6}")
        for r in rows:
            avg_s = r["avg_score"] if r["avg_score"] is not None else 0.0
            print(
                f"{r['source_group']:<16} {r['total']:>7} {r['scored']:>7} {r['ai_errors']:>7} "
                f"{avg_s:>9.1f} {r['max_score']:>6} {r['sent_tg']:>6}"
            )
    from job_radar.sources.registry import ensure_builtin_sources_loaded, get_source

    ensure_builtin_sources_loaded()
    for prof in settings.config.profiles:
        if profile_filter and prof.id != profile_filter.lower():
            continue
        active_source_names = {
            name
            for name, is_on in prof.sources.enabled.items()
            if is_on and get_source(name) is not None
        }
        unhealthy = db.get_unhealthy_sources(
            prof.id,
            settings.config.delivery.health_alert_threshold,
            active_sources=active_source_names,
        )
        if unhealthy:
            print(f"\n[!] Деградировавшие источники ({prof.id}):")
            for u in unhealthy:
                print(f"  - {u['source']} ({u['consecutive_failures']} раз подряд): {u['last_error']}")


def _run_import_resume(settings: RuntimeSettings, resume_path: Path, out_path: Path | None, lang: str) -> int:
    router = LLMRouter.from_config(settings.config.llm)
    if not router.is_available:
        print("Ошибка: для импорта резюме нужен настроенный LLM API-ключ в .env.", file=sys.stderr)
        return 2
    text = extract_resume_file(resume_path)
    profile, yaml_text = generate_profile_from_resume(router, text, language=lang)
    target = out_path or (settings.base_dir / "profiles" / f"{profile.id}.local.yaml")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml_text, encoding="utf-8")
    print(f"OK: профиль '{profile.name}' ({profile.id}) сохранён в {target}")
    print("Добавь этот путь в profile_files внутри config.yaml и проверь: python main.py --check-config")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Отклик (Otklik) v4.3.0 - Ищет подходящие вакансии. Пишет честные отклики."
    )
    parser.add_argument("--gui", action="store_true", help="Открыть GUI-окно настройки, редактирования и запуска")
    parser.add_argument("--setup", action="store_true", help="Консольный мастер быстрой настройки")
    parser.add_argument("--config", type=Path, default=None, help="Путь к YAML-файлу конфигурации")
    parser.add_argument("--profile", type=str, default=None, help="Запустить только указанный ID профиля")
    parser.add_argument("--dry-run", action="store_true", help="Тестовый запуск без записи в БД, Telegram и Sheets")
    parser.add_argument("--limit", type=int, default=None, help="Максимум вакансий на AI-анализ за запуск")
    parser.add_argument(
        "--target-matches",
        type=int,
        default=None,
        help="Оценивать кандидатов батчами, пока не наберётся N подходящих вакансий (score >= min_score)",
    )
    parser.add_argument("--no-ai", action="store_true", help="Отключить запросы к LLM (проверить только парсеры)")
    parser.add_argument("--retry-errors", action="store_true", help="Переанализировать только вакансии со status='ai_error'")
    parser.add_argument(
        "--rescore-borderline",
        action="store_true",
        help="Переоценить пограничные вакансии (35 <= score < min_score, status='new') через актуальный движок v4.0 без отправки в Telegram",
    )
    parser.add_argument("--min-border", type=int, default=35, help="Нижняя граница балла для --rescore-borderline (по умолчанию 35)")
    parser.add_argument("--check-config", action="store_true", help="Проверить корректность конфига и выйти")
    parser.add_argument("--stats", action="store_true", help="Показать статистику БД и здоровье источников")
    parser.add_argument("--import-resume", type=Path, default=None, help="Путь к резюме (.pdf/.md/.txt) для генерации профиля")
    parser.add_argument("--out", type=Path, default=None, help="Куда сохранить YAML при --import-resume")
    parser.add_argument("--lang", type=str, default="ru", choices=["ru", "en"], help="Язык профиля при --import-resume")
    parser.add_argument("--scheduled", action="store_true", help="Пометка автоматического запуска по таймеру (Планировщик)")
    parser.add_argument("--verbose", action="store_true", help="Подробное логирование (DEBUG)")
    args = parser.parse_args(argv)

    if args.gui:
        from job_radar.gui_setup import run_gui_app

        return run_gui_app(resolve_base_dir())

    if args.setup:
        from job_radar.setup_wizard import run_setup_wizard

        return run_setup_wizard(resolve_base_dir())

    try:
        settings = load_runtime_settings(config_path=args.config)
    except Exception as exc:
        if sys.stderr is not None:
            print(f"Ошибка загрузки конфигурации: {exc}", file=sys.stderr)
        return 2

    if args.check_config:
        _print_check_config(settings)
        return 0

    if args.stats:
        _print_stats(settings, profile_filter=args.profile)
        return 0

    setup_logging(settings, verbose=args.verbose)

    if args.import_resume is not None:
        return _run_import_resume(settings, args.import_resume, args.out, args.lang)

    if args.rescore_borderline:
        res = rescore_borderline_vacancies(
            settings,
            profile_id=args.profile,
            min_border=args.min_border,
            limit=args.limit,
        )
        print(
            f"Переоценено: {res['rescored_count']}/{res['total_candidates']} | "
            f"Поднялись в >={res['max_border']}: {res['promoted_count']} | "
            f"Упали: {res['demoted_count']} | Ошибок: {res['errors_count']}"
        )
        if res["promoted"]:
            print("\nПоднялись выше порога:")
            for item in res["promoted"]:
                print(
                    f"  - [{item['old_score']} -> {item['new_score']}] {item['title']} ({item['company']}) | {item['reason']}"
                )
        if res["top_dropped"]:
            print("\nТоп-5 сильнее всего упавших:")
            for item in res["top_dropped"]:
                print(
                    f"  - [{item['old_score']} -> {item['new_score']}] {item['title']} ({item['company']}) | {item['reason']}"
                )
        return 0

    run_mode = "scheduled" if (args.scheduled or _is_headless_pythonw()) else "manual"
    summary_report = run_pipeline(
        settings,
        profile_filter=args.profile,
        dry_run=args.dry_run,
        limit=args.limit,
        target_matches=args.target_matches,
        no_ai=args.no_ai,
        retry_errors_only=args.retry_errors,
        run_mode=run_mode,
    )
    if not args.dry_run and isinstance(summary_report, dict):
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
                    if (args.profile and p.id == args.profile) or (not args.profile and p.enabled)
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
