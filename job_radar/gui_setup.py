"""Локальный GUI-мастер настройки и запуска на встроенном http.server (0 доп. зависимостей).

Открывает лёгкую плавную страницу в браузере на http://127.0.0.1:<свободный_порт>:
- автозагрузка и редактирование текущих .env, config.yaml и профиля;
- автоподстановка gemini-3.5-flash-lite, часового пояса и кнопка «Определить Chat ID сам»;
- загрузка резюме (.pdf/.md/.txt) с автозаполнением формы через AI;
- сохранение, тестовый прогон (dry-run) и боевой запуск с живым логом.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import threading
import webbrowser
from dataclasses import asdict, dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
from job_radar.llm.copilot import extract_resume_bytes, generate_profile_from_resume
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
    stop_words_title: list[str] = field(
        default_factory=lambda: ["senior", "head of", "1с", "java ", "c++", "ios", "android"]
    )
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


def _to_str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if isinstance(val, str):
        return [x.strip() for x in val.replace("\n", ",").split(",") if x.strip()]
    return []


def _guess_provider_label(provider: str, base_url: str) -> str:
    if provider == "gemini":
        return "Google Gemini (бесплатно)"
    low = (base_url or "").lower()
    for lbl, (prov, url, _) in PROVIDER_PRESETS.items():
        if prov == "openai_compatible" and url and url.lower().rstrip("/") in low:
            return lbl
    return "Свой OpenAI-compatible"


def load_gui_state(base_dir: Path) -> GuiFormState:
    """Загружает текущие .env и config.yaml/профиль в GuiFormState."""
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


def state_from_dict(data: dict[str, Any]) -> GuiFormState:
    min_sal_raw = data.get("min_salary")
    min_sal: int | None = None
    if min_sal_raw is not None and str(min_sal_raw).strip().isdigit():
        min_sal = int(str(min_sal_raw).strip())

    tz_raw = str(data.get("tz_offset_hours", detect_local_tz_offset())).strip()
    tz_val = int(tz_raw) if tz_raw.lstrip("-").isdigit() else detect_local_tz_offset()

    min_sc_raw = str(data.get("min_score", 60)).strip()
    max_ai_raw = str(data.get("max_ai_per_run", 36)).strip()

    enabled_in = data.get("enabled_sources") or {}
    enabled_clean = {k: bool(enabled_in.get(k, False)) for k, _ in ALL_SOURCES}

    return GuiFormState(
        provider_label=str(data.get("provider_label") or "Google Gemini (бесплатно)"),
        api_key=str(data.get("api_key") or "").strip(),
        model=str(data.get("model") or DEFAULT_GEMINI_MODEL).strip(),
        base_url=str(data.get("base_url") or "").strip(),
        telegram_bot_token=str(data.get("telegram_bot_token") or "").strip(),
        telegram_chat_id=str(data.get("telegram_chat_id") or "").strip(),
        tz_offset_hours=tz_val,
        profile_id=str(data.get("profile_id") or "my_track").strip(),
        profile_name=str(data.get("profile_name") or "My Profile").strip(),
        language="en" if str(data.get("language") or "ru") == "en" else "ru",
        bio=str(data.get("bio") or "").strip(),
        must_have=_to_str_list(data.get("must_have")),
        nice_to_have=_to_str_list(data.get("nice_to_have")),
        deal_breakers=_to_str_list(data.get("deal_breakers")),
        queries=_to_str_list(data.get("queries")),
        fulltext_queries=_to_str_list(data.get("fulltext_queries")),
        tg_keywords=_to_str_list(data.get("tg_keywords")),
        stop_words_title=_to_str_list(data.get("stop_words_title")),
        remote_only=bool(data.get("remote_only", True)),
        allowed_office_cities=_to_str_list(data.get("allowed_office_cities")),
        min_salary=min_sal,
        salary_currency=str(data.get("salary_currency") or "RUB").strip().upper(),
        min_score=int(min_sc_raw) if min_sc_raw.isdigit() else 60,
        max_ai_per_run=int(max_ai_raw) if max_ai_raw.isdigit() else 36,
        enabled_sources=enabled_clean,
        telegram_channels=_to_str_list(data.get("telegram_channels")) or list(DEFAULT_TG_CHANNELS),
    )


def save_gui_state(base_dir: Path, state: GuiFormState) -> tuple[Path, Path, Path]:
    """Сохраняет .env, profiles/<id>.local.yaml и config.yaml, обновляет os.environ и валидирует."""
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

    env_path.write_text("\n".join(f"{k}={v}" for k, v in env_map.items()) + "\n", encoding="utf-8")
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
    load_runtime_settings(config_path=cfg_path, base_dir=base_dir, env_file=env_path)
    return env_path, cfg_path, prof_path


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


_HTML_PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Universal AI Job Radar v2.2 — Настройка и запуск</title>
<style>
  :root {
    --bg: #0f131a; --card: #161c26; --card2: #1d2532; --border: #2a3446;
    --text: #e6edf3; --muted: #8b98a9; --accent: #3b82f6; --green: #22c55e; --red: #ef4444;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: "Segoe UI", system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); }
  .wrap { max-width: 960px; margin: 24px auto; padding: 0 18px 40px; }
  header { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 16px; }
  h1 { margin: 0; font-size: 20px; }
  .pill { font-size: 12px; padding: 3px 10px; border-radius: 99px; background: #1e3a5f; color: #7cc0ff; }
  .tabs { display: flex; gap: 6px; margin-bottom: 14px; border-bottom: 1px solid var(--border); padding-bottom: 8px; }
  .tab { background: transparent; border: 1px solid transparent; color: var(--muted); padding: 8px 14px; border-radius: 8px; cursor: pointer; font-weight: 600; font-size: 13.5px; }
  .tab.active { background: var(--card2); color: var(--text); border-color: var(--border); }
  .panel { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px; margin-bottom: 14px; }
  .panel h2 { margin: 0 0 12px; font-size: 14.5px; color: #b9c7da; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .full { grid-column: 1 / -1; }
  label { display: block; font-size: 12.5px; color: var(--muted); margin-bottom: 4px; }
  input[type="text"], input[type="password"], input[type="number"], select, textarea {
    width: 100%; background: #0c1016; color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 8px 10px; font-size: 13.5px; font-family: inherit;
  }
  input:focus, select:focus, textarea:focus { outline: none; border-color: var(--accent); }
  .row { display: flex; gap: 8px; align-items: center; }
  .row > *:first-child { flex: 1; }
  button {
    background: var(--card2); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 8px 14px; font-size: 13.5px; font-weight: 600; cursor: pointer;
  }
  button:hover { border-color: var(--accent); }
  button.primary { background: var(--accent); border-color: #60a5fa; color: #fff; }
  button.primary:hover { background: #2563eb; }
  button.success { background: #15803d; border-color: #22c55e; color: #fff; }
  button.danger { color: #fca5a5; border-color: #5c2828; }
  button:disabled { opacity: 0.55; cursor: wait; }
  .checks { display: grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); gap: 8px; }
  .chk { display: flex; align-items: center; gap: 8px; font-size: 13.5px; color: var(--text); cursor: pointer; margin: 0; }
  .chk input { width: auto; }
  .actions { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin: 14px 0; }
  .log {
    background: #090c10; border: 1px solid var(--border); border-radius: 10px; padding: 12px;
    height: 190px; overflow-y: auto; font-family: Consolas, ui-monospace, monospace; font-size: 12.5px;
    white-space: pre-wrap; color: #cbd5e1;
  }
  .hidden { display: none !important; }
  .hint { font-size: 12px; color: var(--muted); margin-top: 3px; }
  a { color: #60a5fa; text-decoration: none; }
  a:hover { text-decoration: underline; }
  .toast { position: fixed; right: 18px; bottom: 18px; background: #1e293b; border: 1px solid var(--accent); padding: 10px 16px; border-radius: 10px; font-size: 13.5px; z-index: 50; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div style="display:flex;align-items:center;gap:10px;">
      <h1>📡 Universal AI Job Radar</h1>
      <span class="pill">v2.2 Локальная настройка</span>
    </div>
    <button class="danger" onclick="shutdownApp()">Закрыть сервер</button>
  </header>

  <div class="tabs">
    <button class="tab active" data-t="conn">1. Ключи (LLM и Telegram)</button>
    <button class="tab" data-t="prof">2. Профиль и фильтры</button>
    <button class="tab" data-t="src">3. Источники и каналы</button>
  </div>

  <!-- Вкладка 1 -->
  <section id="t-conn">
    <div class="panel">
      <h2>Нейросеть (LLM)</h2>
      <div class="grid">
        <div>
          <label>Провайдер</label>
          <select id="provider_label"></select>
        </div>
        <div>
          <label>Модель (для Gemini стоит авто-fallback)</label>
          <input id="model" type="text" />
        </div>
        <div class="full">
          <label>API-ключ (<a href="https://aistudio.google.com/apikey" target="_blank">получить бесплатный ключ Google AI Studio ↗</a>)</label>
          <div class="row">
            <input id="api_key" type="password" placeholder="Вставь API-ключ..." />
            <button type="button" onclick="toggleKey()">Показать</button>
          </div>
        </div>
        <div class="full hidden" id="base_url_wrap">
          <label>Base URL (OpenAI-compatible)</label>
          <input id="base_url" type="text" placeholder="https://openrouter.ai/api/v1" />
        </div>
      </div>
    </div>

    <div class="panel">
      <h2>Telegram-доставка (можно оставить пустым, если нужен только Excel)</h2>
      <div class="grid">
        <div class="full">
          <label>Bot Token (создаётся у <a href="https://t.me/BotFather" target="_blank">@BotFather ↗</a> командой /newbot)</label>
          <input id="telegram_bot_token" type="text" placeholder="123456789:AAH..." />
        </div>
        <div>
          <label>Chat ID</label>
          <div class="row">
            <input id="telegram_chat_id" type="text" placeholder="Определится автоматически ->" />
            <button type="button" id="detectBtn" onclick="detectChatId()">Определить сам</button>
          </div>
          <div class="hint">Нажми /start в своём боте, затем жми «Определить сам» — придёт тестовое сообщение.</div>
        </div>
        <div>
          <label>Часовой пояс (UTC, определён по ПК)</label>
          <input id="tz_offset_hours" type="number" min="-12" max="14" />
        </div>
      </div>
    </div>
  </section>

  <!-- Вкладка 2 -->
  <section id="t-prof" class="hidden">
    <div class="panel">
      <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;margin-bottom:12px;">
        <h2 style="margin:0;">Автозаполнение из резюме</h2>
        <div class="row" style="flex:0 1 auto;">
          <input id="resumeFile" type="file" accept=".pdf,.md,.txt" style="width:auto;" />
          <button type="button" class="primary" id="importBtn" onclick="importResume()">✨ Разобрать резюме через AI</button>
        </div>
      </div>
      <div class="grid">
        <div>
          <label>Название трека</label>
          <input id="profile_name" type="text" />
        </div>
        <div class="grid" style="grid-template-columns:2fr 1fr;gap:8px;">
          <div>
            <label>ID профиля (латиница)</label>
            <input id="profile_id" type="text" />
          </div>
          <div>
            <label>Язык</label>
            <select id="language"><option value="ru">ru</option><option value="en">en</option></select>
          </div>
        </div>
        <div class="full">
          <label>О себе (опыт, стек, достижения — на это опирается AI при оценке и письмах)</label>
          <textarea id="bio" rows="4"></textarea>
        </div>
        <div class="full">
          <label>Поисковые запросы по заголовкам (через запятую)</label>
          <input id="queries" type="text" />
        </div>
        <div class="full">
          <label>Маркеры для поиска по всему описанию на HH / Zarplata (через запятую)</label>
          <input id="fulltext_queries" type="text" />
        </div>
        <div class="full">
          <label>Стоп-слова в заголовке (через запятую)</label>
          <input id="stop_words_title" type="text" />
        </div>
        <div>
          <label class="chk" style="margin-top:20px;"><input id="remote_only" type="checkbox" /> Только удалённая работа</label>
        </div>
        <div>
          <label>Свои города для офиса/гибрида (если удалёнка выкл., через запятую)</label>
          <input id="allowed_office_cities" type="text" placeholder="Например: Алматы, Астана" />
        </div>
        <div class="grid" style="grid-template-columns:2fr 1fr;gap:8px;">
          <div>
            <label>Минимальная зарплата</label>
            <input id="min_salary" type="number" min="0" placeholder="пусто = без фильтра" />
          </div>
          <div>
            <label>Валюта</label>
            <select id="salary_currency"><option value="RUB">RUB</option><option value="KZT">KZT</option><option value="USD">USD</option><option value="EUR">EUR</option></select>
          </div>
        </div>
        <div class="grid" style="grid-template-columns:1fr 1fr;gap:8px;">
          <div>
            <label>Мин. балл AI (0–100)</label>
            <input id="min_score" type="number" min="0" max="100" />
          </div>
          <div>
            <label>Лимит AI за запуск</label>
            <input id="max_ai_per_run" type="number" min="1" max="200" />
          </div>
        </div>
      </div>
    </div>
  </section>

  <!-- Вкладка 3 -->
  <section id="t-src" class="hidden">
    <div class="panel">
      <h2>Включённые площадки (11 источников)</h2>
      <div id="sourcesChecks" class="checks"></div>
    </div>
    <div class="panel">
      <h2>Открытые Telegram-каналы (через запятую, без @)</h2>
      <textarea id="telegram_channels" rows="4"></textarea>
    </div>
  </section>

  <div class="actions">
    <button class="primary" onclick="saveSettings(true)">💾 Сохранить настройки</button>
    <button id="dryBtn" onclick="runRadar(true, 5)">🧪 Тест (5 вакансий, dry-run)</button>
    <button class="success" id="runBtn" onclick="runRadar(false, null)">🚀 Запустить радар сейчас</button>
  </div>

  <div id="logBox" class="log">Готово к работе. Заполни вкладки 1–3 (или загрузи резюме на вкладке 2) и нажми «Сохранить настройки».</div>
</div>
<div id="toast" class="toast hidden"></div>

<script>
let PRESETS = {};
let SOURCES = [];
let extraLists = { must_have: [], nice_to_have: [], deal_breakers: [], tg_keywords: [] };
let lastLogCount = 0;

const $ = (id) => document.getElementById(id);
function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.classList.remove("hidden");
  clearTimeout(window._tt); window._tt = setTimeout(() => t.classList.add("hidden"), 3500);
}
async function postJson(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}

document.querySelectorAll(".tab").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach(x => x.classList.remove("active"));
  b.classList.add("active");
  ["conn", "prof", "src"].forEach(t => $(`t-${t}`).classList.toggle("hidden", t !== b.dataset.t));
}));

function toggleKey() {
  const el = $("api_key");
  el.type = el.type === "password" ? "text" : "password";
}

function syncProviderUI(applyPreset) {
  const lbl = $("provider_label").value;
  const p = PRESETS[lbl] || ["openai_compatible", "", ""];
  $("base_url_wrap").classList.toggle("hidden", p[0] === "gemini");
  if (applyPreset) {
    if (p[2]) $("model").value = p[2];
    $("base_url").value = p[1] || "";
  }
}

function fillForm(s) {
  $("provider_label").value = s.provider_label;
  $("api_key").value = s.api_key || "";
  $("model").value = s.model || "";
  $("base_url").value = s.base_url || "";
  $("telegram_bot_token").value = s.telegram_bot_token || "";
  $("telegram_chat_id").value = s.telegram_chat_id || "";
  $("tz_offset_hours").value = s.tz_offset_hours ?? 3;
  $("profile_id").value = s.profile_id || "my_track";
  $("profile_name").value = s.profile_name || "";
  $("language").value = s.language || "ru";
  $("bio").value = s.bio || "";
  $("queries").value = (s.queries || []).join(", ");
  $("fulltext_queries").value = (s.fulltext_queries || []).join(", ");
  $("stop_words_title").value = (s.stop_words_title || []).join(", ");
  $("remote_only").checked = Boolean(s.remote_only);
  $("allowed_office_cities").value = (s.allowed_office_cities || []).join(", ");
  $("min_salary").value = s.min_salary ?? "";
  $("salary_currency").value = s.salary_currency || "RUB";
  $("min_score").value = s.min_score ?? 60;
  $("max_ai_per_run").value = s.max_ai_per_run ?? 36;
  $("telegram_channels").value = (s.telegram_channels || []).join(", ");
  extraLists = {
    must_have: s.must_have || [],
    nice_to_have: s.nice_to_have || [],
    deal_breakers: s.deal_breakers || [],
    tg_keywords: s.tg_keywords || [],
  };
  for (const [key] of SOURCES) {
    const cb = $(`src_${key}`);
    if (cb) cb.checked = Boolean((s.enabled_sources || {})[key]);
  }
  syncProviderUI(false);
}

function readForm() {
  const enabled_sources = {};
  for (const [key] of SOURCES) enabled_sources[key] = Boolean($(`src_${key}`)?.checked);
  return {
    provider_label: $("provider_label").value,
    api_key: $("api_key").value,
    model: $("model").value,
    base_url: $("base_url").value,
    telegram_bot_token: $("telegram_bot_token").value,
    telegram_chat_id: $("telegram_chat_id").value,
    tz_offset_hours: $("tz_offset_hours").value,
    profile_id: $("profile_id").value,
    profile_name: $("profile_name").value,
    language: $("language").value,
    bio: $("bio").value,
    queries: $("queries").value,
    fulltext_queries: $("fulltext_queries").value,
    stop_words_title: $("stop_words_title").value,
    remote_only: $("remote_only").checked,
    allowed_office_cities: $("allowed_office_cities").value,
    min_salary: $("min_salary").value,
    salary_currency: $("salary_currency").value,
    min_score: $("min_score").value,
    max_ai_per_run: $("max_ai_per_run").value,
    telegram_channels: $("telegram_channels").value,
    enabled_sources,
    ...extraLists,
  };
}

async function saveSettings(notify = true) {
  try {
    const res = await postJson("/api/save", readForm());
    if (notify) toast("Настройки сохранены (.env + config.yaml + профиль)!");
    return res;
  } catch (e) { toast("Ошибка: " + e.message); return null; }
}

async function detectChatId() {
  const token = $("telegram_bot_token").value.trim();
  if (!token) { toast("Сначала вставь Bot Token от @BotFather"); return; }
  $("detectBtn").disabled = true;
  try {
    const res = await postJson("/api/detect-chat", { token });
    if (res.chat_id) {
      $("telegram_chat_id").value = res.chat_id;
      toast(`Chat ID найден: ${res.chat_id}! Отправлено тестовое сообщение.`);
    } else {
      toast(res.message || "Нажми /start в своём боте и повтори.");
      if (res.bot_url) window.open(res.bot_url, "_blank");
    }
  } catch (e) { toast("Ошибка: " + e.message); }
  finally { $("detectBtn").disabled = false; }
}

async function importResume() {
  const f = $("resumeFile").files[0];
  if (!f) { toast("Сначала выбери файл резюме (.pdf/.md/.txt)"); return; }
  const saved = await saveSettings(false);
  if (!saved) return;
  $("importBtn").disabled = true;
  toast("Анализирую резюме через AI (3–5 сек)...");
  try {
    const buf = await f.arrayBuffer();
    let bin = "";
    const bytes = new Uint8Array(buf);
    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    const res = await postJson("/api/import-resume", {
      filename: f.name,
      content_b64: btoa(bin),
      language: $("language").value,
    });
    const p = res.profile;
    $("profile_id").value = p.id;
    $("profile_name").value = p.name;
    $("language").value = p.language;
    $("bio").value = p.bio;
    $("queries").value = (p.search.queries || []).join(", ");
    $("stop_words_title").value = (p.search.stop_words_title || []).join(", ");
    $("remote_only").checked = Boolean(p.search.remote_only);
    $("min_salary").value = p.search.min_salary ?? "";
    $("salary_currency").value = p.search.salary_currency || "RUB";
    extraLists = {
      must_have: p.must_have || [],
      nice_to_have: p.nice_to_have || [],
      deal_breakers: p.deal_breakers || [],
      tg_keywords: p.search.tg_keywords || [],
    };
    toast(`Профиль «${p.name}» заполнен! Проверь поля и нажми «Сохранить».`);
  } catch (e) { toast("Ошибка: " + e.message); }
  finally { $("importBtn").disabled = false; }
}

async function runRadar(dryRun, limit) {
  const saved = await saveSettings(false);
  if (!saved) return;
  try {
    const res = await postJson("/api/run", { dry_run: dryRun, limit });
    toast(res.message);
  } catch (e) { toast("Ошибка: " + e.message); }
}

async function shutdownApp() {
  await postJson("/api/shutdown", {}).catch(() => {});
  toast("Сервер остановлен. Можно закрыть вкладку.");
}

async function pollLogs() {
  try {
    const r = await fetch("/api/logs");
    const d = await r.json();
    $("dryBtn").disabled = d.running;
    $("runBtn").disabled = d.running;
    if (d.logs.length !== lastLogCount) {
      lastLogCount = d.logs.length;
      const box = $("logBox");
      box.textContent = d.logs.join("\n") || box.textContent;
      box.scrollTop = box.scrollHeight;
    }
  } catch (_) {}
}

async function init() {
  const r = await fetch("/api/state");
  const d = await r.json();
  PRESETS = d.presets;
  SOURCES = d.sources;
  $("provider_label").innerHTML = Object.keys(PRESETS).map(k => `<option value="${k}">${k}</option>`).join("");
  $("provider_label").addEventListener("change", () => syncProviderUI(true));
  $("sourcesChecks").innerHTML = SOURCES.map(([k, title]) => `<label class="chk"><input type="checkbox" id="src_${k}" /> ${title}</label>`).join("");
  fillForm(d.state);
  setInterval(pollLogs, 1200);
}
init();
</script>
</body>
</html>
"""


def create_setup_server(base_dir: Path, port: int = 0) -> ThreadingHTTPServer:
    """Создаёт локальный stdlib HTTP-сервер (127.0.0.1) для GUI-настройки и запуска."""
    logs: list[str] = ["Готово к работе. Заполни вкладки 1–3 (или загрузи резюме) и нажми «Сохранить настройки»."]
    log_lock = threading.Lock()
    run_state = {"running": False}
    server_ref: dict[str, ThreadingHTTPServer | None] = {"srv": None}

    def _append_log(msg: str) -> None:
        with log_lock:
            logs.append(msg)

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                raw = _HTML_PAGE.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if self.path == "/api/state":
                st = load_gui_state(base_dir)
                self._send_json(
                    {
                        "state": asdict(st),
                        "presets": {k: list(v) for k, v in PROVIDER_PRESETS.items()},
                        "sources": [list(pair) for pair in ALL_SOURCES],
                    }
                )
                return

            if self.path == "/api/logs":
                with log_lock:
                    snapshot = list(logs)
                self._send_json({"running": run_state["running"], "logs": snapshot})
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            try:
                body = self._read_json()
            except Exception as exc:
                self._send_json({"error": f"Некорректный JSON: {exc}"}, HTTPStatus.BAD_REQUEST)
                return

            if self.path == "/api/save":
                try:
                    st = state_from_dict(body)
                    env_p, cfg_p, prof_p = save_gui_state(base_dir, st)
                    _append_log(f"[OK] Сохранено: {env_p.name}, {cfg_p.name}, {prof_p.name}")
                    self._send_json({"ok": True})
                except Exception as exc:
                    _append_log(f"[ERR] Ошибка сохранения: {exc}")
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if self.path == "/api/detect-chat":
                token = str(body.get("token") or "").strip()
                me = _tg_get(token, "getMe")
                bot_user = str((me or {}).get("result", {}).get("username") or "").strip() if me else ""
                cid, uname = _extract_chat_from_updates(_tg_get(token, "getUpdates?limit=20"))
                if cid:
                    _append_log(f"[TG] Chat ID определён: {cid}" + (f" (@{uname})" if uname else ""))
                    try:
                        requests.post(
                            f"https://api.telegram.org/bot{token}/sendMessage",
                            json={"chat_id": cid, "text": "✅ Universal AI Job Radar v2.2 подключён к этому чату!"},
                            timeout=10,
                        )
                    except Exception:
                        pass
                    self._send_json({"chat_id": cid, "username": uname})
                else:
                    msg = (
                        f"Открой https://t.me/{bot_user}, нажми /start и снова кликни «Определить сам»."
                        if bot_user
                        else "Не удалось проверить токен — проверь его или узнай Chat ID у @userinfobot."
                    )
                    _append_log(f"[TG] {msg}")
                    self._send_json({"chat_id": "", "bot_url": f"https://t.me/{bot_user}" if bot_user else "", "message": msg})
                return

            if self.path == "/api/import-resume":
                try:
                    filename = str(body.get("filename") or "resume.txt")
                    raw_bytes = base64.b64decode(str(body.get("content_b64") or ""))
                    lang = "en" if str(body.get("language") or "ru") == "en" else "ru"
                    settings = load_runtime_settings(config_path=base_dir / "config.yaml", base_dir=base_dir)
                    router = LLMRouter.from_config(settings.config.llm)
                    if not router.is_available:
                        raise RuntimeError("Сначала введи API-ключ нейросети на вкладке 1.")
                    _append_log(f"[AI] Разбираю резюме {filename}...")
                    text = extract_resume_bytes(filename, raw_bytes)
                    prof, _ = generate_profile_from_resume(router, text, language=lang)
                    _append_log(f"[AI] Профиль «{prof.name}» заполнен в форме!")
                    self._send_json({"profile": prof.model_dump(mode="json")})
                except Exception as exc:
                    _append_log(f"[ERR] Ошибка импорта резюме: {exc}")
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if self.path == "/api/run":
                if run_state["running"]:
                    self._send_json({"message": "Запуск уже выполняется — дождись завершения."})
                    return
                dry_run = bool(body.get("dry_run", False))
                limit_val = body.get("limit")
                limit = int(limit_val) if limit_val is not None else None
                run_state["running"] = True
                lbl = f"Тестовый прогон (limit={limit})" if dry_run else "Боевой запуск"
                _append_log(f"=== {lbl} запущен... ===")

                def _worker() -> None:
                    handler = _ListLogHandler(logs, log_lock)
                    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))
                    root_logger = logging.getLogger()
                    root_logger.setLevel(logging.INFO)
                    root_logger.addHandler(handler)
                    try:
                        settings = load_runtime_settings(config_path=base_dir / "config.yaml", base_dir=base_dir)
                        run_pipeline(settings, dry_run=dry_run, limit=limit)
                        _append_log(f"=== {lbl} завершён! Отчёты в папке output/ ===")
                    except Exception as exc:
                        _append_log(f"[ERR] Ошибка запуска: {exc}")
                    finally:
                        root_logger.removeHandler(handler)
                        run_state["running"] = False

                threading.Thread(target=_worker, daemon=True).start()
                self._send_json({"message": f"{lbl} запущен! Смотри лог внизу."})
                return

            if self.path == "/api/shutdown":
                self._send_json({"ok": True})
                srv = server_ref["srv"]
                if srv is not None:
                    threading.Thread(target=srv.shutdown, daemon=True).start()
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    srv = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    server_ref["srv"] = srv
    return srv


def run_gui_app(base_dir: Path) -> int:
    """Поднимает локальный stdlib HTTP-сервер и открывает GUI в браузере пользователя."""
    srv = create_setup_server(base_dir, port=0)
    port = srv.server_address[1]
    url = f"http://127.0.0.1:{port}"
    print(f"=== GUI настройки открыт в браузере: {url} ===")
    print("Чтобы закрыть, нажми 'Закрыть сервер' в браузере или Ctrl+C здесь.")
    webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0
