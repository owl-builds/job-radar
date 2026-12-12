"""Точка входа CLI для Universal AI Job Radar v2.

Примеры запуска:
  python main.py                                       # Боевой запуск всех активных профилей
  python main.py --dry-run --no-ai --limit 10          # Быстрая проверка парсеров без LLM и отправки
  python main.py --dry-run --limit 5                   # Тест с 2-фазным AI-скорингом (в dry_run_*.xlsx)
  python main.py --profile python_ai_engineer          # Запуск только одного профиля
  python main.py --bot                                 # Интерактивный Telegram-бот (кнопки, CRM, /run)
  python main.py --web --port 8080                     # Локальный Web Dashboard (Kanban CRM, аналитика)
  python main.py --scheduler --interval-min 30         # Автономный фоновый планировщик (удобно для Docker/VPS)
  python main.py --import-resume cv.pdf --out p.yaml   # Генерация YAML-профиля из PDF/MD/TXT резюме
  python main.py --check-config --config config.yaml   # Валидация конфигурации (v2 или legacy v1)
  python main.py --retry-errors                        # Повторная оценка только упавших (ai_error)
  python main.py --stats                               # Сводка по БД и здоровью источников
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from job_radar.config_schema import RuntimeSettings, load_runtime_settings
from job_radar.db import VacancyDB
from job_radar.llm.copilot import extract_resume_file, generate_profile_from_resume
from job_radar.llm.router import LLMRouter
from job_radar.pipeline import run_pipeline


def setup_logging(settings: RuntimeSettings, verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    log_file = settings.logs_dir / "job_radar.log"
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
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
            f"    - [{p.id}] {p.name} | enabled={p.enabled} | queries={len(p.search.queries)} "
            f"| min_score={p.scoring.min_score} | batch={p.scoring.batch_size} | sources={', '.join(enabled_src)}"
        )
    print(
        f"  LLM primary: {cfg.llm.primary.provider}:{cfg.llm.primary.model} "
        f"(ключ найден: {'да' if bool(cfg.llm.primary.resolve_api_key()) else 'нет'})"
    )
    print(f"  LLM fallbacks: {len(cfg.llm.fallbacks)} | активных провайдеров в роутере: {len(router.providers)}")
    print(f"  Telegram настроен: {'да' if bool(settings.telegram_bot_token and settings.telegram_chat_id) else 'нет'}")
    print(f"  Google Sheets настроен: {'да' if bool(settings.google_sheets_id) else 'нет'}")


def _print_stats(settings: RuntimeSettings, profile_filter: str | None = None) -> None:
    db = VacancyDB(settings.db_path, settings.config.tz_offset_hours)
    analytics = db.get_analytics(profile_id=profile_filter)
    stats = analytics["stats"]
    stages = analytics["stages"]
    print(f"БД: {settings.db_path}")
    print(
        f"Всего вакансий: {stats['total']} | Оценено AI: {stats['scored']} (ср. балл: {stats['avg_score']}) | "
        f"Ошибок AI: {stats['ai_errors']} | В Telegram: {stats['sent_to_telegram']}"
    )
    print(
        f"Воронка CRM: новые={stages['new']} | избранные={stages['saved']} | "
        f"отклики={stages['applied']} | собесы={stages['interview']} | офферы={stages['offer']}"
    )
    rows = analytics["sources"]
    if rows:
        print("\nСводка по источникам:")
        print(f"{'Источник':<16} {'Всего':>7} {'Оцен.':>7} {'Ошиб.':>7} {'Ср.балл':>9} {'Макс':>6} {'В TG':>6}")
        for r in rows:
            avg_s = r["avg_score"] if r["avg_score"] is not None else 0.0
            print(
                f"{r['source_group']:<16} {r['total']:>7} {r['scored']:>7} {r['ai_errors']:>7} "
                f"{avg_s:>9.1f} {r['max_score']:>6} {r['sent_tg']:>6}"
            )
    if analytics["top_skill_gaps"]:
        gaps_str = ", ".join(f"{g['skill']} ({g['count']})" for g in analytics["top_skill_gaps"][:8])
        print(f"\nТоп Skill-Gaps: {gaps_str}")
    for prof in settings.config.profiles:
        if profile_filter and prof.id != profile_filter.lower():
            continue
        unhealthy = db.get_unhealthy_sources(prof.id, settings.config.delivery.health_alert_threshold)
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
    print("Добавь этот путь в profile_files внутри config.yaml и проверь через: python main.py --check-config")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Universal AI Job Radar v2")
    parser.add_argument("--config", type=Path, default=None, help="Путь к YAML-файлу конфигурации")
    parser.add_argument("--profile", type=str, default=None, help="Запустить только указанный ID профиля")
    parser.add_argument("--dry-run", action="store_true", help="Тестовый запуск без записи в БД, Telegram и Sheets")
    parser.add_argument("--limit", type=int, default=None, help="Максимум вакансий на AI-анализ за запуск")
    parser.add_argument("--no-ai", action="store_true", help="Отключить запросы к LLM (проверить только парсеры)")
    parser.add_argument("--retry-errors", action="store_true", help="Переанализировать только вакансии со status='ai_error'")
    parser.add_argument("--check-config", action="store_true", help="Проверить корректность конфига и выйти")
    parser.add_argument("--stats", action="store_true", help="Показать статистику БД, CRM и здоровье источников")
    parser.add_argument("--bot", action="store_true", help="Запустить интерактивный Telegram-бот (long-polling)")
    parser.add_argument("--web", action="store_true", help="Запустить локальный Web Dashboard (FastAPI)")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Хост для --web (по умолчанию 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Порт для --web (по умолчанию 8080)")
    parser.add_argument("--scheduler", action="store_true", help="Запустить автономный фоновый цикл сбора по таймеру")
    parser.add_argument("--interval-min", type=int, default=30, help="Интервал между прогонами в минутах для --scheduler")
    parser.add_argument("--import-resume", type=Path, default=None, help="Путь к резюме (.pdf/.md/.txt) для генерации профиля")
    parser.add_argument("--out", type=Path, default=None, help="Куда сохранить YAML при --import-resume")
    parser.add_argument("--lang", type=str, default="ru", choices=["ru", "en"], help="Язык профиля при --import-resume")
    parser.add_argument("--verbose", action="store_true", help="Подробное логирование (DEBUG)")
    args = parser.parse_args(argv)

    try:
        settings = load_runtime_settings(config_path=args.config)
    except Exception as exc:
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

    if args.bot:
        from job_radar.bot import InteractiveTelegramBot

        InteractiveTelegramBot(settings).run_forever()
        return 0

    if args.web:
        from job_radar.web.app import run_web_server

        run_web_server(settings, host=args.host, port=args.port)
        return 0

    if args.scheduler:
        interval_sec = max(60, int(args.interval_min) * 60)
        log = logging.getLogger("scheduler")
        log.info("Фоновый планировщик запущен (интервал: %d мин). Ctrl+C для остановки.", args.interval_min)
        while True:
            try:
                run_pipeline(
                    settings,
                    profile_filter=args.profile,
                    dry_run=args.dry_run,
                    limit=args.limit,
                    no_ai=args.no_ai,
                )
            except KeyboardInterrupt:
                log.info("Планировщик остановлен по Ctrl+C.")
                break
            except Exception as exc:
                log.error("Ошибка очередного прогона планировщика: %s", exc)
            try:
                time.sleep(interval_sec)
            except KeyboardInterrupt:
                log.info("Планировщик остановлен по Ctrl+C.")
                break
        return 0

    run_pipeline(
        settings,
        profile_filter=args.profile,
        dry_run=args.dry_run,
        limit=args.limit,
        no_ai=args.no_ai,
        retry_errors_only=args.retry_errors,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
