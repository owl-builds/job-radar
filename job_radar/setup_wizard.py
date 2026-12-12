"""Интерактивный мастер быстрого подключения (python main.py --setup).

Автоматически:
- подставляет актуальную модель Gemini (gemini-3.5-flash-lite + авто-fallback);
- определяет TELEGRAM_CHAT_ID через Bot API (getMe + getUpdates) и шлёт тестовое сообщение;
- определяет локальный часовой пояс (TZ_OFFSET_HOURS) по системным часам ПК;
- позволяет выбрать файл резюме (.pdf/.md/.txt) через стандартное окно Проводника;
- при повторном запуске умеет подхватить уже сохранённый .env без повторного ввода ключей.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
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

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"

OPENAI_COMPAT_PRESETS: dict[str, tuple[str, str, str]] = {
    "1": ("OpenRouter", "https://openrouter.ai/api/v1", "google/gemini-2.5-flash-lite"),
    "2": ("DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat"),
    "3": ("Groq", "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    "4": ("Ollama (локально)", "http://localhost:11434/v1", "qwen2.5:7b"),
}


def _ask(prompt: str, default: str = "", input_fn: Callable[[str], str] = input) -> str:
    suffix = f" [{default}] (Enter = оставить)" if default else ""
    val = input_fn(f"{prompt}{suffix}: ").strip()
    return val if val else default


def detect_local_tz_offset() -> int:
    """Определяет смещение локального часового пояса от UTC в часах."""
    offset = datetime.now().astimezone().utcoffset()
    if offset is None:
        return 3
    return int(round(offset.total_seconds() / 3600))


def pick_resume_file_dialog() -> str:
    """Открывает стандартное окно выбора файла ОС (.pdf/.md/.txt). Возвращает путь или ''."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        selected = filedialog.askopenfilename(
            title="Выбери файл резюме (.pdf, .md, .txt)",
            filetypes=[
                ("Резюме (*.pdf;*.md;*.txt)", "*.pdf *.md *.txt"),
                ("PDF файлы (*.pdf)", "*.pdf"),
                ("Текстовые файлы (*.md;*.txt)", "*.md *.txt"),
                ("Все файлы (*.*)", "*.*"),
            ],
        )
        root.destroy()
        return str(selected or "").strip()
    except Exception:
        return ""


def _tg_get(token: str, method: str, timeout: int = 10) -> dict[str, Any] | None:
    try:
        resp = requests.get(f"https://api.telegram.org/bot{token}/{method}", timeout=timeout)
        if resp.ok:
            data = resp.json()
            if data.get("ok"):
                return data
    except Exception:
        return None
    return None


def _extract_chat_from_updates(updates_payload: dict[str, Any] | None) -> tuple[str, str]:
    """Ищет последний личный chat_id в ответе getUpdates."""
    if not updates_payload:
        return "", ""
    results = updates_payload.get("result") or []
    for upd in reversed(results):
        msg = upd.get("message") or upd.get("edited_message") or (upd.get("callback_query") or {}).get("message")
        if not isinstance(msg, dict):
            continue
        chat = msg.get("chat") or {}
        cid = str(chat.get("id") or "").strip()
        if cid:
            name = str(chat.get("username") or chat.get("first_name") or "").strip()
            return cid, name
    return "", ""


def auto_detect_telegram_chat_id(
    token: str,
    input_fn: Callable[[str], str] = input,
) -> str:
    """Проверяет токен бота через getMe и автоматически определяет TELEGRAM_CHAT_ID из getUpdates."""
    me = _tg_get(token, "getMe")
    bot_username = ""
    if me and isinstance(me.get("result"), dict):
        bot_username = str(me["result"].get("username") or "").strip()
        if bot_username:
            print(f"   [OK] Бот найден: @{bot_username} (https://t.me/{bot_username})")
    else:
        print("   [!] Не удалось проверить токен через Telegram API (проверь токен или интернет).")

    cid, name = _extract_chat_from_updates(_tg_get(token, "getUpdates?limit=20"))
    if not cid and bot_username:
        print(f"   -> Открой своего бота https://t.me/{bot_username} и нажми Start (/start) или напиши любое слово.")
        input_fn("   -> Как нажмёшь /start — нажми Enter здесь: ")
        cid, name = _extract_chat_from_updates(_tg_get(token, "getUpdates?limit=20"))

    if cid:
        label = f" (@{name})" if name else ""
        print(f"   [OK] Chat ID определён автоматически: {cid}{label}")
        try:
            requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": cid,
                    "text": "✅ Universal AI Job Radar v2.1 успешно подключён к этому чату!",
                },
                timeout=10,
            )
        except Exception:
            pass
        return cid

    print("   Не удалось получить Chat ID автоматически.")
    print("   Где взять вручную: открой в Telegram @userinfobot -> /start -> скопируй число из поля Id.")
    return _ask("   TELEGRAM_CHAT_ID вручную (Enter — пропустить)", "", input_fn)


def _run_wizard_steps(base_dir: Path, input_fn: Callable[[str], str]) -> int:
    print("\n=== Быстрая настройка Universal AI Job Radar v2.1 ===\n")

    env_path = base_dir / ".env"
    tz_offset = detect_local_tz_offset()
    reuse_env = False

    if env_path.exists() and env_path.read_text(encoding="utf-8").strip():
        ans = _ask(
            "Найден уже настроенный файл .env. Оставить сохранённые ключи и перейти сразу к профилю? (y/n)",
            "y",
            input_fn,
        )
        reuse_env = ans.lower().startswith("y")

    if not reuse_env:
        # 1. LLM-провайдер (модель подставляется автоматически)
        print("1) Выбор нейросети (LLM):")
        print("   1 - Google Gemini (бесплатный ключ: https://aistudio.google.com/apikey)")
        print("   2 - OpenAI-compatible (OpenRouter / DeepSeek / Groq / Ollama)")
        llm_choice = _ask("Твой выбор (1 или 2)", "1", input_fn)

        env_lines: list[str] = []
        if llm_choice == "2":
            print("   Пресеты: 1=OpenRouter, 2=DeepSeek, 3=Groq, 4=Ollama, 5=Свой URL")
            preset_key = _ask("   Выбери пресет", "1", input_fn)
            if preset_key in OPENAI_COMPAT_PRESETS:
                p_name, base_url, model = OPENAI_COMPAT_PRESETS[preset_key]
                print(f"   [OK] Выбрано: {p_name} | URL={base_url} | модель={model}")
            else:
                base_url = _ask(
                    "   Base URL (например https://openrouter.ai/api/v1)",
                    "https://openrouter.ai/api/v1",
                    input_fn,
                )
                model = _ask("   Модель", "google/gemini-2.5-flash-lite", input_fn)
            api_key = _ask("   Вставь API-ключ (для локального Ollama можно нажать Enter)", "", input_fn)
            env_lines.extend(
                [
                    "LLM_PROVIDER=openai_compatible",
                    f"LLM_BASE_URL={base_url}",
                    f"LLM_MODEL={model}",
                    f"LLM_API_KEY={api_key}",
                ]
            )
        else:
            print("   Где взять ключ: https://aistudio.google.com/apikey -> Create API key")
            api_key = _ask("   Вставь GEMINI_API_KEY (Enter — добавить позже в .env)", "", input_fn)
            print(f"   [OK] Модель Gemini установлена автоматически: {DEFAULT_GEMINI_MODEL} (+ авто-fallback)")
            env_lines.extend(
                [
                    "LLM_PROVIDER=gemini",
                    f"GEMINI_API_KEY={api_key}",
                    f"GEMINI_MODEL={DEFAULT_GEMINI_MODEL}",
                ]
            )

        # 2. Telegram (Chat ID подставляется автоматически)
        print("\n2) Telegram-уведомления (можно нажать Enter, чтобы пропустить):")
        print("   Где взять токен: открой @BotFather -> /newbot -> скопируй токен вида 123456:AAH...")
        tg_token = _ask("   TELEGRAM_BOT_TOKEN", "", input_fn)
        tg_chat = auto_detect_telegram_chat_id(tg_token, input_fn=input_fn) if tg_token else ""

        sign = "+" if tz_offset >= 0 else ""
        print(f"   [OK] Часовой пояс определён автоматически по ПК: UTC{sign}{tz_offset}")

        env_lines.extend(
            [
                f"TELEGRAM_BOT_TOKEN={tg_token}",
                f"TELEGRAM_CHAT_ID={tg_chat}",
                f"TZ_OFFSET_HOURS={tz_offset}",
            ]
        )
        env_path.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
        print(f"[OK] Сохранён файл {env_path}")

    # 3. Профиль кандидата
    print("\n3) Настройка профиля поиска:")
    print("   1 - Выбрать файл резюме (.pdf/.md/.txt) через окно Проводника (рекомендуется)")
    print("   2 - Ввести путь к файлу резюме вручную")
    print("   3 - Заполнить профиль вручную (за 30 секунд)")
    prof_mode = _ask("Выбери способ (1, 2 или 3)", "1", input_fn)

    resume_raw = ""
    if prof_mode == "1":
        print("   Открываю окно выбора файла резюме...")
        resume_raw = pick_resume_file_dialog()
        if resume_raw:
            print(f"   [OK] Выбран файл: {resume_raw}")
        else:
            print("   Файл не выбран — перехожу к ручному заполнению.")
    elif prof_mode == "2":
        resume_raw = _ask("   Путь к файлу резюме (.pdf/.md/.txt)", "", input_fn)

    profile: ProfileConfig | None = None
    yaml_text = ""

    if resume_raw:
        resume_path = Path(resume_raw.strip('"').strip("'"))
        if resume_path.exists():
            tmp_settings = load_runtime_settings(
                config_path=base_dir / "config.example.yaml",
                base_dir=base_dir,
                env_file=env_path,
            )
            router = LLMRouter.from_config(tmp_settings.config.llm)
            if router.is_available:
                print("   Анализирую резюме через AI (обычно 3-5 секунд)...")
                try:
                    text = extract_resume_file(resume_path)
                    profile, yaml_text = generate_profile_from_resume(router, text, language="ru")
                    print(f"   [OK] Профиль собран из резюме: {profile.name} ({profile.id})")
                except Exception as exc:
                    print(f"   [!] Не удалось разобрать резюме через AI ({exc}) — перехожу к ручному вводу.")
            else:
                print("   [!] Ключ LLM не указан — переключаюсь на ручное заполнение.")
        else:
            print(f"   [!] Файл не найден ({resume_path}) — переключаюсь на ручное заполнение.")

    if profile is None:
        role_name = _ask("Целевая роль (например: Python / AI разработчик)", "Python / AI Automation", input_fn)
        bio = _ask("Коротко о твоём опыте и стеке (1-3 предложения)", f"Специалист по направлению {role_name}.", input_fn)
        queries_raw = _ask("Поисковые запросы через запятую", "Python разработчик, AI автоматизация, Telegram бот", input_fn)
        queries = [q.strip() for q in queries_raw.split(",") if q.strip()]
        ft_raw = _ask("Редкие маркеры для поиска внутри описания HH (через запятую)", "Cursor, Claude, n8n", input_fn)
        fulltext = [q.strip() for q in ft_raw.split(",") if q.strip()]
        remote_ans = _ask("Только удалёнка? (y/n)", "y", input_fn).lower().startswith("y")
        cities_raw = "" if remote_ans else _ask("Разрешённые города для офиса/гибрида через запятую", "", input_fn)
        allowed_cities = [c.strip() for c in cities_raw.split(",") if c.strip()]
        min_sal_raw = _ask("Минимальная зарплата в рублях", "80000", input_fn)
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
    print(f"[OK] Создан профиль {prof_file}")

    # 4. Создаём config.yaml из шаблона, прописав созданный профиль
    cfg_example = base_dir / "config.example.yaml"
    cfg_raw = yaml.safe_load(cfg_example.read_text(encoding="utf-8")) if cfg_example.exists() else {"version": 2}
    cfg_raw["tz_offset_hours"] = tz_offset
    cfg_raw["profile_files"] = [f"profiles/{prof_file.name}"]
    cfg_raw["profiles"] = []
    cfg_path = base_dir / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg_raw, allow_unicode=True, sort_keys=False, width=110), encoding="utf-8")
    print(f"[OK] Создан конфиг {cfg_path}")

    print("\nГотово! Теперь запусти run_radar.bat (или: python main.py --dry-run --limit 6)")
    return 0


def run_setup_wizard(base_dir: Path, input_fn: Callable[[str], str] = input) -> int:
    """Точка входа мастера с аккуратной обработкой Ctrl+C."""
    try:
        return _run_wizard_steps(base_dir, input_fn=input_fn)
    except (KeyboardInterrupt, EOFError):
        print("\n[INFO] Настройка прервана пользователем. Уже сохранённый .env остался на месте — при повторном запуске его можно переиспользовать.")
        return 130
