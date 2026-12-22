# Архитектура Отклик (`Otklik`) v4.0

Техническая карта для разработчиков и мейнтейнеров. Документ описывает все слои системы: от сбора и нормализации вакансий до каскадного LLM-роутера, стража честности `LetterGuard`, трёхконтурного самообучения `learner`, интеллектуального модуля `v4_intel`, хранилища SQLite (`SCHEMA_VERSION = 12`), локального React SPA (`web_dist`) и настольного лаунчера с Windows Tray (`desktop/`).

---

## 1. Обзор системы и поток данных

Отклик v4.0 спроектирован как локальное настольное веб-приложение с нулевой зависимостью от Node.js на машине конечного пользователя: скомпилированный React-бандл хранится в `job_radar/web_dist/` и раздаётся локальным многопоточным HTTP-сервером Python, управляемым из системного трея Windows.

```mermaid
flowchart TD
    T["Windows Tray / desktop/ + launch_otklik.pyw"] --> S["gui_setup.py (ThreadingHTTPServer + REST API)"]
    S --> UI["React 19 SPA (frontend/ -> job_radar/web_dist/)"]
    S --> P["pipeline.py (Оркестратор прогона)"]

    P --> SRC["sources/ (10 площадок + Telegram)"]
    SRC --> NORM["normalization.py (Очистка, ЗП, RapidFuzz, Анти-фейк)"]
    NORM --> DB[("SQLite WAL (db.py, SCHEMA_VERSION=12)")]

    P --> SC["llm/scorer.py (TwoPhaseScorer: Фаза 1 + Фаза 2)"]
    SC --> AUD["llm/auditor.py (Гидратация + Предпроверка + Рубрикатор)"]
    AUD --> LG["llm/letter_guard.py (Стоп-фильтр + Редактор-чистильщик)"]
    SC --> V4["v4_intel/ + copilot.py (Интервью, Резюме, Кластеры, Ollama Bridge)"]
    SC <--> LRN["llm/learner.py (3 контура самообучения)"]

    SC --> RTR["llm/router.py (LLMRouter: Gemini + OpenAI-compat + Ollama)"]
    AUD --> RTR
    LG --> RTR
    V4 --> RTR
    LRN --> RTR

    P --> EXP["exporters/ (Telegram, Excel/CSV, Google Sheets)"]
    TGD["tg_poller_daemon.py (Фоновый демон кнопок TG)"] <--> DB
```

---

## 2. Структура репозитория v4.0

```text
otklik/
├── main.py                         # CLI-вход, запуск пайплайна и --gui сервера
├── Otklik_App.bat                  # Однокликовый старт настольного режима в системном трее Windows
├── launch_otklik.pyw               # Бесконсольный запуск (pythonw) с иконкой в трее Windows
├── start_setup.bat                 # Первичная инициализация .venv, pip install и старт UI
├── run_radar.bat                   # Пакетный CLI-прогон (для Планировщика задач)
├── config.example.yaml             # Шаблон глобальных настроек роутера LLM, HTTP и доставки
├── profiles/                       # Мультипрофильные YAML-конфиги кандидатов
├── desktop/                        # Настольная оболочка Windows Tray, иконка .ico, автозапуск, lock
├── job_radar/
│   ├── config_schema.py            # Pydantic v2 схемы конфигурации и профилей
│   ├── http_client.py              # Централизованный HTTP-клиент (сессии, ретраи, таймауты)
│   ├── normalization.py            # HTML-очистка, парсинг ЗП, RapidFuzz, детекторы рисков
│   ├── db.py                       # SQLite WAL, миграции v1 -> v12 (SCHEMA_VERSION=12)
│   ├── pipeline.py                 # Многопоточный сбор, фильтрация, оценка, экспорт
│   ├── gui_setup.py                # ThreadingHTTPServer, REST API, раздача web_dist/
│   ├── v4_api.py                   # Шлюз API v4 (/api/v4/*): аналитика, дубли, резюме, интервью, Ollama
│   ├── setup_wizard.py             # Хелперы первичной настройки и диагностики окружения
│   ├── tg_poller_daemon.py         # Независимый демон обработки callback-кнопок Telegram
│   ├── tg_poller_lock.py           # Межпроцессная блокировка (Windows Named Mutex / lockfile)
│   ├── tg_poller_manager.py        # Управление жизненным циклом и автозапуском TG-демона
│   ├── sources/                    # Плагины 10 источников и каталог Telegram-каналов
│   ├── llm/                        # Router, Scorer, Auditor, LetterGuard, Learner, Copilot
│   ├── v4_intel/                   # Интеллект v4: interview_copilot, resume_tailor, dedup_cluster, local_ollama_bridge
│   ├── exporters/                  # TelegramNotifier, Excel/CSV/JSON, GoogleSheetsExporter
│   └── web_dist/                   # Предсобранный статический SPA-бандл (index.html + assets/)
├── frontend/                       # Исходники UI (React 19, TypeScript, Vite 6, Tailwind CSS v4, components/insights/)
├── promo_site/                     # Автономный статический лендинг с живым тренажёром
├── docs/v4/                        # Руководство пользователя и техническая карта v4.0
└── tests/                          # Pytest-покрытие ядра, роутера, API, БД и приватности
```

---

## 3. Слой источников (`job_radar/sources/`)

Все коннекторы наследуют единый контракт `BaseSource` (`sources/base.py`) и регистрируются через `sources/registry.py`. Опрос в `pipeline.py` выполняется параллельно через `ThreadPoolExecutor` с изоляцией сбоев по каждому источнику (`SourceFetchResult` возвращает вакансии, предупреждения и ошибки без падения общего прогона).

| Модуль | Площадки | Ключевые детали реализации |
|---|---|---|
| `hh.py` | `hh.ru`, `hh.kz`, `zarplata.ru` | REST-поиск по ролям/регионам, дозагрузка полных текстов, извлечение метаданных работодателя |
| `rabota.py` | `rabota.ru` | Сбор по запросам и регионам, нормализация заглушек компаний |
| `habr.py` | `career.habr.com` | Продуктовые и ИТ-роли, парсинг стека и грейдов |
| `geekjob.py` | `geekjob.ru` | Прямые вакансии продуктовых команд с вилками |
| `getmatch.py` | `getmatch.ru` | Вакансии с открытыми зарплатами и форматом удалёнки |
| `telegram_channels.py` + `tg_catalog.py` | Публичные Telegram-каналы | Чтение веб-превью `t.me/s/` без авторизации аккаунта + каталог и автоподбор каналов под профиль |
| `remotive.py`, `remoteok.py` | `remotive.com`, `remoteok.com` | Опциональные международные источники удалённой работы (`EN`) |

Здоровье каждой площадки логируется в таблицу `source_runs` (количество найденных записей, длительность, статус, текст ошибки) и выводится в диагностике UI и `--stats`.

---

## 4. Нормализация и детерминированные фильтры (`job_radar/normalization.py`)

До отправки любой вакансии в LLM выполняется быстрый и бесплатный слой детерминированной очистки:

1. **Очистка текста и заголовков:** снятие HTML-разметки (`BeautifulSoup`), удаление шумовых локаций в заголовках (`_TITLE_NOISE_RE`), нормализация юрлиц (`ООО`, `АО`, `ИП`, `ТОО`, `LLC`, `Inc`) и отсев плейсхолдеров компаний (`_PLACEHOLDER_COMPANIES`).
2. **Парсинг и конвертация зарплат (`parse_salary_range`):** извлечение диапазонов в `RUB`, `KZT`, `USD`, `EUR`, `BYN`, `UZS`, пересчёт по курсам `DEFAULT_CURRENCY_RATES`, проверка нижней планки `matches_min_salary`.
3. **Дедупликация (`make_fingerprint`, `is_fuzzy_duplicate`):** точный хеш по нормализованной паре `(company, title)` плюс нечёткое сравнение на `RapidFuzz` для отлова репостов одной вакансии на разных площадках и в Telegram.
4. **Анти-фейк и анти-спам детекторы:**
   - `detect_fake_remote`: проверяет противоречие между плашкой «Удалённо» и полным текстом (очные дни, визиты в офис, испытательный срок в штабе, привязка к конкретному городу через `KNOWN_OFFICE_CITIES`).
   - `detect_empty_or_spam_vacancy`: отсекает объявления соискателей (`#ищуработу`, `#резюме`), курсы, вебинары, реферальные воронки и пустышки.
   - `detect_freelance_and_salary_clickbait`: ловит зарплатный кликбейт в хештегах, неоплачиваемые стажировки и разовые подработки.
   - Проверка возраста (`is_too_old`), стоп-слов (`has_stop_word`), чужого офисного города (`is_wrong_city_office`) и чёрного списка (`is_blacklisted_company`).

---

## 5. Каскадный LLM-роутер (`job_radar/llm/router.py`, `providers.py`)

Единая точка вызова моделей с автоматической отказоустойчивостью и учётом токенов (`RouterUsageStats`):

- **Основной провайдер `gemini`:** закреплён на модели `gemini-3.5-flash-lite` (`ALLOWED_GEMINI_MODEL`) с автоматической ротацией по массиву ключей из `GEMINI_API_KEY`.
- **Резервная цепочка OpenAI-compatible и локальные модели:** `groq`, `mistral`, `openrouter`, `deepseek`, `openai` и локальный `ollama` (без выхода данных во внешнюю сеть).
- **Обработка отказов без зависаний:**
  - При `HTTP 401` / `402` провайдер немедленно помечается мёртвым до конца сессии (`dead_providers`), чтобы не тратить время на повторные запросы.
  - При `HTTP 413` выполняется мгновенное сжатие контекста промпта и переход на резервный маршрут без `sleep`.
  - При `HTTP 429` срабатывает ротация следующего ключа в пуле или переход к запасному провайдеру.
- **Структурированный вывод:** все ответы LLM парсятся через `extract_json_text` и валидируются строгими Pydantic v2 моделями (`BatchScoreResponse`, `PrecheckEnrichResponse`, `InterviewPrepResponse` и др.).

---

## 6. Скорер, аудитор и страж честности `LetterGuard`

### Двухфазный скорер (`job_radar/llm/scorer.py`)
- **Фаза 1 (батч-оценка):** группирует прошедшие нормализацию вакансии в батчи и запрашивает первичный балл `0..100`, краткое резюме, плюсы, минусы и красные флаги (`BatchScoreItem`). Дополнительно применяется детерминированная калибровка строгих языковых требований (`_STRICT_EN_HIGH_RE`, `_STRICT_EN_B2_RE`, `_OTHER_MANDATORY_LANG_RE`) и флагов фейковой удалёнки.
- **Фаза 2 (обогащение и предпроверка):** запускается только для вакансий выше порога (или пограничных при `--rescore-borderline`). При необходимости дозагружает полное описание (`_HYDRATE_MIN_DESC_LEN = 600`), запускает предпроверку работодателя (`clean` / `suspicious` / `high_risk`), раскладывает оценку по 4-критериальному рубрикатору (`stack_tasks`, `experience_level`, `conditions_fit`, `company_clarity`), вычисляет честные ATS-пробелы с нормализацией синонимов (`_ATS_SKILL_ALIAS_GROUPS`) и генерирует черновик письма строго по списку подтверждённых фактов (`grounded_facts_used`).

### Аудитор (`job_radar/llm/auditor.py`)
Отвечает за глубокий аудит подозрительных вакансий (`deep_audit_json`), извлечение обязательных требований к отклику (`apply_checklist_json`: тестовые, кодовые слова, прямые вопросы) и генерацию/перегенерацию сопроводительного письма по запросу из UI.

### Страж честности писем (`job_radar/llm/letter_guard.py`)
Двухуровневый барьер против галлюцинаций и ИИ-клише:
1. **Детерминированный программный фильтр (`validate_and_fix_cover_letter`):**
   - Детектор требований «ответить от руки без ИИ» (`_HUMAN_ONLY_PATTERNS`, подстановка маркера `[НАПИСАТЬ ОТ РУКИ]`).
   - Проверка email на битый формат и кириллические символы-двойники (`_ANY_EMAIL_RE` vs `_ASCII_EMAIL_FULL_RE`).
   - Удаление непрошеных зарплатных ожиданий, номеров телефонов/WhatsApp и лишних URL, если работодатель не запрашивал их в описании (`_SALARY_REQUEST_RE`, `_PHONE_REQUEST_RE`, `_EMAIL_REQUEST_RE`).
   - Вычистка исключённых проектов профиля, завышения уровня языков, нереалистичных обещаний сроков (`_UNREALISTIC_PROMISE_RULES`), канцеляризмов и нейросетевых маркеров пунктуации (`sanitize_ai_style_markers`).
2. **Второй проход «Редактор-чистильщик» (`refine_cover_letter_with_editor`):** при обнаружении нарушений или клише мягко пересобирает черновик с сохранением только проверенных фактов из резюме и возвращает список остаточных `letter_warnings_json` для подсветки в UI.

---

## 7. Трёхконтурная система самообучения (`job_radar/llm/learner.py`)

Система персонализирует оценку, аудит и стиль писем без ручного редактирования промптов:

| Контур | Механизм | Хранение и ограничения |
|---|---|---|
| **Контур 1: BM25 Few-Shot + Авто-рефлексия** | Локальный поиск похожих прошлых решений (`tokenize_for_bm25` + лёгкий русский стемминг `_stem_token`) подмешивает релевантные примеры (`applied`/`interview`/`offer` vs `rejected`/`irrelevant`/`skipped`) в промпт скорера. После каждых `AUTO_REFLECTION_THRESHOLD = 5` новых решений асинхронно запускается авто-рефлексия с per-profile lock. | Таблица `learning_rules` (`origin = 'auto_reflection'`), жёсткий потолок `MAX_ACTIVE_LEARNING_RULES = 15` активных правил на профиль с консолидацией дублей. |
| **Контур 2: Diff-Learning и Golden Few-Shot** | При ручной правке черновика письма пользователем в UI вычисляется смысловой diff между исходным черновиком (`original_cover_letter`) и итоговым текстом: извлекаются стилевые правила и сохраняется эталон. | Таблицы `letter_examples` и `learning_rules` (`origin = 'letter_diff'`, `scope = 'letter'`). |
| **Контур 3: Mentor Critique (Пожелания для ИИ)** | Многострочные текстовые замечания пользователя на вкладке «Пожелания для ИИ» (или импорт разбора ошибок) структурируются, дедуплицируются и раскладываются по областям действия (`scoring`, `audit`, `letter`, `all`). | Таблица `learning_rules` (`origin = 'mentor_critique'`), доступно ручное редактирование, включение и удаление через `/api/learning-rules*`. |

---

## 8. Интеллектуальный слой `v4_intel/` и `copilot.py`

В `Отклик v4.0` расширенные аналитические и карьерные модули выделены в отдельный пакет `job_radar/v4_intel/` (в связке с `job_radar/llm/copilot.py`):

- **`interview_copilot.py` (Подготовка к собеседованию):** формирует персональный пакет подготовки под конкретную вакансию (`role_summary`, `likely_questions` с честными углами ответа, `gap_talking_points` по пробелам стека, `questions_to_ask` работодателю и `test_task_tips` по тестовому заданию) с контекстным Anti-Lying Guard и санитайзером тире.
- **`resume_tailor.py` (Аналитика рынка и усиление резюме):** за `< 40 мс` считает рыночную сводку (`compute_market_insights`: квартили зарплат `P25`, медиана `P50`, `P75` в RUB, топ-12 востребованных навыков с отметкой `in_profile` и воронку по площадкам `source_funnel`) и генерирует честные формулировки для усиления резюме и поисковых запросов (`generate_resume_recommendations`).
- **`dedup_cluster.py` (Кросс-площадочная кластеризация дублей):** за `< 30 мс` группирует дубли и репосты одной позиции между площадками и Telegram-каналами (`compute_duplicate_clusters`, Cluster-Aware DSU с проверкой грейдов, стеков и вилок) и выбирает лучший первоисточник (`recommended_id`).
- **`local_ollama_bridge.py` (Локальный мост Ollama):** автообнаружение локального сервера Ollama, проверка доступных моделей и бесшовная маршрутизация оффлайн-инференса без отправки данных резюме во внешнюю сеть.
- **`copilot.py` (Импорт резюме и Follow-up HR):** извлечение текста из `.pdf`, `.docx`, `.md`, `.txt` (`extract_resume_bytes`), автонастройка стартового профиля строго на фактах (`_ground_and_clean_profile`) и генерация деликатных напоминаний рекрутеру по откликам без ответа 4+ дня (`/api/vacancies/generate-followup`).

---

## 9. Хранилище SQLite (`job_radar/db.py`, `SCHEMA_VERSION = 12`)

Локальная база `vacancies.db` работает в режиме `WAL` (`PRAGMA journal_mode=WAL`) с безопасными транзакциями и идемпотентными последовательными миграциями от `v1` до `v12`:

| Таблица | Назначение |
|---|---|
| `vacancies` | Основная сущность: нормализованные поля, `fingerprint`, `profile_id`, балл и 4-критериальный разбор, `deep_audit_json`, `apply_checklist_json`, `letter_warnings_json`, `cover_letter` / `original_cover_letter`, CRM-статусы (`user_status`, `applied_at`, `follow_up_at`) и JSON-поле шпаргалки к интервью (`interview_prep`) |
| `profiles` | Реестр профилей поиска, привязка к YAML, активное состояние и метаданные последнего прогона |
| `learning_rules` | Активные и архивные правила самообучения (`scope`, `origin`, вес, счётчик срабатываний) |
| `letter_examples` | Эталонные отредактированные письма кандидата (Golden Few-Shot база) |
| `source_runs` | Телеметрия прогонов 10 источников (здоровье, объём, ошибки) |
| `blocked_companies` | Локальный чёрный список компаний по нормализованному имени |
| `bot_state` | Состояние Telegram-поллера (`last_update_id`, метаданные сессии) |
| `tg_notifications` | Журнал отправленных сводок и привязка `message_id` к вакансиям для обработки кнопок |
| `interview_prep_cache` (миграция `v12`) | Быстрый кэш сгенерированных пакетов подготовки к собеседованию (`vacancy_id PRIMARY KEY, profile_id, prep_json, updated_at`) плюс скоростные индексы `idx_vac_user_status` и `idx_vac_source` |

---

## 10. Локальный веб-сервер и React SPA (`gui_setup.py`, `frontend/` -> `web_dist/`)

- **HTTP-сервер (`job_radar/gui_setup.py`):** многопоточный `ThreadingHTTPServer`, биндится строго на `127.0.0.1` (без публикации в локальную сеть). Раздаёт статический бандл `job_radar/web_dist/` и JSON REST API:
  - Состояние и профили: `/api/state`, `/api/save`, `/api/profiles/{switch,create,toggle,delete}`, `/api/logs`.
  - Вакансии и CRM: `/api/vacancies` (с обогащением `duplicate_count` / `duplicate_siblings`), `/api/vacancies/{feedback,apply-letter,learn-from-letter,generate-letter,generate-followup,rescore-borderline}`, а также маршруты `v4_api.py`: `GET /api/v4/market-insights`, `GET /api/v4/duplicates`, `GET /api/v4/ollama-status`, `POST /api/v4/resume-recommendations`, `POST /api/v4/interview-prep`.
  - Обучение и чёрный список: `/api/learning-rules*`, `/api/letter-examples/delete`, `/api/companies/{blacklist,unblacklist}`.
  - Инфраструктура: `/api/ai-setup/start`, `/api/test-llm`, `/api/run`, `/api/scheduler/*`, `/api/tg-poller/*`, `/api/shutdown`.
- **Фронтенд (`frontend/` -> `job_radar/web_dist/`):**
  - Стек: React 19, TypeScript, Vite 6, Tailwind CSS v4, `lucide-react`.
  - Дизайн-токены (`frontend/src/styles/tokens.css`): две сбалансированные темы `День` (`#EFF3F9` / `#FFFFFF` / `#2563EB`) и `Ночь` (`#13161F` / `#181C26` / `#1D2230`), доступные по атрибуту `data-theme`.
  - Ключевые представления (4 раздела сайдбара): `OnboardingWizard` (3 шага), `InboxView` (очередь + бейдж кросс-площадочных дублей + центральная карточка с вкладками `Кратко о вакансии`, `Полное описание`, `О работодателе` + правая студия `Письмо отклика` / `Пожелания для ИИ`), `ApplicationsView` (CRM-реестр + вкладки `Отправленное письмо`, `Напомнить HR`, `К собеседованию`), `MarketInsightsView` (`Аналитика рынка` + модалка `ResumeRecommendationsModal` «Как усилить резюме под рынок»), `SettingsView` (`ResumeProfileTab`, `AiMemoryTab`, `AutopilotTab`, `KeysTelegramTab`), `ToastHost` (отмена действий за 6 секунд).
  - Собранный бандл коммитится в `job_radar/web_dist/`, поэтому конечному пользователю не нужен Node.js.

---

## 11. Настольный слой Windows Tray (`desktop/`, `launch_otklik.pyw`)

- **Запуск без консоли (`Otklik_App.bat` / `launch_otklik.pyw`):** стартует под `pythonw.exe`, поднимает локальный HTTP-сервер в фоновом потоке, проверяет готовность порта и открывает UI в окне приложения (Edge/Chrome `--app=`) или системном браузере.
- **Системный трей (`desktop/`):**
  - Иконка в области уведомлений Windows с 6 пунктами контекстного меню: **Открыть Отклик**, **Запустить поиск сейчас**, **Статус автопилота**, **Открыть папку данных**, **Автозапуск с Windows**, **Выход** (корректный `shutdown` HTTP-сервера, остановка поллера и освобождение мьютекса и runtime-файла).
  - Защита от повторного запуска (single-instance lock / Windows Named Mutex): при повторном клике по ярлыку просто открывается вкладка уже запущенного экземпляра.
  - Опциональная регистрация в автозапуске текущего пользователя Windows (`HKCU` / папка Startup без прав администратора).
- **Независимый Telegram-демон (`tg_poller_daemon.py` + `tg_poller_lock.py`):** обрабатывает нажатия кнопок под сводками в Telegram даже при закрытом окне браузера, синхронизируясь с БД через именованный мьютекс.

---

## 12. Безопасность, приватность и контроль качества

- **Локальность по умолчанию:** все данные (`vacancies.db`, `profiles/*.yaml`, `.env`, `logs/`) хранятся на диске пользователя и исключены из Git через `.gitignore`.
- **Никаких учётных данных площадок:** парсинг открытых вакансий выполняется без логинов и cookie-сессий соискателя; отправка откликов всегда инициируется вручную пользователем.
- **Контроль качества (`.github/workflows/ci.yml`):**
  - `ruff check .` - статический анализ и стиль Python.
  - `pytest -q` - модульные и интеграционные тесты пайплайна, LLM-роутера, `LetterGuard`, `learner`, SQLite-миграций, API и сканера приватности (запрет утечки секретов и персональных данных).
  - `cd frontend && npm run build` - проверка строгой типизации TypeScript и сборки SPA-бандла.
