"""Единое GUI-окно настройки и запуска Universal AI Job Radar (на встроенном tkinter/ttk, 0 доп. зависимостей).

Позволяет в одном окне:
- загрузить, просмотреть и отредактировать .env, config.yaml и профиль;
- автоматически определить TELEGRAM_CHAT_ID и локальный часовой пояс;
- загрузить резюме (.pdf/.md/.txt) через Проводник и заполнить форму через AI;
- сохранить настройки, выполнить тестовый прогон (--dry-run) или боевой запуск с живым логом.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests
import yaml
from dotenv import dotenv_values

from job_radar.config_schema import (
    FilterConfig,
    ProfileConfig,
    ScoringConfig,
    SourcesConfig,
    load_runtime_settings,
)
from job_radar.llm.copilot import extract_resume_file, generate_profile_from_resume
from job_radar.llm.router import LLMRouter
from job_radar.pipeline import run_pipeline
from job_radar.setup_wizard import (
    DEFAULT_GEMINI_MODEL,
    _extract_chat_from_updates,
    _tg_get,
    detect_local_tz_offset,
)

PROVIDER_PRESETS: dict[str, tuple[str, str, str]] = {
    "Google Gemini (бесплатно)": ("gemini", "", DEFAULT_GEMINI_MODEL),
    "OpenRouter": ("openai_compatible", "https://openrouter.ai/api/v1", "google/gemini-2.5-flash-lite"),
    "DeepSeek": ("openai_compatible", "https://api.deepseek.com/v1", "deepseek-chat"),
    "Groq": ("openai_compatible", "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    "Ollama (локально)": ("openai_compatible", "http://localhost:11434/v1", "qwen2.5:7b"),
    "Свой OpenAI-compatible": ("openai_compatible", "", ""),
}

ALL_SOURCES: list[tuple[str, str]] = [
    ("hh", "hh.ru"),
    ("hh_kz", "hh.kz"),
    ("zarplata", "Зарплата.ру"),
    ("habr", "Хабр Карьера"),
    ("geekjob", "Geekjob"),
    ("getmatch", "Getmatch"),
    ("rabota", "Работа.ру"),
    ("superjob", "SuperJob"),
    ("telegram", "Telegram-каналы"),
    ("remotive", "Remotive (EN)"),
    ("remoteok", "RemoteOK (EN)"),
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


@dataclass
class GuiFormState:
    provider_label: str = "Google Gemini (бесплатно)"
    api_key: str = ""
    model: str = DEFAULT_GEMINI_MODEL
    base_url: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    tz_offset_hours: int = field(default_factory=detect_local_tz_offset)

    profile_id: str = "my_track"
    profile_name: str = "Python / AI Automation"
    language: str = "ru"
    bio: str = ""
    must_have: list[str] = field(default_factory=list)
    nice_to_have: list[str] = field(default_factory=list)
    deal_breakers: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=lambda: ["Python разработчик", "AI автоматизация", "Telegram бот"])
    fulltext_queries: list[str] = field(default_factory=lambda: ["Cursor", "Claude", "n8n"])
    tg_keywords: list[str] = field(default_factory=lambda: ["python", "ai", "llm", "telegram", "n8n", "бот"])
    stop_words_title: list[str] = field(default_factory=lambda: ["senior", "head of", "1с", "java ", "c++", "ios", "android"])
    remote_only: bool = True
    allowed_office_cities: list[str] = field(default_factory=list)
    min_salary: int | None = 80000
    salary_currency: str = "RUB"
    min_score: int = 60
    max_ai_per_run: int = 36
    enabled_sources: dict[str, bool] = field(
        default_factory=lambda: {
            "hh": True,
            "hh_kz": False,
            "zarplata": True,
            "habr": True,
            "geekjob": True,
            "getmatch": True,
            "rabota": True,
            "superjob": True,
            "telegram": True,
            "remotive": False,
            "remoteok": False,
        }
    )
    telegram_channels: list[str] = field(default_factory=lambda: list(DEFAULT_TG_CHANNELS))


def _csv_to_list(raw: str) -> list[str]:
    return [x.strip() for x in raw.replace("\n", ",").split(",") if x.strip()]


def _list_to_csv(items: list[str]) -> str:
    return ", ".join(items)


def _guess_provider_label(provider: str, base_url: str) -> str:
    if provider == "gemini":
        return "Google Gemini (бесплатно)"
    low = (base_url or "").lower()
    for lbl, (prov, url, _) in PROVIDER_PRESETS.items():
        if prov == "openai_compatible" and url and url.lower().rstrip("/") in low:
            return lbl
    return "Свой OpenAI-compatible"


def load_gui_state(base_dir: Path) -> GuiFormState:
    """Загружает текущие .env и config.yaml/профиль в структуру GuiFormState (для редактирования)."""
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
        state.api_key = env_vals.get("LLM_API_KEY") or env_vals.get("OPENAI_API_KEY", "")
        state.model = env_vals.get("LLM_MODEL", "")

    state.telegram_bot_token = env_vals.get("TELEGRAM_BOT_TOKEN", "")
    state.telegram_chat_id = env_vals.get("TELEGRAM_CHAT_ID", "")
    if env_vals.get("TZ_OFFSET_HOURS", "").lstrip("-").isdigit():
        state.tz_offset_hours = int(env_vals["TZ_OFFSET_HOURS"])

    cfg_path = base_dir / "config.yaml"
    if cfg_path.exists():
        try:
            settings = load_runtime_settings(config_path=cfg_path, base_dir=base_dir, env_file=env_path)
            if settings.config.profiles:
                p = settings.config.profiles[0]
                state.profile_id = p.id
                state.profile_name = p.name
                state.language = p.language
                state.bio = p.bio
                state.must_have = list(p.must_have)
                state.nice_to_have = list(p.nice_to_have)
                state.deal_breakers = list(p.deal_breakers)
                state.queries = list(p.search.queries)
                state.fulltext_queries = list(p.search.fulltext_queries)
                state.tg_keywords = list(p.search.tg_keywords)
                state.stop_words_title = list(p.search.stop_words_title)
                state.remote_only = p.search.remote_only
                state.allowed_office_cities = list(p.search.allowed_office_cities)
                state.min_salary = p.search.min_salary
                state.salary_currency = p.search.salary_currency
                state.min_score = p.scoring.min_score
                state.max_ai_per_run = p.scoring.max_ai_per_run
                state.enabled_sources = {k: bool(p.sources.enabled.get(k, False)) for k, _ in ALL_SOURCES}
                if p.sources.telegram_channels:
                    state.telegram_channels = list(p.sources.telegram_channels)
        except Exception:
            pass

    return state


def save_gui_state(base_dir: Path, state: GuiFormState) -> tuple[Path, Path, Path]:
    """Сохраняет .env, profiles/<id>.local.yaml и config.yaml, обновляет os.environ и валидирует через Pydantic."""
    prov_type, _, default_model = PROVIDER_PRESETS.get(
        state.provider_label, ("openai_compatible", "", "")
    )
    model = state.model.strip() or default_model or DEFAULT_GEMINI_MODEL

    env_map: dict[str, str] = {}
    env_path = base_dir / ".env"
    if env_path.exists():
        for k, v in dotenv_values(env_path).items():
            if v is not None:
                env_map[k] = str(v)

    env_map["LLM_PROVIDER"] = prov_type
    if prov_type == "gemini":
        env_map["GEMINI_API_KEY"] = state.api_key.strip()
        env_map["GEMINI_MODEL"] = model
        env_map["LLM_MODEL"] = model
        env_map["LLM_BASE_URL"] = ""
    else:
        env_map["LLM_API_KEY"] = state.api_key.strip()
        env_map["LLM_MODEL"] = model
        env_map["LLM_BASE_URL"] = state.base_url.strip()

    env_map["TELEGRAM_BOT_TOKEN"] = state.telegram_bot_token.strip()
    env_map["TELEGRAM_CHAT_ID"] = state.telegram_chat_id.strip()
    env_map["TZ_OFFSET_HOURS"] = str(int(state.tz_offset_hours))

    env_lines = [f"{k}={v}" for k, v in env_map.items()]
    env_path.write_text("\n".join(env_lines) + "\n", encoding="utf-8")

    # Обновляем текущее окружение процесса, чтобы запуски из GUI сразу видели новые ключи
    for k, v in env_map.items():
        os.environ[k] = v

    tg_kw = state.tg_keywords or [q.lower() for q in (state.queries + state.fulltext_queries)]
    profile = ProfileConfig(
        id=state.profile_id or "my_track",
        name=state.profile_name.strip() or "My Profile",
        enabled=True,
        language="en" if state.language == "en" else "ru",
        bio=state.bio.strip(),
        must_have=state.must_have,
        nice_to_have=state.nice_to_have,
        deal_breakers=state.deal_breakers,
        search=FilterConfig(
            queries=state.queries or ["Python разработчик"],
            fulltext_queries=state.fulltext_queries,
            tg_keywords=tg_kw,
            stop_words_title=state.stop_words_title,
            remote_only=state.remote_only,
            allowed_office_cities=state.allowed_office_cities,
            min_salary=state.min_salary,
            salary_currency=(state.salary_currency or "RUB").upper(),
        ),
        scoring=ScoringConfig(
            min_score=max(0, min(100, int(state.min_score))),
            max_ai_per_run=max(1, int(state.max_ai_per_run)),
        ),
        sources=SourcesConfig(
            enabled=dict(state.enabled_sources),
            telegram_channels=state.telegram_channels or list(DEFAULT_TG_CHANNELS),
        ),
    )

    profiles_dir = base_dir / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    prof_path = profiles_dir / f"{profile.id}.local.yaml"
    prof_yaml = yaml.safe_dump(
        profile.model_dump(mode="json"),
        allow_unicode=True,
        sort_keys=False,
        width=110,
    )
    prof_path.write_text(prof_yaml, encoding="utf-8")

    cfg_example = base_dir / "config.example.yaml"
    cfg_raw = yaml.safe_load(cfg_example.read_text(encoding="utf-8")) if cfg_example.exists() else {"version": 2}
    cfg_raw["tz_offset_hours"] = int(state.tz_offset_hours)
    cfg_raw.setdefault("llm", {}).setdefault("primary", {})
    cfg_raw["llm"]["primary"]["provider"] = prov_type
    cfg_raw["llm"]["primary"]["model"] = model
    cfg_raw["llm"]["primary"]["api_key_env"] = "GEMINI_API_KEY" if prov_type == "gemini" else "LLM_API_KEY"
    cfg_raw["llm"]["primary"]["base_url"] = "" if prov_type == "gemini" else state.base_url.strip()
    cfg_raw["profile_files"] = [f"profiles/{prof_path.name}"]
    cfg_raw["profiles"] = []

    cfg_path = base_dir / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg_raw, allow_unicode=True, sort_keys=False, width=110), encoding="utf-8")

    # Проверяем валидность сохранённой связки
    load_runtime_settings(config_path=cfg_path, base_dir=base_dir, env_file=env_path)
    return env_path, cfg_path, prof_path


class _QueueLogHandler(logging.Handler):
    def __init__(self, log_queue: queue.Queue[str]) -> None:
        super().__init__()
        self._q = log_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._q.put_nowait(self.format(record))
        except Exception:
            pass


def run_gui_app(base_dir: Path) -> int:
    """Запускает нативное десктопное окно настройки и запуска Job Radar."""
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext, ttk

    state = load_gui_state(base_dir)
    log_q: queue.Queue[str] = queue.Queue()
    busy_flag = {"busy": False}

    root = tk.Tk()
    root.title("Universal AI Job Radar v2.2 — Настройка и запуск")
    root.geometry("920x780")
    root.minsize(780, 640)

    style = ttk.Style(root)
    for theme in ("vista", "clam", "default"):
        if theme in style.theme_names():
            style.theme_use(theme)
            break

    # Главный прокручиваемый контейнер + фиксированная нижняя панель кнопок/логов
    outer = ttk.Frame(root, padding=10)
    outer.pack(fill=tk.BOTH, expand=True)

    notebook = ttk.Notebook(outer)
    notebook.pack(fill=tk.BOTH, expand=True)

    tab_conn = ttk.Frame(notebook, padding=12)
    tab_prof = ttk.Frame(notebook, padding=12)
    tab_src = ttk.Frame(notebook, padding=12)
    notebook.add(tab_conn, text=" 1. Ключи (LLM и Telegram) ")
    notebook.add(tab_prof, text=" 2. Профиль и фильтры ")
    notebook.add(tab_src, text=" 3. Источники и каналы ")

    # --- Переменные формы ---
    var_provider = tk.StringVar(value=state.provider_label)
    var_api_key = tk.StringVar(value=state.api_key)
    var_show_key = tk.BooleanVar(value=False)
    var_model = tk.StringVar(value=state.model)
    var_base_url = tk.StringVar(value=state.base_url)
    var_tg_token = tk.StringVar(value=state.telegram_bot_token)
    var_tg_chat = tk.StringVar(value=state.telegram_chat_id)
    var_tz = tk.StringVar(value=str(state.tz_offset_hours))

    var_prof_id = tk.StringVar(value=state.profile_id)
    var_prof_name = tk.StringVar(value=state.profile_name)
    var_lang = tk.StringVar(value=state.language)
    var_queries = tk.StringVar(value=_list_to_csv(state.queries))
    var_fulltext = tk.StringVar(value=_list_to_csv(state.fulltext_queries))
    var_stop_words = tk.StringVar(value=_list_to_csv(state.stop_words_title))
    var_remote_only = tk.BooleanVar(value=state.remote_only)
    var_cities = tk.StringVar(value=_list_to_csv(state.allowed_office_cities))
    var_min_sal = tk.StringVar(value="" if state.min_salary is None else str(state.min_salary))
    var_sal_curr = tk.StringVar(value=state.salary_currency)
    var_min_score = tk.StringVar(value=str(state.min_score))
    var_max_ai = tk.StringVar(value=str(state.max_ai_per_run))
    extra_profile_lists: dict[str, list[str]] = {
        "must_have": list(state.must_have),
        "nice_to_have": list(state.nice_to_have),
        "deal_breakers": list(state.deal_breakers),
        "tg_keywords": list(state.tg_keywords),
    }

    # --- Вкладка 1: LLM и Telegram ---
    llm_box = ttk.LabelFrame(tab_conn, text="Нейросеть (LLM)", padding=10)
    llm_box.pack(fill=tk.X, pady=(0, 10))
    llm_box.columnconfigure(1, weight=1)

    ttk.Label(llm_box, text="Провайдер:").grid(row=0, column=0, sticky=tk.W, pady=4, padx=(0, 8))
    cmb_provider = ttk.Combobox(
        llm_box, textvariable=var_provider, values=list(PROVIDER_PRESETS.keys()), state="readonly"
    )
    cmb_provider.grid(row=0, column=1, sticky=tk.EW, pady=4)
    ttk.Button(
        llm_box,
        text="Где взять ключ Gemini?",
        command=lambda: webbrowser.open("https://aistudio.google.com/apikey"),
    ).grid(row=0, column=2, padx=(8, 0), pady=4)

    ttk.Label(llm_box, text="API-ключ:").grid(row=1, column=0, sticky=tk.W, pady=4, padx=(0, 8))
    ent_key = ttk.Entry(llm_box, textvariable=var_api_key, show="*")
    ent_key.grid(row=1, column=1, sticky=tk.EW, pady=4)
    ttk.Checkbutton(
        llm_box,
        text="Показать",
        variable=var_show_key,
        command=lambda: ent_key.configure(show="" if var_show_key.get() else "*"),
    ).grid(row=1, column=2, sticky=tk.W, padx=(8, 0))

    ttk.Label(llm_box, text="Модель:").grid(row=2, column=0, sticky=tk.W, pady=4, padx=(0, 8))
    ttk.Entry(llm_box, textvariable=var_model).grid(row=2, column=1, sticky=tk.EW, pady=4)
    ttk.Label(llm_box, text="(для Gemini стоит авто-fallback)").grid(row=2, column=2, sticky=tk.W, padx=(8, 0))

    lbl_url = ttk.Label(llm_box, text="Base URL:")
    ent_url = ttk.Entry(llm_box, textvariable=var_base_url)

    def _on_provider_change(_event: Any = None) -> None:
        lbl = var_provider.get()
        prov_type, preset_url, preset_model = PROVIDER_PRESETS.get(lbl, ("openai_compatible", "", ""))
        if preset_model:
            var_model.set(preset_model)
        var_base_url.set(preset_url)
        if prov_type == "gemini":
            lbl_url.grid_remove()
            ent_url.grid_remove()
        else:
            lbl_url.grid(row=3, column=0, sticky=tk.W, pady=4, padx=(0, 8))
            ent_url.grid(row=3, column=1, columnspan=2, sticky=tk.EW, pady=4)

    cmb_provider.bind("<<ComboboxSelected>>", _on_provider_change)
    if PROVIDER_PRESETS.get(var_provider.get(), ("gemini", "", ""))[0] != "gemini":
        lbl_url.grid(row=3, column=0, sticky=tk.W, pady=4, padx=(0, 8))
        ent_url.grid(row=3, column=1, columnspan=2, sticky=tk.EW, pady=4)

    tg_box = ttk.LabelFrame(tab_conn, text="Telegram-доставка (можно оставить пустым для работы только в Excel)", padding=10)
    tg_box.pack(fill=tk.X, pady=(0, 10))
    tg_box.columnconfigure(1, weight=1)

    ttk.Label(tg_box, text="Bot Token:").grid(row=0, column=0, sticky=tk.W, pady=4, padx=(0, 8))
    ttk.Entry(tg_box, textvariable=var_tg_token).grid(row=0, column=1, sticky=tk.EW, pady=4)
    ttk.Label(tg_box, text="от @BotFather (/newbot)").grid(row=0, column=2, sticky=tk.W, padx=(8, 0))

    ttk.Label(tg_box, text="Chat ID:").grid(row=1, column=0, sticky=tk.W, pady=4, padx=(0, 8))
    ttk.Entry(tg_box, textvariable=var_tg_chat).grid(row=1, column=1, sticky=tk.EW, pady=4)

    def _detect_chat_id_click() -> None:
        token = var_tg_token.get().strip()
        if not token:
            messagebox.showwarning("Нет токена", "Сначала вставь TELEGRAM_BOT_TOKEN от @BotFather.")
            return
        log_q.put("[TG] Проверяю бота и ищу Chat ID...")

        def _worker() -> None:
            me = _tg_get(token, "getMe")
            bot_user = str((me or {}).get("result", {}).get("username") or "").strip() if me else ""
            if bot_user:
                log_q.put(f"[TG] Бот найден: @{bot_user} (https://t.me/{bot_user})")
            cid, uname = _extract_chat_from_updates(_tg_get(token, "getUpdates?limit=20"))
            if cid:
                root.after(0, lambda: var_tg_chat.set(cid))
                log_q.put(f"[TG] Chat ID определён автоматически: {cid}" + (f" (@{uname})" if uname else ""))
                try:
                    requests.post(
                        f"https://api.telegram.org/bot{token}/sendMessage",
                        json={"chat_id": cid, "text": "✅ Universal AI Job Radar подключён к этому чату!"},
                        timeout=10,
                    )
                except Exception:
                    pass
                root.after(0, lambda: messagebox.showinfo("Готово", f"Chat ID найден: {cid}\nОтправлено проверочное сообщение в Telegram!"))
            else:
                hint = (
                    f"Открой своего бота https://t.me/{bot_user} в Telegram, нажми Start (/start) и снова нажми эту кнопку."
                    if bot_user
                    else "Проверь корректность токена или узнай Chat ID у @userinfobot."
                )
                log_q.put(f"[TG] Chat ID пока не найден. {hint}")
                root.after(0, lambda: messagebox.showinfo("Нужен /start", hint))
                if bot_user:
                    webbrowser.open(f"https://t.me/{bot_user}")

        threading.Thread(target=_worker, daemon=True).start()

    ttk.Button(tg_box, text="Определить Chat ID сам", command=_detect_chat_id_click).grid(
        row=1, column=2, padx=(8, 0), pady=4
    )

    ttk.Label(tg_box, text="Часовой пояс (UTC):").grid(row=2, column=0, sticky=tk.W, pady=4, padx=(0, 8))
    ttk.Entry(tg_box, textvariable=var_tz, width=8).grid(row=2, column=1, sticky=tk.W, pady=4)
    ttk.Label(tg_box, text="определён автоматически по ПК").grid(row=2, column=2, sticky=tk.W, padx=(8, 0))

    # --- Вкладка 2: Профиль и фильтры ---
    top_prof = ttk.Frame(tab_prof)
    top_prof.pack(fill=tk.X, pady=(0, 8))

    def _collect_state_from_widgets() -> GuiFormState:
        min_sal_txt = var_min_sal.get().strip()
        min_sal_val = int(min_sal_txt) if min_sal_txt.isdigit() else None
        tz_txt = var_tz.get().strip()
        tz_val = int(tz_txt) if tz_txt.lstrip("-").isdigit() else detect_local_tz_offset()
        min_sc = int(var_min_score.get()) if var_min_score.get().strip().isdigit() else 60
        max_ai = int(var_max_ai.get()) if var_max_ai.get().strip().isdigit() else 36
        channels = _csv_to_list(txt_channels.get("1.0", tk.END))
        return GuiFormState(
            provider_label=var_provider.get(),
            api_key=var_api_key.get().strip(),
            model=var_model.get().strip(),
            base_url=var_base_url.get().strip(),
            telegram_bot_token=var_tg_token.get().strip(),
            telegram_chat_id=var_tg_chat.get().strip(),
            tz_offset_hours=tz_val,
            profile_id=var_prof_id.get().strip() or "my_track",
            profile_name=var_prof_name.get().strip() or "My Profile",
            language=var_lang.get(),
            bio=txt_bio.get("1.0", tk.END).strip(),
            must_have=extra_profile_lists["must_have"],
            nice_to_have=extra_profile_lists["nice_to_have"],
            deal_breakers=extra_profile_lists["deal_breakers"],
            queries=_csv_to_list(var_queries.get()),
            fulltext_queries=_csv_to_csv_list(var_fulltext.get()),
            tg_keywords=extra_profile_lists["tg_keywords"],
            stop_words_title=_csv_to_list(var_stop_words.get()),
            remote_only=var_remote_only.get(),
            allowed_office_cities=_csv_to_list(var_cities.get()),
            min_salary=min_sal_val,
            salary_currency=var_sal_curr.get().strip() or "RUB",
            min_score=min_sc,
            max_ai_per_run=max_ai,
            enabled_sources={k: bool(v.get()) for k, v in source_vars.items()},
            telegram_channels=channels,
        )

    def _csv_to_csv_list(raw: str) -> list[str]:
        return _csv_to_list(raw)

    def _import_resume_click() -> None:
        if busy_flag["busy"]:
            return
        file_path = filedialog.askopenfilename(
            title="Выбери резюме (.pdf, .md, .txt)",
            filetypes=[
                ("Резюме (*.pdf;*.md;*.txt)", "*.pdf *.md *.txt"),
                ("PDF (*.pdf)", "*.pdf"),
                ("Все файлы (*.*)", "*.*"),
            ],
        )
        if not file_path:
            return

        # Сначала сохраняем ключи, чтобы LLMRouter увидел актуальный API-ключ и модель
        try:
            st_now = _collect_state_from_widgets()
            save_gui_state(base_dir, st_now)
        except Exception as exc:
            messagebox.showerror("Ошибка сохранения ключей", str(exc))
            return

        busy_flag["busy"] = True
        log_q.put(f"[AI] Читаю резюме {Path(file_path).name} и заполняю профиль...")

        def _worker() -> None:
            try:
                settings = load_runtime_settings(config_path=base_dir / "config.yaml", base_dir=base_dir)
                router = LLMRouter.from_config(settings.config.llm)
                if not router.is_available:
                    raise RuntimeError("Сначала введи API-ключ нейросети на вкладке 1.")
                text = extract_resume_file(Path(file_path))
                prof, _ = generate_profile_from_resume(router, text, language=var_lang.get())

                def _apply_to_form() -> None:
                    var_prof_id.set(prof.id)
                    var_prof_name.set(prof.name)
                    var_lang.set(prof.language)
                    txt_bio.delete("1.0", tk.END)
                    txt_bio.insert("1.0", prof.bio)
                    var_queries.set(_list_to_csv(prof.search.queries))
                    var_stop_words.set(_list_to_csv(prof.search.stop_words_title))
                    var_remote_only.set(prof.search.remote_only)
                    var_min_sal.set("" if prof.search.min_salary is None else str(prof.search.min_salary))
                    var_sal_curr.set(prof.search.salary_currency)
                    extra_profile_lists["must_have"] = list(prof.must_have)
                    extra_profile_lists["nice_to_have"] = list(prof.nice_to_have)
                    extra_profile_lists["deal_breakers"] = list(prof.deal_breakers)
                    extra_profile_lists["tg_keywords"] = list(prof.search.tg_keywords)
                    log_q.put(f"[AI] Готово! Поля профиля «{prof.name}» заполнены — проверь и нажми «Сохранить».")
                    messagebox.showinfo(
                        "Резюме разобрано",
                        f"Профиль «{prof.name}» заполнен в форме!\nМожешь подправить любые поля и нажать «Сохранить настройки».",
                    )

                root.after(0, _apply_to_form)
            except Exception as exc:
                log_q.put(f"[ERR] Ошибка разбора резюме: {exc}")
                root.after(0, lambda err=str(exc): messagebox.showerror("Ошибка импорта резюме", err))
            finally:
                busy_flag["busy"] = False

        threading.Thread(target=_worker, daemon=True).start()

    ttk.Button(top_prof, text="Загрузить резюме (.pdf / .md / .txt) и заполнить через AI", command=_import_resume_click).pack(
        side=tk.LEFT
    )

    pgrid = ttk.Frame(tab_prof)
    pgrid.pack(fill=tk.BOTH, expand=True)
    pgrid.columnconfigure(1, weight=1)
    pgrid.columnconfigure(3, weight=1)

    ttk.Label(pgrid, text="Название трека:").grid(row=0, column=0, sticky=tk.W, pady=3, padx=(0, 6))
    ttk.Entry(pgrid, textvariable=var_prof_name).grid(row=0, column=1, sticky=tk.EW, pady=3, padx=(0, 10))
    ttk.Label(pgrid, text="ID / Язык:").grid(row=0, column=2, sticky=tk.W, pady=3, padx=(0, 6))
    sub_id = ttk.Frame(pgrid)
    sub_id.grid(row=0, column=3, sticky=tk.EW, pady=3)
    ttk.Entry(sub_id, textvariable=var_prof_id, width=16).pack(side=tk.LEFT, fill=tk.X, expand=True)
    ttk.Combobox(sub_id, textvariable=var_lang, values=["ru", "en"], state="readonly", width=5).pack(
        side=tk.LEFT, padx=(6, 0)
    )

    ttk.Label(pgrid, text="О себе (опыт и стек):").grid(row=1, column=0, sticky=tk.NW, pady=3, padx=(0, 6))
    txt_bio = scrolledtext.ScrolledText(pgrid, height=5, wrap=tk.WORD, font=("Segoe UI", 9))
    txt_bio.grid(row=1, column=1, columnspan=3, sticky=tk.EW, pady=3)
    txt_bio.insert("1.0", state.bio)

    ttk.Label(pgrid, text="Запросы (заголовки):").grid(row=2, column=0, sticky=tk.W, pady=3, padx=(0, 6))
    ttk.Entry(pgrid, textvariable=var_queries).grid(row=2, column=1, columnspan=3, sticky=tk.EW, pady=3)

    ttk.Label(pgrid, text="Маркеры HH (весь текст):").grid(row=3, column=0, sticky=tk.W, pady=3, padx=(0, 6))
    ttk.Entry(pgrid, textvariable=var_fulltext).grid(row=3, column=1, columnspan=3, sticky=tk.EW, pady=3)

    ttk.Label(pgrid, text="Стоп-слова (заголовок):").grid(row=4, column=0, sticky=tk.W, pady=3, padx=(0, 6))
    ttk.Entry(pgrid, textvariable=var_stop_words).grid(row=4, column=1, columnspan=3, sticky=tk.EW, pady=3)

    ttk.Checkbutton(pgrid, text="Только удалённая работа", variable=var_remote_only).grid(
        row=5, column=0, columnspan=2, sticky=tk.W, pady=4
    )
    ttk.Label(pgrid, text="Свои города офиса:").grid(row=5, column=2, sticky=tk.W, pady=4, padx=(0, 6))
    ttk.Entry(pgrid, textvariable=var_cities).grid(row=5, column=3, sticky=tk.EW, pady=4)

    ttk.Label(pgrid, text="Мин. зарплата:").grid(row=6, column=0, sticky=tk.W, pady=3, padx=(0, 6))
    sub_sal = ttk.Frame(pgrid)
    sub_sal.grid(row=6, column=1, sticky=tk.W, pady=3)
    ttk.Entry(sub_sal, textvariable=var_min_sal, width=12).pack(side=tk.LEFT)
    ttk.Combobox(sub_sal, textvariable=var_sal_curr, values=["RUB", "KZT", "USD", "EUR"], state="readonly", width=6).pack(
        side=tk.LEFT, padx=(6, 0)
    )

    ttk.Label(pgrid, text="Мин. балл AI / Лимит:").grid(row=6, column=2, sticky=tk.W, pady=3, padx=(0, 6))
    sub_sc = ttk.Frame(pgrid)
    sub_sc.grid(row=6, column=3, sticky=tk.W, pady=3)
    ttk.Entry(sub_sc, textvariable=var_min_score, width=6).pack(side=tk.LEFT)
    ttk.Label(sub_sc, text=" / ").pack(side=tk.LEFT)
    ttk.Entry(sub_sc, textvariable=var_max_ai, width=6).pack(side=tk.LEFT)

    # --- Вкладка 3: Источники и Telegram-каналы ---
    src_box = ttk.LabelFrame(tab_src, text="Включённые площадки", padding=10)
    src_box.pack(fill=tk.X, pady=(0, 10))
    source_vars: dict[str, tk.BooleanVar] = {}
    for idx, (src_key, src_title) in enumerate(ALL_SOURCES):
        bv = tk.BooleanVar(value=bool(state.enabled_sources.get(src_key, False)))
        source_vars[src_key] = bv
        ttk.Checkbutton(src_box, text=src_title, variable=bv).grid(
            row=idx // 4, column=idx % 4, sticky=tk.W, padx=10, pady=4
        )

    ch_box = ttk.LabelFrame(tab_src, text="Открытые Telegram-каналы (через запятую, без @)", padding=10)
    ch_box.pack(fill=tk.BOTH, expand=True)
    txt_channels = scrolledtext.ScrolledText(ch_box, height=5, wrap=tk.WORD, font=("Segoe UI", 9))
    txt_channels.pack(fill=tk.BOTH, expand=True)
    txt_channels.insert("1.0", _list_to_csv(state.telegram_channels))

    # --- Нижняя панель кнопок и живой лог ---
    btn_bar = ttk.Frame(outer, padding=(0, 8, 0, 6))
    btn_bar.pack(fill=tk.X)

    def _save_click(show_popup: bool = True) -> bool:
        try:
            st = _collect_state_from_widgets()
            env_p, cfg_p, prof_p = save_gui_state(base_dir, st)
            log_q.put(f"[OK] Сохранено: {env_p.name}, {cfg_p.name}, {prof_p.name}")
            if show_popup:
                messagebox.showinfo("Сохранено", f"Настройки сохранены!\n\n- {env_p}\n- {cfg_p}\n- {prof_p}")
            return True
        except Exception as exc:
            log_q.put(f"[ERR] Ошибка сохранения: {exc}")
            messagebox.showerror("Ошибка валидации", str(exc))
            return False

    def _run_radar_click(dry_run: bool, limit: int | None) -> None:
        if busy_flag["busy"]:
            messagebox.showinfo("Занято", "Дождись завершения текущей задачи.")
            return
        if not _save_click(show_popup=False):
            return
        busy_flag["busy"] = True
        mode_lbl = f"Тестовый прогон (limit={limit})" if dry_run else "Боевой запуск"
        log_q.put(f"=== {mode_lbl} запущен... ===")

        def _worker() -> None:
            handler = _QueueLogHandler(log_q)
            handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))
            root_logger = logging.getLogger()
            root_logger.setLevel(logging.INFO)
            root_logger.addHandler(handler)
            try:
                settings = load_runtime_settings(config_path=base_dir / "config.yaml", base_dir=base_dir)
                run_pipeline(settings, dry_run=dry_run, limit=limit)
                log_q.put(f"=== {mode_lbl} завершён! Отчёты в папке output/ ===")
            except Exception as exc:
                log_q.put(f"[ERR] Ошибка выполнения: {exc}")
            finally:
                root_logger.removeHandler(handler)
                busy_flag["busy"] = False

        threading.Thread(target=_worker, daemon=True).start()

    ttk.Button(btn_bar, text="Сохранить настройки", command=lambda: _save_click(True)).pack(side=tk.LEFT, padx=(0, 8))
    ttk.Button(btn_bar, text="Тест (5 вакансий, dry-run)", command=lambda: _run_radar_click(True, 5)).pack(
        side=tk.LEFT, padx=(0, 8)
    )
    ttk.Button(btn_bar, text="Запустить радар сейчас", command=lambda: _run_radar_click(False, None)).pack(
        side=tk.LEFT, padx=(0, 8)
    )

    log_box = scrolledtext.ScrolledText(outer, height=9, state=tk.DISABLED, font=("Consolas", 9))
    log_box.pack(fill=tk.BOTH, expand=False)

    def _poll_logs() -> None:
        while not log_q.empty():
            line = log_q.get_nowait()
            log_box.configure(state=tk.NORMAL)
            log_box.insert(tk.END, line + "\n")
            log_box.see(tk.END)
            log_box.configure(state=tk.DISABLED)
        root.after(150, _poll_logs)

    log_q.put("Готово к работе. Заполни вкладки 1-3 (или загрузи PDF-резюме) и нажми «Сохранить настройки».")
    _poll_logs()
    root.mainloop()
    return 0
