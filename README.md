# 📡 Universal AI Job Radar v2.12.0

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Code style: ruff](https://img.shields.io/badge/ruff-0%20errors-D7FF64?logo=ruff&logoColor=black)](#разработка-и-тесты)
[![Tests: pytest](https://img.shields.io/badge/pytest-passing-2ea44f?logo=pytest&logoColor=white)](#разработка-и-тесты)

**Локальный мультипрофильный AI-радар вакансий и помощник откликов с веб-интерфейсом без тяжёлых серверных зависимостей, двухфазным аудитом работодателей, защитой сопроводительных писем от галлюцинаций и компактной доставкой в Telegram.**

Собирает вакансии с **10 площадок** (`hh.ru`, `hh.kz`, `zarplata.ru`, `Habr Career`, `Geekjob`, `Getmatch`, `Rabota.ru`, открытые `Telegram`-каналы с автокаталогом, `Remotive`, `RemoteOK`), дозагружает полные тексты описаний (**Full-Text Hydration**), отсекает фейковую удалёнку, архивные пустышки, обязательные анкеты-опросники (`has_test`) и зарплатный кликбейт, оценивает позиции через каскад LLM (**Google Gemini с ротацией ключей, Mistral, Groq, OpenRouter, DeepSeek, OpenAI, Ollama**) и готовит честные адресные отклики без ИИ-штампов.

> **Финальный релиз ветки `v2.x` (`v2.12.0`):** полностью универсальная архитектура без зашитых персональных данных (личные профили `profiles/*.local.yaml`, `.env`, `config.yaml` и `vacancies.db` изолированы в `.gitignore`). Полная история изменений — в [CHANGELOG.md](CHANGELOG.md).

---

## ⚡ Быстрый запуск за 2 минуты

### На Windows (в 1 клик)
1. Скачай и распакуй архив релиза (или клонируй репозиторий).
2. Запусти **`start_setup.bat`** — скрипт автоматически создаст виртуальное окружение `.venv`, установит зависимости и откроет локальный веб-интерфейс в браузере:
   - **Мастер за 3 шага:** вставь бесплатный ключ Google Gemini → перетащи резюме (`.pdf`, `.docx`, `.md` или `.txt`) → запусти первый поиск.
   - **Разбор входящих на одном экране:** живые бейджи совпадения, краткая выжимка плюсов и рисков, готовое проверенное письмо, отклик в 1 клик, `Undo` случайных действий за 5 секунд, чёрный список компаний и генератор напоминаний рекрутеру (Follow-up).
3. Для фонового или консольного запуска по расписанию — **`run_radar.bat`**.

### Через терминал (Windows / Linux / macOS)
```bash
git clone https://github.com/owl-builds/job-radar.git
cd job-radar
python -m venv .venv
.venv\Scripts\activate          # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

# Открыть локальный веб-интерфейс настройки и разбора вакансий:
python main.py --gui

# Или пройти консольный мастер настройки:
python main.py --setup
```

---

## 🧠 Ключевые возможности `v2.12.0`

- **Двухфазный AI-скоринг и глубокий аудит (`scorer.py`, `auditor.py`):**
  - *Фаза 1 (батч-отсев):* быстрая оценка пачками с прозрачной рубрикой `4 × 25` и детерминированными правилами против фейковой удалёнки (*Anti-Bait-and-Switch*), пустышек, сдельного фриланса без ставки и ложных языковых штрафов на голый тег «Английский язык».
  - *Фаза 2 (аудит и письмо):* передача полного описания (до 15 000 символов с гарантированным сохранением хвоста вакансии и кодовых слов), проверка карточки работодателя, честная сверка навыков и вопросы для HR.
- **Двухпроходный страж честности писем (`letter_guard.py`):**
  - Проверяет черновик на выдуманный опыт, запрещённые роли (`hard_no_claims`), пафосные клише, длинные/средние тире (`—`/`–`), опечатки LLM, чужие URL, непрошеные телефоны/зарплатные ожидания и требования «ответить без ИИ» (`[НАПИСАТЬ ОТ РУКИ: ...]`). При нарушении запускает автоматический проход редактора-чистильщика.
- **Трёхконтурное самообучение (`learner.py`):**
  - Учится на отказах («Мимо» с причиной), сохранённых эталонных письмах (`golden_letter` diff) и текстовых разборах ошибок, удерживая компактный пул до 15 активных правил без дублей.
- **Компактный Telegram-бот и фоновый демон (`telegram_notifier.py`, `tg_poller_daemon.py`):**
  - 1 запуск = 1 аккуратная сводка без спама; интерактивные кнопки работают в фоне через лёгкий локальный демон.
- **Мультипрофильность и отказоустойчивость:**
  - Неограниченное число независимых карьерных треков (`profiles/*.local.yaml`), ротация нескольких ключей через запятую и мгновенный переход на резервные LLM при `429`/`503`/`401`/`402`.

---

## 🏗 Архитектура пайплайна

```mermaid
flowchart LR
    subgraph Cfg["1. Профили и память"]
        C1["config.yaml + .env"]
        C2["profiles/*.local.yaml + skill_tiers"]
        C3["SQLite learning_rules + golden_letters"]
    end

    subgraph Collect["2. Сбор и гидратация (10 площадок)"]
        S1["HH / HH.kz / Zarplata (queries + fulltext + has_test)"]
        S2["Habr / Geekjob / Getmatch / Rabota"]
        S3["Telegram-каналы + автокаталог tg_catalog"]
        S4["Remotive / RemoteOK"]
    end

    subgraph Core["3. Двухфазное AI-ядро v2.12"]
        L1["LLMRouter (ротация ключей + fallback)"]
        L2["Фаза 1: Батч-скоринг + анти-фейк фильтры"]
        L3["Фаза 2: Аудит работодателя + черновик письма"]
        L4["LetterGuard: Anti-AI-Marker + редактор честности"]
    end

    subgraph Out["4. Рабочее место и доставка"]
        O1["Локальный Web UI (онбординг, воронка, Undo, Follow-up)"]
        O2["Компактный отчёт в Telegram + фоновый демон кнопок"]
        O3["Excel (2 листа) + CSV + Google Sheets"]
    end

    Cfg --> Collect --> L1 --> L2 --> L3 --> L4 --> Out
```

---

## ☁️ Автозапуск 24/7 через GitHub Actions (опционально)

Проект может работать автономно по расписанию в GitHub Actions ([`.github/workflows/job_radar.yml`](.github/workflows/job_radar.yml)), сохраняя состояние `vacancies.db` в изолированной служебной ветке `radar-state`:

1. Создай приватный форк или репозиторий и настрой свой профиль.
2. В **Settings → Secrets and variables → Actions** задай секреты `GEMINI_API_KEY` (опционально `MISTRAL_API_KEY`, `GROQ_API_KEY`), `TELEGRAM_BOT_TOKEN` и `TELEGRAM_CHAT_ID`.
3. В **Settings → Actions → General → Workflow permissions** включи **Read and write permissions**.
4. Запусти workflow **Universal AI Job Radar v2** во вкладке **Actions**.

---

## ⌨️ Команды CLI

| Команда | Назначение |
|---|---|
| `python main.py --gui` | Открыть локальный веб-интерфейс настройки, профилей и разбора вакансий |
| `python main.py --setup` | Консольный мастер первичной настройки (`.env` + `config.yaml` + профиль) |
| `python main.py --import-resume cv.pdf` | Сгенерировать YAML-профиль из `.pdf`/`.docx`/`.md`/`.txt` резюме |
| `python main.py --check-config` | Проверить валидность конфигурации, профилей и ключей |
| `python main.py --dry-run --no-ai --limit 10` | Быстрая проверка парсеров без вызовов LLM и без отправки |
| `python main.py --dry-run --limit 6` | Пробный прогон с AI-скорингом (выгрузка в `output/dry_run_*`) |
| `python main.py` | Боевой запуск всех активных профилей |
| `python main.py --profile <id>` | Запуск только указанного профиля |
| `python main.py --rescore-borderline` | Переоценить пограничные `new`-вакансии (`35 <= score < min_score`) через движок `v2.12` |
| `python main.py --retry-errors` | Дообработать вакансии со статусом `ai_error` |
| `python main.py --stats` | Сводка БД, средние баллы по площадкам и здоровье источников |

---

## 🧪 Разработка и тесты

```bash
pip install -e ".[dev]"
ruff check .
pytest -q
```

---

## 🙏 Credits & License

Развивается как глубоко переработанный универсальный форк [nemnogoyounosti/job-radar](https://github.com/nemnogoyounosti/job-radar). Лицензия: [MIT](LICENSE).
