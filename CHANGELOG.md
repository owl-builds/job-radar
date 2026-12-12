# Changelog

История изменений форка **Universal AI Job Radar** (на базе `nemnogoyounosti/job-radar`).

## [2.1.1] — 2026-12-12

### Исправлено и улучшено
- **Актуальная модель Gemini по умолчанию (`gemini-3.5-flash-lite`):** заменена закрытая для новых аккаунтов `gemini-2.5-flash-lite` и обновлена цепочка fallback (`gemini-3.5-flash-lite → gemini-3.5-flash → gemini-2.5-flash → gemini-2.5-flash-lite`).
- **Мгновенный fallback при `404 NOT_FOUND`:** `LLMRouter` больше не тратит 3 повторные попытки на недоступную модель, а сразу переключается на следующую.
- **Умный мастер `--setup`:** модель Gemini подставляется автоматически, `TELEGRAM_CHAT_ID` определяется сам через Telegram API (`getMe` + `getUpdates` + тестовое сообщение), часовой пояс (`TZ_OFFSET_HOURS`) определяется автоматически по ПК, добавлены готовые пресеты для OpenRouter / DeepSeek / Groq / Ollama.

---

## [2.1.0] — 2026-12-12

Фокус на простоту, скорость и 100% работу в бесплатном GitHub Actions 24/7 (без лишнего VPS-груза) + интеграция лучших поисковых находок из обновлённого `nemnogoyounosti/job-radar` в универсальном виде.

### Добавлено (в универсальном виде, без хардкода)
- **Интерактивный мастер подключения `python main.py --setup`:** за 1 минуту создаёт `.env`, `config.yaml` и личный профиль (включая автогенерацию из `.pdf`/`.md`/`.txt` резюме).
- **Двухрежимный поиск на HH / HH.kz / Zarplata (`fulltext_queries`):** `queries` ищутся в заголовке, а редкие маркеры (`Cursor`, `Claude`, `n8n`, `AI-assisted`) — по полному тексту описания; добавлено извлечение `workFormats` в SSR и HTML fallback в `hydrate()`.
- **Универсальный гео-фильтр `allowed_office_cities`:** отсекает офисные вакансии в чужих городах без удалёнки до траты квоты LLM (подходит для любого города пользователя, без хардкода).
- **Кэш отсеянных вакансий (`status='skipped'`):** отсечённые после Full-Text Hydration вакансии сохраняются в БД и не скачиваются повторно на каждом запуске, при этом не засоряют Excel/CSV.
- **Анти-фильтр чужих резюме в Telegram (`CANDIDATE_RESUME_MARKERS`):** отбрасывает посты соискателей (`#резюме`, `#ищуработу`, `открыт к предложениям`) до отправки в AI.
- **Быстрая общая лента Geekjob (`geekjob_pages=3`):** забирает до ~300 свежих IT-вакансий за 3 запроса и фильтрует локально по словарю корней; Getmatch фильтрует строго по `title + stack`.
- **Улучшенный `extract_contacts`:** вырезает email до поиска `@username` (устранён ложный `@domain` из почты) + извлекает ссылки на **Google Forms / Yandex Forms**.
- **Автоцепочка fallback-моделей Gemini:** при `provider=gemini` без явных `fallbacks` автоматически подключается резервная цепочка (`gemini-2.5-flash-lite → gemini-2.5-flash → gemini-2.0-flash`).
- **Живой хук в 1-м предложении** в системном промпте генерации сопроводительных писем.

### Удалено (упрощение под бесплатный GitHub Actions и локальный CLI)
- Убраны VPS-зависимые модули: FastAPI Web Dashboard (`job_radar/web/`), long-polling бот (`job_radar/bot.py`), `Dockerfile` / `docker-compose.yml` и лишние зависимости (`fastapi`, `uvicorn`, `python-multipart`, `httpx`).

---

## [2.0.0] — 2026-12-12

Базовая универсальная переработка форка: Pydantic v2 мульти-профили, автомиграция legacy `config.yaml` и `vacancies.db`, мульти-LLM роутер (Gemini + OpenAI-compatible), 2-фазный батч-скоринг, 11 плагинных источников (`hh_kz`, `remotive`, `remoteok`), Full-Text Hydration, `RapidFuzz` дедупликация, конвертер валют ЗП, SQLite WAL очереди, health-мониторинг парсеров, `radar-state` в GitHub Actions и автотесты `pytest`.
