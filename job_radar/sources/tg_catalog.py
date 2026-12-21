"""Каталог публичных Telegram-каналов с вакансиями по профессиям, живая проверка t.me/s/ и умный подбор."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from job_radar.config_schema import ProfileConfig
from job_radar.http_client import HttpClient
from job_radar.llm.copilot import _extract_forbidden_domains
from job_radar.llm.router import LLMRouter
from job_radar.normalization import is_too_old

logger = logging.getLogger(__name__)

_USERNAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{3,31}$")
_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Встроенный каталог реальных публичных RU/CIS/Remote Telegram-каналов с вакансиями по доменам
TELEGRAM_CHANNEL_CATALOG: dict[str, dict[str, Any]] = {
    "python_backend": {
        "label": "Python и Backend-разработка",
        "keywords": (
            "python", "питон", "django", "fastapi", "flask", "backend", "бэкенд",
            "разработчик", "скрипт", "парсинг", "парсер", "telegram-бот", "телеграм бот",
            "aiogram", "selenium", "playwright", "beautifulsoup", "pyinstaller", "pandas",
            "sqlalchemy", "postgresql", "golang", "node.js", "php", "java",
        ),
        "channels": [
            "job_python",
            "python_jobs",
            "pyjob",
            "bot_jobs",
            "backend_jobs",
            "ru_python_jobs",
            "python_job_interview",
            "forpython",
        ],
    },
    "ai_ml_automation": {
        "label": "AI / ML / LLM и автоматизация",
        "keywords": (
            "ai", "ии", "llm", "ml", "machine learning", "data science", "нейросет",
            "автоматиз", "automation", "ai-агент", "ai агент", "n8n", "make.com", "zapier",
            "openai", "gpt", "claude", "gemini", "cursor", "промт", "prompt", "rpa",
            "ui.vision", "чат-бот", "чат бот", "бот", "парсинг", "openpyxl", "excel",
        ),
        "channels": [
            "ai_jobs",
            "ml_jobs",
            "datajob",
            "bot_jobs",
            "job_python",
            "for_ds",
            "nocode_jobs",
            "ai_vacancies",
        ],
    },
    "frontend_mobile": {
        "label": "Frontend, Web и Mobile-разработка",
        "keywords": (
            "frontend", "фронтенд", "javascript", "typescript", "react", "vue", "angular",
            "next.js", "verstka", "верстка", "верстальщик", "html", "css", "ios", "swift",
            "android", "kotlin", "flutter", "mobile", "мобильн", "fullstack", "фуллстек",
        ),
        "channels": [
            "frontend_jobs",
            "js_jobs",
            "react_jobs",
            "mobile_jobs",
            "ios_jobs",
            "android_jobs",
            "web_jobs",
            "remoteit",
        ],
    },
    "qa_devops": {
        "label": "QA, тестирование, DevOps и системное администрирование",
        "keywords": (
            "qa", "тестиров", "автотест", "sdet", "devops", "sre", "сисадмин",
            "системный администратор", "инфраструктур", "linux", "kubernetes", "docker",
            "terraform", "ansible", "ci/cd", "сетевой инженер", "информационная безопасность",
            "инфобез", "soc", "pentest",
        ),
        "channels": [
            "qa_jobs",
            "devops_jobs",
            "sre_jobs",
            "sysadmin_jobs",
            "qa_vacancies",
            "devops_vacancies",
            "it_vacancies",
            "remoteit",
        ],
    },
    "it_general_remote": {
        "label": "Общие IT и удалённые вакансии (RU/CIS)",
        "keywords": (
            "it", "ит", "разработка", "программист", "инженер", "удален", "remote",
            "аналитик данных", "data analyst", "системный аналитик", "бизнес-аналитик",
            "bi", "sql", "power bi", "tableau", "1с",
        ),
        "channels": [
            "remoteit",
            "remote_it",
            "careerspace",
            "normrabota",
            "finder_jobs",
            "remote_jobs_ru",
            "it_vacancies",
            "geekjobs",
        ],
    },
    "design_product": {
        "label": "Дизайн, UX/UI, видео и Product Management",
        "keywords": (
            "дизайн", "design", "ux", "ui", "figma", "графический", "веб-дизайн",
            "продуктовый дизайнер", "motion", "моушн", "3d", "иллюстратор", "видеомонтаж",
            "монтажер", "продакт", "product manager", "продукт-менеджер", "project manager",
            "проджект", "бренд-дизайн", "тильда", "tilda",
        ),
        "channels": [
            "designjobs",
            "designer_jobs",
            "ux_jobs",
            "product_jobs",
            "productjob",
            "careerspace",
            "normrabota",
            "finder_jobs",
        ],
    },
    "marketing_smm_content": {
        "label": "Маркетинг, SMM, контент, трафик и PR",
        "keywords": (
            "маркетинг", "маркетолог", "marketing", "smm", "смм", "таргет", "контекст",
            "директ", "seo", "сео", "копирайт", "редактор", "контент", "content",
            "pr", "пиар", "трафик", "performance", "crm-маркетинг", "email-маркетинг",
            "рилс", "сценарист", "бренд-менеджер", "арбитраж",
        ),
        "channels": [
            "marketing_jobs",
            "smm_jobs",
            "digital_jobs",
            "copywriter_jobs",
            "content_jobs",
            "target_jobs",
            "careerspace",
            "normrabota",
        ],
    },
    "finance_accounting": {
        "label": "Бухгалтерия, финансы, налоги и экономика",
        "keywords": (
            "бухгалтер", "бухгалтери", "главбух", "первичк", "налог", "налогооблож",
            "финанс", "финансовый", "экономист", "аудит", "аудитор", "казначей",
            "мсфо", "рсбу", "управленческий учет", "зарплата и кадры", "расчетчик",
            "1с бухгалтерия", "финдиректор", "финменеджер", "финаналитик", "банк",
        ),
        "channels": [
            "buh_jobs",
            "buhgalter_vacancies",
            "fin_jobs",
            "finance_jobs",
            "econ_jobs",
            "audit_jobs",
            "careerspace",
            "normrabota",
            "finder_jobs",
            "remote_jobs_ru",
        ],
    },
    "hr_admin_ops": {
        "label": "HR, рекрутинг, ассистенты и операционка",
        "keywords": (
            "hr", "рекрут", "подбор персонала", "кадровик", "кадровое делопроизводство",
            "ассистент", "помощник руководителя", "бизнес-ассистент", "офис-менеджер",
            "операционный менеджер", "администратор", "юрист", "юрисконсульт", "право",
            "логист", "закупк", "снабжен", "менеджер маркетплейс", "wildberries", "ozon",
        ),
        "channels": [
            "hr_jobs",
            "hr_vacancies",
            "recruiters_jobs",
            "assistant_jobs",
            "ops_jobs",
            "careerspace",
            "normrabota",
            "finder_jobs",
        ],
    },
    "sales_bizdev": {
        "label": "Продажи, B2B, Account и BizDev",
        "keywords": (
            "продаж", "sales", "сейлз", "bizdev", "биздев", "аккаунт-менеджер",
            "account manager", "менеджер по работе с клиентами", "b2b", "коммерческий",
            "лидогенерац", "sdr", "bdr", "пресейл", "presale", "customer success",
        ),
        "channels": [
            "sales_jobs",
            "bizdev_jobs",
            "b2b_sales_jobs",
            "account_jobs",
            "careerspace",
            "normrabota",
            "finder_jobs",
        ],
    },
    "global_remote_en": {
        "label": "Международная удалёнка (EN / Worldwide)",
        "keywords": (
            "english", "worldwide", "global", "international", "europe", "usa",
            "usd", "eur", "remote worldwide", "software engineer", "full stack",
            "data engineer", "ai engineer", "web3", "crypto", "startup",
        ),
        "channels": [
            "remote_jobs_en",
            "worldwide_remote",
            "web3_jobs",
            "remotive_jobs",
            "remoteok_jobs",
            "devjobs_en",
            "tech_remote_jobs",
            "remoteit",
        ],
    },
}

_IT_CATEGORIES = frozenset({"python_backend", "ai_ml_automation", "frontend_mobile", "qa_devops"})
_GENERAL_FALLBACK_CHANNELS = ("careerspace", "normrabota", "finder_jobs", "remote_jobs_ru")


class _LLMChannelPlan(BaseModel):
    categories: list[str] = Field(default_factory=list)
    extra_channels: list[str] = Field(default_factory=list)


def normalize_channel_username(raw: str) -> str:
    """Извлекает чистый username публичного Telegram-канала без @ и URL-обвязки."""
    val = str(raw or "").strip()
    if not val:
        return ""
    val = re.sub(r"^https?://(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?", "", val, flags=re.IGNORECASE)
    val = val.lstrip("@").strip()
    val = val.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].strip()
    if not _USERNAME_RE.match(val):
        return ""
    return val.lower()


def _dedup_usernames(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        clean = normalize_channel_username(raw)
        if not clean or clean in seen:
            continue
        seen.add(clean)
        out.append(clean)
    return out


def _profile_to_parts(profile: ProfileConfig | dict[str, Any]) -> dict[str, Any]:
    """Извлекает унифицированные поля профиля из ProfileConfig или словаря формы."""
    if isinstance(profile, ProfileConfig):
        return {
            "name": profile.name,
            "language": profile.language,
            "bio": profile.bio,
            "custom_instructions": profile.custom_instructions,
            "must_have": list(profile.must_have),
            "nice_to_have": list(profile.nice_to_have),
            "queries": list(profile.search.queries),
            "fulltext_queries": list(profile.search.fulltext_queries),
            "tg_keywords": list(profile.search.tg_keywords),
            "salary_currency": profile.search.salary_currency,
            "remote_only": profile.search.remote_only,
        }

    def _as_list(val: Any) -> list[str]:
        if isinstance(val, list):
            return [str(x).strip() for x in val if str(x).strip()]
        if isinstance(val, str):
            return [x.strip() for x in val.replace("\n", ",").split(",") if x.strip()]
        return []

    search = profile.get("search") if isinstance(profile.get("search"), dict) else {}
    return {
        "name": str(profile.get("name") or profile.get("profile_name") or "").strip(),
        "language": str(profile.get("language") or "ru").strip().lower(),
        "bio": str(profile.get("bio") or profile.get("about") or "").strip(),
        "custom_instructions": str(profile.get("custom_instructions") or "").strip(),
        "must_have": _as_list(profile.get("must_have")),
        "nice_to_have": _as_list(profile.get("nice_to_have")),
        "queries": _as_list(search.get("queries") if search else profile.get("queries")),
        "fulltext_queries": _as_list(
            search.get("fulltext_queries") if search else profile.get("fulltext_queries")
        ),
        "tg_keywords": _as_list(search.get("tg_keywords") if search else profile.get("tg_keywords")),
        "salary_currency": str(
            (search.get("salary_currency") if search else profile.get("salary_currency")) or "RUB"
        ).upper(),
        "remote_only": bool(search.get("remote_only") if search else profile.get("remote_only", True)),
    }


def _match_keyword(kw: str, text_norm: str) -> bool:
    kw_norm = kw.lower().replace("ё", "е").strip()
    if not kw_norm or not text_norm:
        return False
    escaped = re.escape(kw_norm)
    is_latin = bool(re.fullmatch(r"[a-z0-9.+/_ -]+", kw_norm))
    if is_latin and len(kw_norm) <= 4:
        return bool(re.search(rf"(?<![a-zа-я0-9]){escaped}(?![a-zа-я0-9])", text_norm))
    return bool(re.search(rf"(?<![a-zа-я0-9]){escaped}", text_norm))


def _score_categories_for_profile(parts: dict[str, Any]) -> list[tuple[str, int]]:
    """Детерминированно оценивает релевантность категорий каталога под профиль."""
    primary_blob = " ".join(
        [parts["name"], *parts["queries"], *parts["must_have"]]
    ).lower().replace("ё", "е")
    secondary_blob = " ".join(
        [parts["bio"], *parts["fulltext_queries"], *parts["tg_keywords"], *parts["nice_to_have"]]
    ).lower().replace("ё", "е")

    forbidden_domains = _extract_forbidden_domains(parts.get("custom_instructions") or "")
    scores: dict[str, int] = {}

    for cat_key, spec in TELEGRAM_CHANNEL_CATALOG.items():
        if cat_key == "sales_bizdev" and "sales" in forbidden_domains:
            continue
        score = 0
        for kw in spec["keywords"]:
            if _match_keyword(kw, primary_blob):
                score += 4
            elif _match_keyword(kw, secondary_blob):
                score += 2
        if cat_key == "global_remote_en":
            if parts["language"].startswith("en"):
                score += 8
            if parts["salary_currency"] in ("USD", "EUR"):
                score += 4
        if score > 0:
            scores[cat_key] = score

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    return ranked


def _parse_channel_preview(username: str, html_text: str, recent_days: int = 60) -> dict[str, Any] | None:
    """Разбирает страницу t.me/s/<username>; возвращает dict для живого канала с постами, иначе None."""
    if not html_text:
        return None
    soup = BeautifulSoup(html_text, "html.parser")
    messages = soup.select(".tgme_widget_message")
    if not messages:
        return None

    title_el = soup.select_one(".tgme_channel_info_header_title")
    title = title_el.get_text(" ", strip=True) if title_el else ""
    if not title:
        og_title = soup.select_one('meta[property="og:title"]')
        if og_title and og_title.get("content"):
            title = str(og_title["content"]).strip()
    if not title:
        title = f"@{username}"

    last_dt = ""
    has_recent = False
    for msg in reversed(messages):
        time_el = msg.select_one("time")
        if time_el and time_el.get("datetime"):
            dt_val = str(time_el.get("datetime") or "").strip()
            if dt_val:
                if not last_dt:
                    last_dt = dt_val
                if not is_too_old(dt_val, recent_days):
                    has_recent = True
                    break

    return {
        "username": username,
        "title": title[:120],
        "has_recent_posts": has_recent,
        "posts_count": len(messages),
        "last_post_at": last_dt,
    }


def _fetch_preview_html(
    username: str,
    http_client: Any,
    timeout: int,
) -> tuple[int, str]:
    url = f"https://t.me/s/{username}"
    headers = {
        "User-Agent": _DEFAULT_UA,
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    if isinstance(http_client, HttpClient):
        resp = http_client.get(url, browser=True, timeout=timeout, respect_rate_limit=False)
        return int(getattr(resp, "status_code", 0)), str(getattr(resp, "text", "") or "")
    if http_client is not None:
        if callable(http_client) and not hasattr(http_client, "get"):
            resp = http_client(url)
        else:
            try:
                resp = http_client.get(url, timeout=timeout, headers=headers)
            except TypeError:
                try:
                    resp = http_client.get(url, timeout=timeout)
                except TypeError:
                    resp = http_client.get(url)
        return int(getattr(resp, "status_code", 0)), str(getattr(resp, "text", "") or "")

    resp = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
    return int(resp.status_code), str(resp.text or "")


def verify_telegram_channels(
    usernames: list[str],
    http_client: Any = None,
    max_workers: int = 6,
    *,
    timeout: int = 5,
    recent_days: int = 60,
    progress_cb: Callable[[int, int, str, bool], None] | None = None,
) -> list[dict[str, Any]]:
    """Параллельно проверяет публичные каналы через t.me/s/<username> и возвращает только живые."""
    clean_names = _dedup_usernames(usernames)
    if not clean_names:
        return []

    total = len(clean_names)
    checked = 0
    results_by_name: dict[str, dict[str, Any]] = {}

    def _check_one(uname: str) -> tuple[str, dict[str, Any] | None]:
        try:
            status_code, html_text = _fetch_preview_html(uname, http_client, timeout=timeout)
            if status_code != 200:
                return uname, None
            return uname, _parse_channel_preview(uname, html_text, recent_days=recent_days)
        except Exception as exc:
            logger.debug("Telegram verify @%s не прошёл: %s", uname, exc)
            return uname, None

    workers = max(1, min(int(max_workers or 6), total))
    if workers == 1:
        for uname in clean_names:
            name, info = _check_one(uname)
            checked += 1
            if info is not None:
                results_by_name[name] = info
            if progress_cb is not None:
                try:
                    progress_cb(checked, total, name, info is not None)
                except Exception:
                    pass
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_check_one, uname): uname for uname in clean_names}
            for fut in as_completed(futures):
                name, info = fut.result()
                checked += 1
                if info is not None:
                    results_by_name[name] = info
                if progress_cb is not None:
                    try:
                        progress_cb(checked, total, name, info is not None)
                    except Exception:
                        pass

    # Сохраняем приоритет свежести постов, а внутри — исходный порядок кандидатов
    live_ordered = [results_by_name[u] for u in clean_names if u in results_by_name]
    live_ordered.sort(key=lambda item: (0 if item.get("has_recent_posts") else 1))
    return live_ordered


def _ask_llm_for_channels(
    router: LLMRouter,
    parts: dict[str, Any],
    *,
    existing_channels: list[str],
    expand: bool,
) -> tuple[list[str], list[str]]:
    """Запрашивает у LLM подходящие категории каталога и точечные публичные Telegram-каналы под профессию."""
    if not router or not router.is_available:
        return [], []

    catalog_desc = "\n".join(
        f"- {cat_key}: {spec['label']}"
        for cat_key, spec in TELEGRAM_CHANNEL_CATALOG.items()
    )
    existing_str = ", ".join(existing_channels) if existing_channels else "(нет)"

    if expand:
        mode_instruction = (
            "Задача: РАСШИРИТЬ поиск новыми публичными Telegram-каналами с вакансиями по этой профессии и смежным ролям.\n"
            f"Уже добавленные каналы (ИХ НЕ ПОВТОРЯТЬ): {existing_str}\n"
            "Выбери 1-3 подходящие/смежные категории из каталога и предложи 6-12 РЕАЛЬНО существующих "
            "открытых Telegram-каналов с вакансиями (только username без @ и ссылок), которых НЕТ в списке уже добавленных."
        )
    else:
        mode_instruction = (
            "Задача: подобрать оптимальные категории каталога и точные публичные Telegram-каналы с вакансиями "
            "строго под профессию кандидата (будь то IT, бухгалтерия, финансы, маркетинг, дизайн, HR, продажи и т.д.).\n"
            "Выбери 1-3 наиболее точные категории из списка выше и при необходимости добавь 3-6 реальных публичных "
            "Telegram-каналов с вакансиями по этой нише (только username без @)."
        )

    system_prompt = (
        "Ты — эксперт по рынку труда и Telegram-каналам с вакансиями (RU / СНГ / Remote).\n"
        f"{mode_instruction}\n"
        "НЕ выдумывай несуществующие username; указывай только известные публичные каналы с вакансиями.\n"
        "Учитывай ограничения из custom_instructions (не предлагай каналы запрещённых сфер).\n"
        'Верни СТРОГО JSON: {"categories": ["cat_key1", ...], "extra_channels": ["username1", ...]}'
    )
    user_prompt = (
        f"ПРОФИЛЬ КАНДИДАТА:\n"
        f"Название трека: {parts['name'] or '(не указано)'}\n"
        f"Язык: {parts['language']}\n"
        f"О себе: {parts['bio'][:1200] or '(пусто)'}\n"
        f"Поисковые запросы: {', '.join(parts['queries'][:10]) or '(пусто)'}\n"
        f"Ключевые навыки/маркеры: {', '.join((parts['fulltext_queries'] + parts['must_have'])[:12]) or '(пусто)'}\n"
        f"Ограничения (custom_instructions): {parts['custom_instructions'][:500] or '(нет)'}\n\n"
        f"ДОСТУПНЫЕ КАТЕГОРИИ КАТАЛОГА:\n{catalog_desc}"
    )

    try:
        parsed, _ = router.complete_structured(system_prompt, user_prompt, _LLMChannelPlan)
    except Exception as exc:
        logger.warning("LLM-подбор Telegram-каналов не удался, используем встроенный каталог: %s", exc)
        return [], []

    valid_cats = [c.strip() for c in parsed.categories if c.strip() in TELEGRAM_CHANNEL_CATALOG]
    extra = _dedup_usernames(parsed.extra_channels)
    return valid_cats, extra


def discover_channels_for_profile(
    profile: ProfileConfig | dict[str, Any],
    router: LLMRouter | None = None,
    existing_channels: list[str] | None = None,
    expand: bool = False,
    verify: bool = True,
    *,
    http_client: Any = None,
    max_channels: int = 10,
    max_workers: int = 6,
    progress_cb: Callable[[int, int, str, bool], None] | None = None,
) -> dict[str, Any]:
    """Подбирает или расширяет список живых публичных Telegram-каналов под любую профессию."""
    parts = _profile_to_parts(profile)
    existing_clean = _dedup_usernames(list(existing_channels or []))
    existing_set = set(existing_clean)

    # 1. Детерминированный скоринг категорий по профилю
    ranked_det = _score_categories_for_profile(parts)
    det_cats = [cat for cat, _ in ranked_det[:3]]

    # 2. LLM-уточнение категорий и нишевых каналов (если router доступен)
    llm_cats: list[str] = []
    llm_extra: list[str] = []
    if router is not None and router.is_available:
        llm_cats, llm_extra = _ask_llm_for_channels(
            router,
            parts,
            existing_channels=existing_clean,
            expand=expand,
        )

    # Объединяем категории: приоритет у совпавших с профилем + уточнение LLM
    forbidden_domains = _extract_forbidden_domains(parts.get("custom_instructions") or "")
    chosen_cats: list[str] = []
    for cat in (*llm_cats, *det_cats):
        if cat == "sales_bizdev" and "sales" in forbidden_domains:
            continue
        if cat in TELEGRAM_CHANNEL_CATALOG and cat not in chosen_cats:
            chosen_cats.append(cat)
        if len(chosen_cats) >= 3:
            break

    # Для IT-профилей можно мягко добрать it_general_remote третьей категорией; для не-IT — не мешаем IT-каналы
    if chosen_cats and any(c in _IT_CATEGORIES for c in chosen_cats):
        if "it_general_remote" not in chosen_cats and len(chosen_cats) < 3:
            chosen_cats.append("it_general_remote")

    # 3. Собираем кандидатов: сначала нишевые предложения LLM и топовые каналы выбранных категорий
    candidates_raw: list[str] = []
    if expand:
        # При расширении в первую очередь пробуем свежие идеи LLM, затем остаток выбранных категорий
        candidates_raw.extend(llm_extra)
        for cat in chosen_cats:
            candidates_raw.extend(TELEGRAM_CHANNEL_CATALOG[cat]["channels"])
        # Если в профиле мало категорий, добавим общие каналы удалёнки как резерв
        candidates_raw.extend(_GENERAL_FALLBACK_CHANNELS)
    else:
        for cat in chosen_cats:
            candidates_raw.extend(TELEGRAM_CHANNEL_CATALOG[cat]["channels"])
        candidates_raw.extend(llm_extra)
        if not candidates_raw:
            candidates_raw.extend(_GENERAL_FALLBACK_CHANNELS)

    candidates = _dedup_usernames(candidates_raw)
    if expand:
        candidates = [c for c in candidates if c not in existing_set]

    # Ограничиваем пул кандидатов для быстрой живой проверки
    max_probe = max(max_channels * 2 + 6, 20)
    candidates = candidates[:max_probe]

    # 4. Живая проверка через t.me/s/<username>
    if verify:
        verified_live = verify_telegram_channels(
            candidates,
            http_client=http_client,
            max_workers=max_workers,
            progress_cb=progress_cb,
        )
        live_names = [item["username"] for item in verified_live]
        live_set = set(live_names)
        rejected = [c for c in candidates if c not in live_set]
        selected_verified = verified_live[:max_channels]
        selected_names = [item["username"] for item in selected_verified]
    else:
        selected_names = candidates[:max_channels]
        selected_verified = [
            {
                "username": u,
                "title": f"@{u}",
                "has_recent_posts": None,
                "posts_count": 0,
                "last_post_at": "",
            }
            for u in selected_names
        ]
        rejected = []

    if expand:
        all_channels = _dedup_usernames([*existing_clean, *selected_names])
        added_count = len([c for c in selected_names if c not in existing_set])
    else:
        all_channels = list(selected_names)
        added_count = len(selected_names)

    return {
        "mode": "expand" if expand else "match",
        "channels": selected_names,
        "all_channels": all_channels,
        "verified": selected_verified,
        "rejected": rejected,
        "categories": chosen_cats,
        "checked_count": len(candidates),
        "rejected_count": len(rejected),
        "added_count": added_count,
    }
