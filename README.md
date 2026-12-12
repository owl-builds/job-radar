# 📡 Universal AI Job Radar v2.2

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Code style: ruff](https://img.shields.io/badge/ruff-0%20errors-D7FF64?logo=ruff&logoColor=black)](#разработка-и-тесты)
[![GitHub Actions 24/7](https://img.shields.io/badge/GitHub%20Actions-24%2F7%20Free-2088FF?logo=githubactions&logoColor=white)](#-бесплатный-автозапуск-247-через-github-actions)

**Лёгкий, универсальный и безотказный AI-радар вакансий для бесплатного запуска 24/7 в GitHub Actions и локально — без серверов, VPS и лишних зависимостей.**

Собирает вакансии с **11 площадок** (РФ, Казахстан/СНГ, Global Remote и открытые Telegram-каналы), дозагружает полные тексты описаний (**Full-Text Hydration**), отсекает чужие города, низкие вилки, резюме соискателей и нечёткие дубли, оценивает совпадение в **2-фазном батч-режиме** через любой LLM-провайдер (**Google Gemini, OpenRouter, DeepSeek, Groq, OpenAI, локальный Ollama**) и шлёт лучшие предложения с готовым письмом и контактами в **Telegram**, **Excel/CSV** и **Google Sheets**.

> **Fork & Universal Re-architecture:** проект развивается как универсальный форк [nemnogoyounosti/job-radar](https://github.com/nemnogoyounosti/job-radar) — забрали лучшие поисковые находки оригинала, убрали хардкод под одного человека и довели движок до универсального стандарта с обратной совместимостью конфигов и БД из v1. Полный лог — в [CHANGELOG.md](CHANGELOG.md).

---

## ⚡ Подключение за 2 минуты (самый простой способ)

**На Windows (портативный ZIP из Releases):**
1. Скачай и распакуй `Source code (zip)` из последнего релиза в любую папку.
2. Кликни **`start_setup.bat`** — скрипт сам создаст `.venv`, установит зависимости и откроет **простое GUI-окно настройки** (`--gui`):
   - в одном окне вводятся ключи LLM (`gemini-3.5-flash-lite` уже подставлена сама!) и Telegram (кнопка **«Определить Chat ID сам»**),
   - кнопка **«Загрузить резюме (.pdf/.md/.txt)»** сама заполняет поля профиля через AI — можно сразу просмотреть и поправить руками,
   - прямо в этом же окне есть кнопки **«Сохранить настройки»**, **«Тест (5 вакансий)»** и **«Запустить радар сейчас»** с живым логом.
3. Повторный клик по `start_setup.bat` открывает окно с уже сохранёнными настройками (можно в любой момент отредактировать запросы, стоп-слова, площадки и т.д.). Для быстрого фонового запуска без окна — **`run_radar.bat`**.

**Через терминал (Windows / Linux / macOS):**
```bash
git clone https://github.com/owl-builds/job-radar.git
cd job-radar
python -m venv .venv
.venv\Scripts\activate          # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

# Интерактивный мастер сам создаст .env, config.yaml и твой профиль (или соберёт его из PDF/MD резюме!):
python main.py --setup
```

Дальше просто проверь и запускай:
```bash
python main.py --check-config                         # Проверка конфига
python main.py --dry-run --no-ai --limit 10 --verbose # Проверка парсеров (без траты LLM)
python main.py --dry-run --limit 6                    # Тестовый прогон с AI-оценкой
python main.py                                        # Боевой запуск
```

> **Переезд с оригинала (`nemnogoyounosti/job-radar`):** подложи старый `config.yaml` и/или `vacancies.db` — они автоматически мигрируют в v2 без потери истории.

---

## 🔍 Чем этот форк отличается от оригинала

| Возможность | Оригинал (`nemnogoyounosti/job-radar`) | Этот форк (`Universal AI Job Radar v2.1`) |
|---|---|---|
| **Универсальность** | Профиль, география (Новосибирск) и правила письма жёстко зашиты в `ai_scorer.py` и `sources/base.py`. | **0% хардкода.** Любое число независимых профилей (`profiles/*.yaml`), автогенерация профиля из резюме `.pdf`/`.md`/`.txt` (`--import-resume`), мастер `--setup`, валидация **Pydantic v2**, личные файлы в `.gitignore`. |
| **LLM и отказоустойчивость** | Только Google Gemini. | **Мульти-LLM роутер:** Gemini (с автоцепочкой fallback-моделей `3.5-flash-lite → 3.5-flash → 2.5-flash`) **+** любые OpenAI-совместимые API (**OpenRouter, DeepSeek, Groq, OpenAI, Ollama**) с автопереключением при `429`/`503`/`404`/`401`. |
| **Источники (11 шт.)** | 8 площадок (РФ + Telegram), последовательный сбор. | Параллельный сбор через общий `HttpClient` (пул сессий, retry/backoff, прокси, per-host rate limit). **11 плагинных источников:** `hh`, **`hh_kz`**, `zarplata`, `habr`, `geekjob` (быстрая общая лента 3 стр.), `getmatch`, `rabota`, `superjob`, `telegram`, **`remotive`**, **`remoteok`**. |
| **Точность поиска и фильтры** | `fulltext_queries`, `enricher`, анти-резюме в TG, рублёвый фильтр ЗП, гео-фильтр под Новосибирск. | Всё лучшее от оригинала **в универсальном виде**: `fulltext_queries` на HH/KZ/Zarplata, `allowed_office_cities` (любой твой город!), анти-резюме в Telegram, **нечёткая дедупликация (`RapidFuzz`)** + нормализация юрлиц (`ООО`/`АО`/`ТОО`/`LLC`), конвертер валют ЗП (`RUB`/`KZT`/`USD`/`EUR`), `company_blacklist`, `stop_words_description`, `max_age_days` и кэш отсеянных (`status='skipped'`). |
| **Доставка и мониторинг** | Очередь Telegram, безопасный HTML, Excel/CSV, Sheets. | Очереди Telegram **и** идемпотентный Sheets (без дублей по URL), тихие часы `quiet_hours`, 2-листовой Excel («Вакансии» + «Сводка»), `red_flags` + `ats_gaps`, контакты + Google/Yandex Forms, **мониторинг здоровья парсеров** (`source_runs` + алерт при 3 сбоях подряд). |
| **Качество кода** | 0 тестов. | `pyproject.toml`, `ruff` (0 ошибок), полный набор автотестов `pytest`. |

---

## 🏗 Архитектура пайплайна

```mermaid
flowchart LR
    subgraph Cfg["Конфигурация (Pydantic v2)"]
        C1["config.yaml + .env"]
        C2["profiles/*.yaml (1..N треков)"]
    end

    subgraph Collect["1. Параллельный сбор (11 источников)"]
        S1["HH Family: hh.ru / hh.kz / zarplata (title + fulltext)"]
        S2["RU IT & Mass: Habr / Geekjob / Getmatch / Rabota / SuperJob"]
        S3["Telegram-каналы (t.me/s/ + ссылки + анти-резюме)"]
        S4["Global Remote: Remotive / RemoteOK"]
    end

    subgraph Filter["2. Фильтрация + Full-Text Hydration"]
        F1["Возраст, стоп-слова, blacklist, min_salary (RUB/KZT/USD/EUR)"]
        F2["Дедупликация v2: ID + нормализованный FP + RapidFuzz"]
        F3["Full-Text Hydration (API / JSON-LD / DOM) + гео-фильтр + skipped-кэш"]
    end

    subgraph LLM["3. Мульти-LLM 2-фазный батч-скоринг"]
        L1["LLM Router: Gemini / OpenRouter / DeepSeek / Groq / Ollama"]
        L2["Фаза 1: Батч-оценка (6 шт./запрос) -> score, summary, red_flags"]
        L3["Фаза 2: Только score >= min_score -> письмо с хуком + ATS gaps"]
    end

    subgraph Out["4. Хранилище и доставка (SQLite WAL)"]
        O1["Telegram (очередь без потерь, HTML-safe, 429 retry, формы/контакты)"]
        O2["Excel (2 листа) + CSV + идемпотентный Google Sheets"]
        O3["Health-мониторинг источников (source_runs)"]
    end

    Cfg --> Collect --> F1 --> F2 --> F3 --> L1 --> L2 --> L3 --> Out
```

---

## ☁️ Бесплатный автозапуск 24/7 через GitHub Actions

Никакого VPS не нужно — проект работает круглосуточно на бесплатных серверах GitHub ([`.github/workflows/job_radar.yml`](.github/workflows/job_radar.yml)) и вечно хранит `vacancies.db` в служебной ветке `radar-state` (защищено `concurrency` от гонок):

1. Сделай форк репозитория (или работай в своём форке).
2. Настрой `config.yaml` / профиль под себя (или передай секреты).
3. В **Settings → Secrets and variables → Actions** добавь 3 обязательных секрета:
   - `GEMINI_API_KEY` *(или связку `LLM_PROVIDER`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_BASE_URL`)*
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
   - *(опционально: `LLM_FALLBACK_*`, `HH_ACCESS_TOKEN`, `GOOGLE_SHEETS_ID`, `GOOGLE_CREDENTIALS_JSON`, `TZ_OFFSET_HOURS`)*
4. В **Settings → Actions → General → Workflow permissions** включи **Read and write permissions** (чтобы БД сохранялась в ветку `radar-state`).
5. Во вкладке **Actions** выбери **Universal AI Job Radar v2** и нажми **Run workflow**.

---

## ⌨️ Команды CLI

| Команда | Назначение |
|---|---|
| `python main.py --gui` | Простое GUI-окно настройки, редактирования профиля и запуска (0 доп. зависимостей) |
| `python main.py --setup` | Консольный мастер быстрой настройки (`.env` + `config.yaml` + профиль) |
| `python main.py --import-resume cv.pdf` | Автогенерация YAML-профиля из `.pdf`/`.md`/`.txt` резюме через AI |
| `python main.py --check-config` | Проверить конфиг (v2 или legacy v1), профили и наличие ключей |
| `python main.py --dry-run --no-ai --limit 10` | Быстрая проверка парсеров без траты LLM и без отправки |
| `python main.py --dry-run --limit 6` | Пробный прогон с AI-скорингом (выгрузка в `output/dry_run_*`) |
| `python main.py` | Боевой запуск всех активных профилей |
| `python main.py --profile <id>` | Запуск только одного профиля |
| `python main.py --retry-errors` | Дообработать вакансии со `status='ai_error'` |
| `python main.py --stats` | Сводка БД, средние баллы по площадкам и деградировавшие парсеры |

---

## 🧪 Разработка и тесты

```bash
pip install -e ".[dev]"
ruff check job_radar tests main.py
pytest -v
```

---

## 🙏 Credits & License

Основано на [nemnogoyounosti/job-radar](https://github.com/nemnogoyounosti/job-radar). Лицензия: [MIT](LICENSE).
