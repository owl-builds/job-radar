# 📡 Universal AI Job Radar v2

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Tests: 29 passed](https://img.shields.io/badge/pytest-29%20passed-2ea44f?logo=pytest&logoColor=white)](#разработка-и-тесты)
[![Code style: ruff](https://img.shields.io/badge/ruff-0%20errors-D7FF64?logo=ruff&logoColor=black)](#разработка-и-тесты)
[![FastAPI Web CRM](https://img.shields.io/badge/Web%20CRM-FastAPI-009688?logo=fastapi&logoColor=white)](#-web-dashboard-и-интерактивный-telegram-бот)
[![Docker Ready](https://img.shields.io/badge/docker-compose-2496ED?logo=docker&logoColor=white)](#-запуск-через-docker-compose-247)

**Универсальная модульная платформа мониторинга, обогащения, AI-скоринга вакансий и Career CRM на Python.**

Собирает вакансии из **11 подключаемых источников** (РФ, Казахстан/СНГ, Global Remote и открытые Telegram-каналы), дозагружает полные тексты карточек (**Full-Text Hydration**), отсеивает шум и нечёткие дубли, оценивает совпадение в **2-фазном батч-режиме** через любой LLM-провайдер (**Google Gemini, OpenRouter, DeepSeek, Groq, OpenAI, локальный Ollama**) с самообучением на твоём фидбеке, и предоставляет **двустороннего Telegram-бота** + **локальный Web Dashboard (Kanban CRM + аналитика рынка)**.

> **Fork & Next-Gen Re-architecture:** этот репозиторий — форк и глубокая переработка проекта [nemnogoyounosti/job-radar](https://github.com/nemnogoyounosti/job-radar) (~90% кодовой базы переписано с сохранением обратной совместимости конфигов и БД из v1). Подробный лог релиза — в [CHANGELOG.md](CHANGELOG.md).

---

## 🔍 Все отличия форка v2 от оригинала (`nemnogoyounosti/job-radar`)

### Сравнительная таблица (v1 → v2)

| Слой | Оригинал (`job-radar` v1) | Этот форк (`Universal AI Job Radar v2`) |
|---|---|---|
| **Универсальность и профили** | Один профиль, жёстко зашитый в `SYSTEM_PROMPT` внутри `ai_scorer.py`. Личное резюме хранилось в трекаемом `config.yaml`. | **0% хардкода.** Любое количество независимых профилей (`profiles/*.yaml`), автогенерация профиля из резюме `.pdf`/`.md`/`.txt` через AI, строгая валидация **Pydantic v2** и изоляция личных файлов в `.gitignore`. |
| **LLM и экономика** | Только Google Gemini (`google-genai`), 1 вакансия = 1 запрос с `time.sleep(4.2)`. Полный профиль шлётся на каждый запрос, письмо генерируется даже для нерелевантных вакансий. | **Мульти-LLM роутер** (`Gemini` + любые `OpenAI-compatible`: OpenRouter, DeepSeek, Groq, Ollama, OpenAI) с авто-fallback при `429`/`401` и динамическим RPM-лимитером. **2-фазный батч-скоринг** (5–8 вакансий за 1 запрос; письмо и ATS-подсказки только для `score >= min_score`) — в **5–8× быстрее и экономичнее**. |
| **Сбор и полнота данных** | Последовательный сбор (8 площадок), у HH только сниппет, у Geekjob описание не загружалось вообще, у Работа.ру и SuperJob подставлялись заглушки `"См. Работа.ру"`. | Параллельный сбор через единый `HttpClient` (пул сессий, retry/backoff, прокси, per-host rate limiter). **11 плагинных источников** (`@register_source`): добавлены `hh_kz`, `remotive`, `remoteok`. **Full-Text Hydration** (API + `schema.org` JSON-LD) дозагружает полное описание, `key_skills`, компанию и ЗП. |
| **Фильтрация и дедупликация** | Стоп-слова только по заголовку; точный SHA-256 `(title + company)` ломался на `ООО`/`АО`, скобках `(удалённо)` и заглушках компаний. | Нормализация юрлиц и заголовков + **нечёткая дедупликация (`RapidFuzz`)**; стоп-слова по заголовку и описанию; **динамический чёрный список компаний**; фильтр минимальной ЗП с конвертацией валют (`RUB`/`KZT`/`USD`/`EUR`); фильтр возраста (`max_age_days`). |
| **БД, очереди и CI/CD** | При ошибке AI вакансия сохранялась с `score=0` и терялась навсегда; карточки сверх лимита TG не доотправлялись; `actions/cache` в CI сгорал через 7 дней без `concurrency`. | **SQLite WAL (схема v3)** с автомиграцией `v1/v2 → v3`. Статус `ai_error` с автоповтором (`--retry-errors`), очереди доставки Telegram и Sheets, тихие часы `quiet_hours`, идемпотентный Sheets, health-мониторинг парсеров (`source_runs`). В GitHub Actions — `concurrency` и персистентная ветка `radar-state`. |
| **UX и продуктовые фичи** | Односторонняя push-рассылка в Telegram (с риском обрыва HTML на 4090 символах) + локальный Excel/CSV. | **Интерактивный Telegram-бот** (`--bot`) с inline-кнопками (`⭐ / ✅ / 👎 / 🚫 / ✉️ / 🎯`) и **Self-Learning** на фидбеке. **Локальный Web Dashboard** (`--web`, FastAPI): лента, **Kanban CRM**, заметки, follow-up, аналитика зарплат и **Skill-Gaps**, **Interview Prep** и перезапись писем. |
| **Инженерная база** | 0 тестов, нет линтера, расхождение `README` (`ai.*`) и `config.yaml` (`scoring.*`), нет Docker. | `pyproject.toml`, `ruff` (0 ошибок), **29 автотестов `pytest`**, `Dockerfile` + `docker-compose.yml` + встроенный планировщик (`--scheduler`). |

### 12 исправленных багов оригинала (`B1`–`B12`)

1. **`B1` — Хардкод личности в `ai_scorer.py`:** системный промпт полностью динамически генерируется из `ProfileConfig` (`PromptBuilder`).
2. **`B2` — Потеря вакансий при сбое LLM:** ошибки API получают `status='ai_error'` + `ai_attempts` и автоматически перепроверяются (вместо вечного `score=0` в БД).
3. **`B3` — Потеря вакансий сверх `max_telegram_cards` / при сбое Sheets:** доставка работает от очередей в БД (`sent_to_telegram=0`, `exported_to_sheets=0`).
4. **`B4` — Обрыв HTML-тегов в Telegram (`text[:4090]`) и отсутствие retry на 429:** поблочное усечение выполняется *до* обёртки в HTML-теги; добавлен retry с уважением `retry_after`.
5. **`B5` — Контакты искались только в Telegram-каналах:** универсальный экстрактор достаёт `@username`, `t.me/...` и `email` с любых площадок.
6. **`B6` — Слепые парсеры и чужой User-Agent:** нейтральный настраиваемый `User-Agent`, дозагрузка полных карточек (HH API, JSON-LD `JobPosting`, DOM) и пагинация Getmatch.
7. **`B7` — Слабая дедупликация и отсутствие ЗП/blacklist фильтров:** нормализация юрлиц, `RapidFuzz`, конвертер валют и чёрный список компаний.
8. **`B8` — Дорогой синхронный скоринг со `sleep(4.2)`:** 2-фазный батч-скоринг (экономия вызовов и токенов в 5–8×).
9. **`B9` — Последовательный сбор и затирание боевого Excel при `--dry-run`:** параллельный сбор по источникам и отдельные файлы `output/dry_run_vacancies.*`.
10. **`B10` — Расхождение `README` с `config.yaml` и приватные данные в Git:** Pydantic v2 проверка (`--check-config`) и чистые шаблоны `*.example.yaml`.
11. **`B11` — Потеря БД через 7 дней и гонки в GitHub Actions:** `concurrency` + служебная orphan-ветка `radar-state` + алерты о деградировавших парсерах.
12. **`B12` — Потеря встроенных `<a href>` ссылок и старые посты в Telegram-каналах:** извлечение скрытых гиперссылок и фильтрация по `max_age_days`.

---

## 🏗 Архитектура v2

```mermaid
flowchart LR
    subgraph Cfg["Конфигурация (Pydantic v2)"]
        C1["config.yaml + .env"]
        C2["profiles/*.yaml (1..N треков)"]
    end

    subgraph Collect["1. Параллельный сбор (11 источников)"]
        S1["HH Family: hh.ru / hh.kz / zarplata"]
        S2["RU IT & Mass: Habr / Geekjob / Getmatch / Rabota / SuperJob"]
        S3["Telegram-каналы (t.me/s/ + ссылки)"]
        S4["Global Remote: Remotive / RemoteOK"]
    end

    subgraph Filter["2. Фильтрация + Full-Text Hydration"]
        F1["Возраст, стоп-слова, blacklist, min_salary (RUB/KZT/USD/EUR)"]
        F2["Дедупликация v2: ID + нормализованный FP + RapidFuzz"]
        F3["Full-Text Hydration (API / JSON-LD / DOM)"]
    end

    subgraph LLM["3. Мульти-LLM 2-фазный скоринг + Self-Learning"]
        L1["LLM Router: Gemini / OpenRouter / DeepSeek / Groq / Ollama"]
        L2["Фаза 1: Батч-скоринг (5-8 шт.) + few-shot якоря фидбека"]
        L3["Фаза 2: Только score >= min_score -> cover_letter + ATS gaps"]
    end

    subgraph Store["4. Хранилище (SQLite WAL v3)"]
        D1["vacancies (CRM, очереди, ai_error retry, notes, prep)"]
        D2["blocked_companies + source_runs + bot_state"]
    end

    subgraph UX["5. Доставка и интерфейсы"]
        U1["Telegram-бот (HTML-safe + inline-кнопки + команды)"]
        U2["Web Dashboard (FastAPI: Лента, Kanban CRM, Аналитика, Резюме)"]
        U3["Excel (2 листа) / CSV / Google Sheets"]
    end

    Cfg --> Collect --> F1 --> F2 --> F3 --> L1 --> L2 --> L3 --> D1
    Collect --> D2
    D1 --> UX
    D2 --> UX
```

---

## 🚀 Быстрый старт (локально)

Требуется **Python 3.10+**.

```bash
git clone https://github.com/owl-builds/job-radar.git
cd job-radar

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux / macOS:
source .venv/bin/activate

pip install -r requirements.txt
```

1. **Создай `.env` и `config.yaml` из шаблонов:**
   ```bash
   cp .env.example .env
   cp config.example.yaml config.yaml
   ```
2. **Укажи ключи любого LLM-провайдера в `.env`:**
   - **Google Gemini:** задай `GEMINI_API_KEY` (бесплатно в Google AI Studio).
   - **OpenRouter / DeepSeek / Groq / OpenAI / локальный Ollama:**
     ```env
     LLM_PROVIDER=openai_compatible
     LLM_API_KEY=sk-...
     LLM_BASE_URL=https://openrouter.ai/api/v1   # или http://localhost:11434/v1 для Ollama
     LLM_MODEL=google/gemini-2.5-flash-lite
     ```
   - Опционально укажи резервный провайдер (`LLM_FALLBACK_PROVIDER`, `LLM_FALLBACK_API_KEY`, `LLM_FALLBACK_MODEL`, `LLM_FALLBACK_BASE_URL`) — включится автоматически при `429` или сбоях.
3. **Настрой свой профиль поиска** (два способа):
   - **Автоматически из резюме (PDF / MD / TXT):**
     ```bash
     python main.py --import-resume path/to/resume.pdf --out profiles/my_track.local.yaml
     ```
   - **Вручную:** скопируй `profiles/example_universal.yaml` в `profiles/my_track.local.yaml` и пропиши его путь в `profile_files:` внутри `config.yaml` (файлы `config.yaml` и `profiles/*.local.yaml` в `.gitignore`).
4. **Проверь конфиг и запусти:**
   ```bash
   python main.py --check-config                         # Валидация config.yaml (v2 или legacy v1)
   python main.py --dry-run --no-ai --limit 10 --verbose # Проверка парсеров без траты LLM
   python main.py --dry-run --limit 6                    # Тест с 2-фазным AI-скорингом
   python main.py                                        # Боевой запуск
   ```

> **Переезд с оригинала (`nemnogoyounosti/job-radar`):** просто подложи старый `config.yaml` и/или `vacancies.db` — при старте они автоматически мигрируют в формат v2/v3 без потери истории!

---

## 🖥 Web Dashboard и интерактивный Telegram-бот

### Локальный Web Dashboard (`FastAPI`)
```bash
python main.py --web --port 8080
# Открой в браузере: http://127.0.0.1:8080
```
Внутри (тёмная тема, без Node.js сборки):
- **Лента вакансий** с фильтрами (профиль, поиск, этап, источник, мин. скор), красными флагами `🚩`, ATS-подсказками, перезаписью письма (в т.ч. на EN) и генератором шпаргалки **Interview Prep**.
- **Kanban CRM** (`Новые → ⭐ Избранные → ✅ Откликнулся → 🎙 Собеседование → 🏆 Оффер → ❌ Отказ`) с личными заметками и датой `follow-up`.
- **Аналитика рынка:** KPI, распределение зарплат, здоровье и конверсия источников, **Топ Skill-Gaps** (каких навыков чаще всего не хватает).
- **Импорт резюме:** загрузка `.pdf`/`.md`/`.txt` прямо из браузера с сохранением YAML-профиля.
- **Чёрный список компаний** и кнопка **▶ Запустить сбор** прямо из интерфейса.

### Интерактивный Telegram-бот (`long-polling`)
```bash
python main.py --bot
```
- Под каждой карточкой прикрепляются кнопки: `⭐ Сохранить`, `✅ Отклик`, `👎 Скрыть`, `🚫 Компания`, `✉️ Переписать`, `🎯 Собес`.
- Нажатия `⭐`/`✅`/`👎` автоматически обучают AI-скорер (**Self-Learning Feedback Loop**).
- Команды управления: `/start`, `/top [N]`, `/saved`, `/applied`, `/stats`, `/blacklist`, `/unblock <name>`, `/pause`, `/resume`, `/run`.

---

## 🐳 Запуск через Docker Compose (24/7)

Поднимает все три сервиса одновременно (`web` на порту `8080`, интерактивный `bot` и автономный `scheduler` каждые 30 минут) поверх общей персистентной SQLite-БД:

```bash
cp .env.example .env
cp config.example.yaml config.yaml
docker compose up -d --build
```

---

## ☁️ Бесплатный автозапуск 24/7 через GitHub Actions

Workflow [`.github/workflows/job_radar.yml`](.github/workflows/job_radar.yml) защищён `concurrency` и хранит `vacancies.db` в служебной orphan-ветке `radar-state` (не сгорает через 7 дней):
1. Добавь секреты в **Settings → Secrets and variables → Actions**: `GEMINI_API_KEY` (или `LLM_PROVIDER`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_BASE_URL` + опционально `LLM_FALLBACK_*`), `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (и опционально `HH_ACCESS_TOKEN`, `GOOGLE_SHEETS_ID`, `GOOGLE_CREDENTIALS_JSON`, `TZ_OFFSET_HOURS`).
2. В **Settings → Actions → General → Workflow permissions** включи **Read and write permissions** (для сохранения `radar-state`).
3. Запусти **Universal AI Job Radar v2** во вкладке **Actions**.

---

## ⌨️ Справочник CLI

| Команда | Назначение |
|---|---|
| `python main.py` | Боевой запуск всех активных профилей |
| `python main.py --profile <id>` | Запуск только одного профиля |
| `python main.py --config <path>` | Использовать указанный YAML-файл конфигурации |
| `python main.py --dry-run --limit 6` | Пробный прогон без записи в БД, Telegram и Sheets (отчёт в `output/dry_run_*`) |
| `python main.py --no-ai` | Отключить вызовы LLM (проверить сбор, hydration и фильтры) |
| `python main.py --retry-errors` | Переанализировать только вакансии со `status='ai_error'` |
| `python main.py --bot` | Интерактивный Telegram-бот (inline-кнопки, Self-Learning, команды) |
| `python main.py --web --port 8080` | Локальный Web Dashboard (Kanban CRM, аналитика, импорт резюме) |
| `python main.py --scheduler --interval-min 30` | Автономный фоновый цикл сбора по таймеру |
| `python main.py --import-resume cv.pdf` | Генерация YAML-профиля из `.pdf`/`.md`/`.txt` резюме через AI |
| `python main.py --check-config` | Проверить схему конфига (v2 или legacy v1), профили и наличие ключей |
| `python main.py --stats` | Показать сводку БД, воронку CRM, Skill-Gaps и здоровье источников |

---

## 🧪 Разработка и тесты

```bash
pip install -e ".[dev]"
ruff check job_radar tests main.py
pytest -v
```

---

## 📂 Структура проекта

```text
├── main.py                              # CLI-точка входа (пайплайн, бот, веб, планировщик, импорт резюме)
├── pyproject.toml                       # Зависимости, ruff, pytest
├── Dockerfile & docker-compose.yml      # Автономный запуск 24/7 (web + bot + scheduler)
├── CHANGELOG.md                         # Полный лог изменений релиза v2.0.0
├── LICENSE                              # MIT License
├── config.example.yaml                  # Шаблон глобальной конфигурации v2
├── profiles/example_universal.yaml      # Шаблон профиля поиска
├── .github/workflows/job_radar.yml      # GitHub Actions 24/7 с веткой radar-state
├── job_radar/
│   ├── config_schema.py                 # Pydantic v2 схемы + автомиграция legacy v1
│   ├── http_client.py                   # Потокобезопасный HTTP-клиент + per-host rate limiter
│   ├── normalization.py                 # Нормализация, RapidFuzz, ЗП/валюты, контакты, даты
│   ├── db.py                            # SQLite WAL v3, миграция v1->v3, CRM, блоклист, аналитика
│   ├── pipeline.py                      # Оркестратор: параллельный сбор, hydration, Self-Learning скоринг
│   ├── bot.py                           # Интерактивный Telegram-бот (long-polling, inline-кнопки, команды)
│   ├── web/                             # Локальный Web Dashboard (FastAPI + Kanban CRM + аналитика + резюме)
│   ├── sources/                         # 11 плагинных источников (HH/KZ/Zarplata/Habr/Geekjob/Getmatch/Rabota/SuperJob/TG/Remotive/RemoteOK)
│   ├── llm/                             # Провайдеры (Gemini + OpenAI-compatible), роутер, 2-фазный скорер, Copilot
│   └── exporters/                       # Telegram (HTML-safe + кнопки + 429 retry), Excel (2 листа)/CSV, Google Sheets
└── tests/                               # 29 юнит- и интеграционных тестов (pytest)
```

---

## 🙏 Credits & License

Основано на идее и первой версии [nemnogoyounosti/job-radar](https://github.com/nemnogoyounosti/job-radar). Распространяется под лицензией [MIT](LICENSE).
