"""Нормализация текстов, fuzzy-дедупликация, парсинг зарплат, дат и контактов."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from bs4 import BeautifulSoup
from rapidfuzz import fuzz

from job_radar.config_schema import DEFAULT_CURRENCY_RATES

# Юридические формы и шум в названиях компаний
_LEGAL_FORMS_RE = re.compile(
    r"\b(?:ооо|ао|пао|зао|оао|ип|тоо|чп|нко|фгуп|гк|группа компаний|llc|inc|ltd|corp|corporation|gmbh|limited)\b",
    re.IGNORECASE,
)

# Шумовые пометки локации/формата в заголовках вакансий
_TITLE_NOISE_RE = re.compile(
    r"\((?:удален\w*|удалён\w*|remote|гибрид\w*|hybrid|офис\w*|москва|спб|санкт-петербург|новосибирск|алматы|астана|рф|снг|мир|worldwide)\)",
    re.IGNORECASE,
)

# Заглушки вместо реального названия компании
_PLACEHOLDER_COMPANIES = {
    "",
    "не указана",
    "не указано",
    "см. работа.ру",
    "см. superjob",
    "см. описание",
    "unknown",
    "confidential",
}

_CURRENCY_ALIASES: dict[str, str] = {
    "₽": "RUB",
    "руб": "RUB",
    "руб.": "RUB",
    "р.": "RUB",
    "rub": "RUB",
    "rur": "RUB",
    "₸": "KZT",
    "тг": "KZT",
    "тг.": "KZT",
    "тенге": "KZT",
    "kzt": "KZT",
    "$": "USD",
    "usd": "USD",
    "€": "EUR",
    "eur": "EUR",
    "byn": "BYN",
    "uzs": "UZS",
}

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,10}\b")
_TG_HANDLE_RE = re.compile(r"(?<![A-Za-z0-9._%+-])@([A-Za-z][A-Za-z0-9_]{3,31})\b")
_TG_URL_RE = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z][A-Za-z0-9_]{3,31})(?![/\dA-Za-z_])", re.IGNORECASE)
_FORM_URL_RE = re.compile(r"(https?://(?:forms\.gle|docs\.google\.com/forms|forms\.yandex\.[a-z]+)/[^\s|<>\"]+)", re.IGNORECASE)
_TG_RESERVED = {"joinchat", "addstickers", "addlist", "share", "proxy", "socks", "iv", "s", "login", "contact"}

REMOTE_MARKERS = (
    "удален",
    "remote",
    "из дома",
    "из любой точки",
    "дистанцион",
    "work from home",
    "wfh",
)

KNOWN_OFFICE_CITIES = (
    "москва",
    "санкт-петербург",
    "петербург",
    "спб",
    "новосибирск",
    "екатеринбург",
    "казань",
    "нижний новгород",
    "краснодар",
    "самара",
    "ростов",
    "воронеж",
    "пермь",
    "уфа",
    "челябинск",
    "красноярск",
    "омск",
    "томск",
    "барнаул",
    "тюмень",
    "владивосток",
    "хабаровск",
    "сочи",
    "калининград",
    "минск",
    "алматы",
    "астана",
    "ташкент",
    "бишкек",
    "усть-каменогорск",
    "караганда",
    "шымкент",
)


@dataclass
class SalaryParsed:
    min_amount: int | None = None
    max_amount: int | None = None
    currency: str = ""
    min_rub: int | None = None
    max_rub: int | None = None
    display: str = "Не указана"


def normalize_text(text: str) -> str:
    """Приводит текст к нижнему регистру и заменяет 'ё' на 'е'."""
    return (text or "").lower().replace("ё", "е")


def clean_html(text: str, max_len: int = 3500) -> str:
    """Убирает HTML-теги и лишние пробелы из описания вакансии."""
    if not text:
        return ""
    soup = BeautifulSoup(text, "html.parser")
    cleaned = soup.get_text(separator=" ", strip=True)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_len]


def is_real_company(company: str) -> bool:
    """Проверяет, является ли название компании реальным, а не заглушкой источника."""
    low = normalize_text(company).strip()
    if low in _PLACEHOLDER_COMPANIES:
        return False
    if low.startswith("telegram @") or low.startswith("см."):
        return False
    return len(low) >= 2


def normalize_company(company: str) -> str:
    """Нормализует название компании для кросс-площадочной дедупликации."""
    if not is_real_company(company):
        return ""
    norm = normalize_text(company)
    norm = _LEGAL_FORMS_RE.sub(" ", norm)
    norm = re.sub(r"[^a-zа-я0-9]+", " ", norm).strip()
    return norm


def normalize_title(title: str) -> str:
    """Нормализует заголовок вакансии, убирая типовые пометки формата и города."""
    norm = normalize_text(title)
    norm = _TITLE_NOISE_RE.sub(" ", norm)
    norm = re.sub(r"[^a-zа-я0-9+#]+", " ", norm).strip()
    return norm


def make_fingerprint(title: str, company: str) -> str:
    """Создаёт стабильный SHA-256 отпечаток нормализованных (название + компания)."""
    n_title = normalize_title(title)
    n_comp = normalize_company(company)
    payload = f"{n_title}|{n_comp}" if n_comp else n_title
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def is_fuzzy_duplicate(
    title: str,
    company: str,
    existing_pairs: Sequence[tuple[str, str]],
    threshold: int = 88,
) -> bool:
    """Проверяет нечёткий дубль среди уже известных пар (norm_title, norm_company)."""
    if threshold <= 0 or not existing_pairs:
        return False
    n_title = normalize_title(title)
    n_comp = normalize_company(company)
    if not n_title or not n_comp:
        return False

    for ex_title, ex_comp in existing_pairs:
        if not ex_comp:
            continue
        # Сначала быстро отсеиваем по компании
        if n_comp != ex_comp and fuzz.token_set_ratio(n_comp, ex_comp) < 85:
            continue
        if n_title == ex_title or fuzz.token_set_ratio(n_title, ex_title) >= threshold:
            return True
    return False


def _detect_currency(text: str, hint: str = "") -> str:
    if hint:
        up = hint.strip().upper()
        if up in ("RUB", "RUR", "KZT", "USD", "EUR", "BYN", "UZS"):
            return "RUB" if up == "RUR" else up
    low = normalize_text(text)
    for token, code in _CURRENCY_ALIASES.items():
        if token in low:
            return code
    return "RUB"


def _parse_number_token(raw_num: str, suffix: str = "") -> int | None:
    cleaned = re.sub(r"[\s\u00a0,']", "", raw_num)
    if not cleaned:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    suf = normalize_text(suffix).strip()
    if suf in ("k", "к", "тыс", "тыс."):
        val *= 1000
    result = int(round(val))
    return result if result > 0 else None


def format_salary_display(s_from: int | None, s_to: int | None, currency: str) -> str:
    curr = currency or "RUB"
    if s_from and s_to:
        if s_from == s_to:
            return f"{s_from:,} {curr}".replace(",", " ")
        return f"{s_from:,}–{s_to:,} {curr}".replace(",", " ")
    if s_from:
        return f"от {s_from:,} {curr}".replace(",", " ")
    if s_to:
        return f"до {s_to:,} {curr}".replace(",", " ")
    return "Не указана"


def parse_salary_range(
    text: str = "",
    *,
    raw_from: int | float | None = None,
    raw_to: int | float | None = None,
    currency_hint: str = "",
    rates: dict[str, float] | None = None,
) -> SalaryParsed:
    """Извлекает структурированную вилку зарплаты и переводит в базовую валюту (RUB)."""
    rate_map = rates or DEFAULT_CURRENCY_RATES
    s_from = int(raw_from) if raw_from and int(raw_from) > 0 else None
    s_to = int(raw_to) if raw_to and int(raw_to) > 0 else None
    currency = ""

    if s_from or s_to:
        currency = _detect_currency(text, hint=currency_hint)
    elif text and normalize_text(text).strip() not in ("не указана", "см. описание", "см. пост", ""):
        currency = _detect_currency(text, hint=currency_hint)
        # Ищем диапазоны вида "120 000 - 180 000", "от 150k", "$3,000–$4,500"
        norm = text.replace("\u00a0", " ")
        num_matches = list(
            re.finditer(r"(\d{1,3}(?:[\s,]\d{3})+|\d{2,7})\s*(k|к|тыс\.?)?", norm, re.IGNORECASE)
        )
        nums: list[int] = []
        for m in num_matches:
            val = _parse_number_token(m.group(1), m.group(2) or "")
            if val is None:
                continue
            # Отсеиваем явно не зарплатные числа (годы вроде 2026 или "5 лет", если сумма < 300 для USD/EUR или < 10000 для RUB)
            min_plausible = 250 if currency in ("USD", "EUR") else 5000
            if val >= min_plausible:
                nums.append(val)
        low_txt = normalize_text(norm)
        if len(nums) >= 2:
            s_from, s_to = min(nums[0], nums[1]), max(nums[0], nums[1])
        elif len(nums) == 1:
            if "до " in low_txt or "up to" in low_txt:
                s_to = nums[0]
            else:
                s_from = nums[0]

    if not s_from and not s_to:
        return SalaryParsed(display=text.strip() or "Не указана")

    rate = float(rate_map.get(currency, 1.0))
    min_rub = int(round(s_from * rate)) if s_from else None
    max_rub = int(round(s_to * rate)) if s_to else None
    display = format_salary_display(s_from, s_to, currency)
    return SalaryParsed(
        min_amount=s_from,
        max_amount=s_to,
        currency=currency,
        min_rub=min_rub,
        max_rub=max_rub,
        display=display,
    )


def matches_min_salary(
    parsed: SalaryParsed,
    min_salary: int | None,
    salary_currency: str = "RUB",
    rates: dict[str, float] | None = None,
) -> bool:
    """Возвращает False, только если зарплата явно указана и её потолок ниже min_salary."""
    if not min_salary or min_salary <= 0:
        return True
    candidate_rub = parsed.max_rub or parsed.min_rub
    if candidate_rub is None:
        return True  # Вакансии без указанной вилки не отсеиваем
    rate_map = rates or DEFAULT_CURRENCY_RATES
    target_rate = float(rate_map.get(salary_currency.upper(), 1.0))
    threshold_rub = int(round(min_salary * target_rate))
    return candidate_rub >= threshold_rub


def extract_contacts(text: str, own_channel: str = "") -> list[str]:
    """Извлекает контакты (@username, t.me/..., email, Google/Yandex Forms) из текста любой вакансии."""
    if not text:
        return []
    own = own_channel.lstrip("@").lower()
    contacts: list[str] = []
    seen: set[str] = set()

    def _add(item: str) -> None:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            contacts.append(item)

    # 1. Сначала вырезаем email-адреса, чтобы домен почты (hr@company.ru) не стал фейковым @company
    emails = _EMAIL_RE.findall(text)
    text_no_emails = _EMAIL_RE.sub(" ", text)

    # 2. Прямые @username и ссылки t.me/username
    for handle in _TG_HANDLE_RE.findall(text_no_emails):
        low = handle.lower()
        if low == own or low.endswith("bot") or low in _TG_RESERVED:
            continue
        _add(f"@{handle}")

    for handle in _TG_URL_RE.findall(text_no_emails):
        low = handle.lower()
        if low == own or low.endswith("bot") or low in _TG_RESERVED:
            continue
        _add(f"@{handle}")

    # 3. Email-адреса
    for email in emails:
        low = email.lower()
        if low.endswith((".png", ".jpg", ".svg", ".webp")) or "noreply" in low or "example." in low:
            continue
        _add(email)

    # 4. Внешние формы отклика (Google Forms / Yandex Forms)
    for form_url in _FORM_URL_RE.findall(text):
        _add(form_url.rstrip(".,);"))

    return contacts[:4]


def is_wrong_city_office(
    location: str,
    title: str,
    description: str,
    *,
    allowed_office_cities: Sequence[str] = (),
    remote_only: bool = False,
) -> bool:
    """Универсальный гео-фильтр: отсекает вакансии с офисом в неподходящем городе без удалёнки.

    Срабатывает только если задан `remote_only=True` или указан список `allowed_office_cities`.
    """
    if not remote_only and not allowed_office_cities:
        return False

    loc_norm = normalize_text(location)
    full_norm = normalize_text(f"{location} {title} {description}")

    # Удалёнка подходит из любого города и страны
    if any(m in full_norm for m in REMOTE_MARKERS):
        return False

    # Если разрешён офис/гибрид в одном из указанных пользователем городов — подходит
    allowed_norm = [normalize_text(c).strip() for c in allowed_office_cities if c and c.strip()]
    if allowed_norm and any(city in full_norm for city in allowed_norm):
        return False

    has_enough_context = (
        len(description or "") >= 250
        or "офис" in full_norm
        or "на месте работодателя" in full_norm
        or "on-site" in full_norm
        or "onsite" in full_norm
    )
    if not has_enough_context:
        return False

    if remote_only:
        return True

    # Если указан чужой город в локации (не из allowed_office_cities) и нет удалёнки
    return any(city in loc_norm for city in KNOWN_OFFICE_CITIES)


def parse_published_at(raw: str) -> datetime | None:
    """Унифицированно парсит дату публикации в timezone-aware datetime (UTC)."""
    s = (raw or "").strip()
    if not s:
        return None
    # ISO 8601 (включая +0300 без двоеточия и суффикс Z)
    iso = s.replace("Z", "+00:00")
    iso = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", iso)
    try:
        dt = datetime.fromisoformat(iso)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass

    # RFC 2822 (RSS pubDate)
    try:
        dt = parsedate_to_datetime(s)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        pass

    # Простые форматы DD.MM.YYYY / YYYY-MM-DD
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d.%m.%Y %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def is_too_old(published_at: str, max_age_days: int, now: datetime | None = None) -> bool:
    """Проверяет, старше ли вакансия допустимого возраста max_age_days."""
    if max_age_days <= 0 or not published_at:
        return False
    dt = parse_published_at(published_at)
    if dt is None:
        return False
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    return (ref - dt) > timedelta(days=max_age_days)


def compile_keyword_patterns(keywords: Sequence[str]) -> tuple[list[re.Pattern[str]], list[str]]:
    """Компилирует быстрые шаблоны: короткие слова (<=3) по границам, корни (4+) как подстроки."""
    word_patterns: list[re.Pattern[str]] = []
    substrings: list[str] = []
    seen: set[str] = set()

    for raw in keywords:
        kw = normalize_text(raw).strip()
        if len(kw) < 2 or kw in seen:
            continue
        seen.add(kw)
        if len(kw) <= 3 and " " not in kw:
            word_patterns.append(re.compile(rf"(?<![a-zа-я0-9]){re.escape(kw)}(?![a-zа-я0-9])"))
        else:
            substrings.append(kw)
    return word_patterns, substrings


def matches_keywords(text: str, compiled: tuple[list[re.Pattern[str]], list[str]]) -> bool:
    """Проверяет совпадение текста со скомпилированными ключевыми словами."""
    word_patterns, substrings = compiled
    if not word_patterns and not substrings:
        return True
    norm = normalize_text(text)
    if any(sub in norm for sub in substrings):
        return True
    return any(pat.search(norm) for pat in word_patterns)


def has_stop_word(text: str, stop_words: Sequence[str]) -> bool:
    """Проверяет наличие стоп-слова в тексте (заголовок или описание)."""
    if not text or not stop_words:
        return False
    low = f" {normalize_text(text)} "
    for word in stop_words:
        norm_w = normalize_text(word)
        if norm_w and norm_w in low:
            return True
    return False


def is_blacklisted_company(company: str, blacklist: Sequence[str]) -> bool:
    """Проверяет попадание компании в чёрный список (с учётом нормализации юрлиц)."""
    if not blacklist or not is_real_company(company):
        return False
    norm_comp = normalize_company(company)
    raw_low = normalize_text(company)
    for item in blacklist:
        b_norm = normalize_company(item) or normalize_text(item).strip()
        if b_norm and (b_norm in norm_comp or b_norm in raw_low):
            return True
    return False


def interleave_groups(groups: Sequence[Sequence[Any]]) -> list[Any]:
    """Равномерно чередует элементы из разных групп (round-robin)."""
    result: list[Any] = []
    if not groups:
        return result
    max_len = max((len(g) for g in groups), default=0)
    for idx in range(max_len):
        for group in groups:
            if idx < len(group):
                result.append(group[idx])
    return result
