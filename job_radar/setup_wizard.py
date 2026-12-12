"""Интерактивный мастер быстрого подключения (python main.py --setup)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import yaml

from job_radar.config_schema import (
    FilterConfig,
    ProfileConfig,
    ScoringConfig,
    SourcesConfig,
    load_runtime_settings,
)
from job_radar.llm.copilot import extract_resume_file, generate_profile_from_resume
from job_radar.llm.router import LLMRouter


def _ask(prompt: str, default: str = "", input_fn: Callable[[str], str] = input) -> str:
    suffix = f" [{default}]" if default else ""
    val = input_fn(f"{prompt}{suffix}: ").strip()
    return val if val else default


def run_setup_wizard(base_dir: Path, input_fn: Callable[[str], str] = input) -> int:
    """Пошагово создаёт .env, config.yaml и персональный профиль в profiles/*.local.yaml."""
    print("\n=== Быстрая настройка Universal AI Job Radar v2.1 ===\n")

    # 1. LLM-провайдер
    print("1) Выбор нейросети (LLM):")
    print("   1 — Google Gemini (бесплатный ключ на https://aistudio.google.com/apikey)")
    print("   2 — OpenAI-compatible (OpenRouter / DeepSeek / Groq / OpenAI / Ollama)")
    llm_choice = _ask("Твой выбор (1 или 2)", "1", input_fn)

    env_lines: list[str] = []
    if llm_choice == "2":
        base_url = _ask("Base URL (например https://openrouter.ai/api/v1)", "https://openrouter.ai/api/v1", input_fn)
        model = _ask("Модель", "google/gemini-2.5-flash-lite", input_fn)
        api_key = _ask("API-ключ (LLM_API_KEY)", "", input_fn)
        env_lines.extend(
            [
                "LLM_PROVIDER=openai_compatible",
                f"LLM_BASE_URL={base_url}",
                f"LLM_MODEL={model}",
                f"LLM_API_KEY={api_key}",
            ]
        )
    else:
        api_key = _ask("Вставь GEMINI_API_KEY (можно оставить пустым и добавить позже)", "", input_fn)
        model = _ask("Модель Gemini", "gemini-2.5-flash-lite", input_fn)
        env_lines.extend(
            [
                "LLM_PROVIDER=gemini",
                f"GEMINI_API_KEY={api_key}",
                f"GEMINI_MODEL={model}",
            ]
        )

    # 2. Telegram и часовой пояс
    print("\n2) Telegram-уведомления (можно пропустить и добавить позже в .env):")
    tg_token = _ask("TELEGRAM_BOT_TOKEN (от @BotFather)", "", input_fn)
    tg_chat = _ask("TELEGRAM_CHAT_ID (от @userinfobot)", "", input_fn)
    tz_offset = _ask("Часовой пояс от UTC (3=МСК, 5=Астана/Екб, 7=НСК)", "3", input_fn)

    env_lines.extend(
        [
            f"TELEGRAM_BOT_TOKEN={tg_token}",
            f"TELEGRAM_CHAT_ID={tg_chat}",
            f"TZ_OFFSET_HOURS={tz_offset}",
        ]
    )

    env_path = base_dir / ".env"
    env_path.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    print(f"OK: сохранён файл {env_path}")

    # 3. Профиль кандидата
    print("\n3) Настройка профиля поиска:")
    resume_raw = _ask("Путь к файлу резюме (.pdf/.md/.txt) для автогенерации профиля (Enter — заполнить вручную)", "", input_fn)

    profile: ProfileConfig | None = None
    yaml_text = ""

    if resume_raw:
        resume_path = Path(resume_raw.strip('"').strip("'"))
        if resume_path.exists():
            # Временно загрузим базовый конфиг и .env для LLMRouter
            tmp_settings = load_runtime_settings(
                config_path=base_dir / "config.example.yaml",
                base_dir=base_dir,
                env_file=env_path,
            )
            router = LLMRouter.from_config(tmp_settings.config.llm)
            if router.is_available:
                print("Анализирую резюме через AI...")
                text = extract_resume_file(resume_path)
                profile, yaml_text = generate_profile_from_resume(router, text, language="ru")
            else:
                print("Ключ LLM не указан — переключаюсь на быстрое ручное заполнение.")
        else:
            print(f"Файл не найден ({resume_path}) — переключаюсь на быстрое ручное заполнение.")

    if profile is None:
        role_name = _ask("Целевая роль (например: Python / AI разработчик)", "Python / AI Automation", input_fn)
        bio = _ask("Коротко о твоём опыте и стеке (1-3 предложения)", f"Специалист по направлению {role_name}.", input_fn)
        queries_raw = _ask("Поисковые запросы через запятую", "Python разработчик, AI автоматизация, Telegram бот", input_fn)
        queries = [q.strip() for q in queries_raw.split(",") if q.strip()]
        ft_raw = _ask("Редкие маркеры для поиска внутри описания HH (через запятую, опционально)", "Cursor, Claude, n8n", input_fn)
        fulltext = [q.strip() for q in ft_raw.split(",") if q.strip()]
        remote_ans = _ask("Только удалёнка? (y/n)", "y", input_fn).lower().startswith("y")
        cities_raw = "" if remote_ans else _ask("Разрешённые города для офиса/гибрида через запятую", "", input_fn)
        allowed_cities = [c.strip() for c in cities_raw.split(",") if c.strip()]
        min_sal_raw = _ask("Минимальная зарплата в рублях (пусто — без фильтра)", "80000", input_fn)
        min_sal = int(min_sal_raw) if min_sal_raw.isdigit() else None

        profile = ProfileConfig(
            id="my_track",
            name=role_name,
            enabled=True,
            language="ru",
            bio=bio,
            search=FilterConfig(
                queries=queries or ["Python разработчик"],
                fulltext_queries=fulltext,
                tg_keywords=[q.lower() for q in (queries + fulltext)],
                remote_only=remote_ans,
                allowed_office_cities=allowed_cities,
                min_salary=min_sal,
                salary_currency="RUB",
            ),
            scoring=ScoringConfig(),
            sources=SourcesConfig(
                telegram_channels=[
                    "job_python",
                    "bot_jobs",
                    "remoteit",
                    "careerspace",
                    "normrabota",
                    "finder_jobs",
                    "remote_jobs_ru",
                ]
            ),
        )
        yaml_text = yaml.safe_dump(
            profile.model_dump(mode="json"),
            allow_unicode=True,
            sort_keys=False,
            width=110,
        )

    profiles_dir = base_dir / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    prof_file = profiles_dir / f"{profile.id}.local.yaml"
    prof_file.write_text(yaml_text, encoding="utf-8")
    print(f"OK: создан профиль {prof_file}")

    # 4. Создаём config.yaml из шаблона, прописав созданный профиль
    cfg_example = base_dir / "config.example.yaml"
    cfg_raw = yaml.safe_load(cfg_example.read_text(encoding="utf-8")) if cfg_example.exists() else {"version": 2}
    cfg_raw["tz_offset_hours"] = int(tz_offset) if tz_offset.lstrip("-").isdigit() else 3
    cfg_raw["profile_files"] = [f"profiles/{prof_file.name}"]
    cfg_raw["profiles"] = []
    cfg_path = base_dir / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg_raw, allow_unicode=True, sort_keys=False, width=110), encoding="utf-8")
    print(f"OK: создан конфиг {cfg_path}")

    print("\nГотово! Проверь работу командами:")
    print("  1) python main.py --check-config")
    print("  2) python main.py --dry-run --limit 6")
    print("  3) python main.py")
    return 0
