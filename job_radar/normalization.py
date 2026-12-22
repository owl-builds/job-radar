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
_HASHTAG_TOKEN_RE = re.compile(r"(?<!\w)#[A-Za-zА-Яа-яЁё0-9_+-]+")
_URL_TOKEN_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_URL_ID_PATH_RE = re.compile(r"(?:/(?:vacancies|vacancy|jobs|job|posts|post)/\d+|\bid=\d+)", re.IGNORECASE)
_SALARY_CONTEXT_RE = re.compile(
    r"(?:"
    r"[₽€$₸]"
    r"|(?<![a-zа-я0-9])(?:rub|rur|usd|eur|kzt|byn|uzs|руб(?:\.|лей|ля)?|р\.|тенге|тг\.?|тыс\.?|зп|з/п|зарплат\w*|вилк\w*|оклад\w*|доход\w*)(?![a-zа-я0-9])"
    r"|\d\s*[kк](?![a-zа-я0-9])"
    r")",
    re.IGNORECASE,
)
_EXPLICIT_SALARY_RANGE_RE = re.compile(
    r"(\d{1,3}(?:[\s,]\d{3})+|\d{2,7})\s*(k|к|тыс\.?)?\s*[-–—]\s*[$€₽₸]?\s*(\d{1,3}(?:[\s,]\d{3})+|\d{2,7})\s*(k|к|тыс\.?)?",
    re.IGNORECASE,
)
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
    is_gross: bool | None = None
    display: str = "Не указана"


def normalize_text(text: str) -> str:
    """Приводит текст к нижнему регистру и заменяет 'ё' на 'е'."""
    return (text or "").lower().replace("ё", "е")


def clean_html(text: str, max_len: int = 20000, *, preserve_newlines: bool = False) -> str:
    """Убирает HTML-теги и лишние пробелы из описания вакансии (опционально сохраняя переносы строк)."""
    if not text:
        return ""
    soup = BeautifulSoup(text, "html.parser")
    if preserve_newlines:
        raw_lines = soup.get_text(separator="\n", strip=True).splitlines()
        lines = [re.sub(r"[ \t\xa0]+", " ", ln).strip() for ln in raw_lines]
        cleaned = "\n".join(ln for ln in lines if ln)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        return cleaned[:max_len]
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


def _detect_salary_gross(text: str, hint: bool | None = None) -> bool | None:
    """Определяет, указана ли зарплата до вычета налогов (True) или на руки (False)."""
    if isinstance(hint, bool):
        return hint
    low = normalize_text(text)
    if not low:
        return None
    if (
        "на руки" in low
        or "чистыми" in low
        or "после вычета" in low
        or re.search(r"\bnet\b", low)
    ):
        return False
    if (
        "до вычета" in low
        or "грязными" in low
        or re.search(r"\bgross\b", low)
    ):
        return True
    return None


def format_salary_display(
    s_from: int | None,
    s_to: int | None,
    currency: str,
    is_gross: bool | None = None,
) -> str:
    curr = currency or "RUB"
    if s_from and s_to:
        if s_from == s_to:
            base = f"{s_from:,} {curr}".replace(",", " ")
        else:
            base = f"{s_from:,}–{s_to:,} {curr}".replace(",", " ")
    elif s_from:
        base = f"от {s_from:,} {curr}".replace(",", " ")
    elif s_to:
        base = f"до {s_to:,} {curr}".replace(",", " ")
    else:
        return "Не указана"

    if is_gross is False:
        return f"{base} на руки"
    if is_gross is True:
        return f"{base} до вычета"
    return base


def parse_salary_range(
    text: str = "",
    *,
    raw_from: int | float | None = None,
    raw_to: int | float | None = None,
    currency_hint: str = "",
    gross_hint: bool | None = None,
    rates: dict[str, float] | None = None,
    require_salary_context: bool = False,
) -> SalaryParsed:
    """Извлекает структурированную вилку зарплаты и переводит в базовую валюту (RUB)."""
    rate_map = rates or DEFAULT_CURRENCY_RATES
    s_from = int(raw_from) if raw_from and int(raw_from) > 0 else None
    s_to = int(raw_to) if raw_to and int(raw_to) > 0 else None
    currency = ""
    # Всегда вырезаем URL, ID-пути и кликбейтные хештеги (#100k, https://.../vacancies/1000170621)
    sanitized = _URL_TOKEN_RE.sub(" ", text or "")
    sanitized = _URL_ID_PATH_RE.sub(" ", sanitized)
    sanitized = _HASHTAG_TOKEN_RE.sub(" ", sanitized)
    clean_lines = [re.sub(r"[ \t\u00a0]{2,}", " ", ln.replace("\u00a0", " ")).strip() for ln in sanitized.splitlines()]
    clean_text = "\n".join(ln for ln in clean_lines if ln).strip()
    is_gross = _detect_salary_gross(clean_text, hint=gross_hint)

    def _extract_from_segment(segment: str, *, check_local_ctx: bool) -> tuple[int | None, int | None, str]:
        seg_curr = _detect_currency(segment, hint=currency_hint)
        min_plausible = 250 if seg_curr in ("USD", "EUR") else 5000
        # 1. Сначала явный дефисный диапазон "X - Y"
        for rm in _EXPLICIT_SALARY_RANGE_RE.finditer(segment):
            if check_local_ctx:
                win = segment[max(0, rm.start() - 32) : min(len(segment), rm.end() + 28)]
                if not _SALARY_CONTEXT_RE.search(win):
                    continue
            suf1 = rm.group(2) or ""
            suf2 = rm.group(4) or ""
            if not suf1 and suf2 and len(re.sub(r"\D", "", rm.group(1))) <= 3:
                suf1 = suf2
            v1 = _parse_number_token(rm.group(1), suf1)
            v2 = _parse_number_token(rm.group(3), suf2)
            if v1 is not None and v2 is not None and v1 >= min_plausible and v2 >= min_plausible:
                return min(v1, v2), max(v1, v2), seg_curr

        # 2. Одиночные числа или пара чисел в сегменте
        num_matches = list(
            re.finditer(r"(\d{1,3}(?:[\s,]\d{3})+|\d{2,7})\s*(k|к|тыс\.?)?", segment, re.IGNORECASE)
        )
        nums: list[int] = []
        for m in num_matches:
            if check_local_ctx:
                win = segment[max(0, m.start() - 32) : min(len(segment), m.end() + 24)]
                if not _SALARY_CONTEXT_RE.search(win):
                    continue
            val = _parse_number_token(m.group(1), m.group(2) or "")
            if val is not None and val >= min_plausible:
                nums.append(val)
        low_txt = normalize_text(segment)
        if len(nums) >= 2:
            return min(nums[0], nums[1]), max(nums[0], nums[1]), seg_curr
        if len(nums) == 1:
            if "до " in low_txt or "up to" in low_txt:
                return None, nums[0], seg_curr
            return nums[0], None, seg_curr
        return None, None, ""

    if s_from or s_to:
        currency = _detect_currency(clean_text or text, hint=currency_hint)
    elif clean_text and normalize_text(clean_text).strip() not in ("не указана", "см. описание", "см. пост", ""):
        if require_salary_context:
            for line in clean_lines:
                if not line or not _SALARY_CONTEXT_RE.search(line):
                    continue
                f_val, t_val, curr_val = _extract_from_segment(line, check_local_ctx=True)
                if f_val or t_val:
                    s_from, s_to, currency = f_val, t_val, curr_val
                    is_gross = _detect_salary_gross(line, hint=gross_hint)
                    break
        else:
            flat = re.sub(r"\s+", " ", clean_text).strip()
            s_from, s_to, currency = _extract_from_segment(flat, check_local_ctx=False)

    if not s_from and not s_to:
        fallback_disp = "Не указана" if require_salary_context else (clean_text.strip() or "Не указана")
        return SalaryParsed(is_gross=is_gross, display=fallback_disp)

    rate = float(rate_map.get(currency, 1.0))
    min_rub = int(round(s_from * rate)) if s_from else None
    max_rub = int(round(s_to * rate)) if s_to else None
    display = format_salary_display(s_from, s_to, currency, is_gross=is_gross)
    return SalaryParsed(
        min_amount=s_from,
        max_amount=s_to,
        currency=currency,
        min_rub=min_rub,
        max_rub=max_rub,
        is_gross=is_gross,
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


def _build_stop_word_regex(raw_word: str) -> re.Pattern[str] | None:
    """Строит regex для проверки стоп-слова строго по границам целых слов (кириллица + латиница)."""
    norm_w = normalize_text(raw_word).strip()
    if not norm_w:
        return None

    # Спецкейс для 1С / 1C (латинская и кириллическая 'с' взаимозаменяемы, но строго отдельным токеном)
    if norm_w in ("1с", "1c"):
        return re.compile(r"(?<![a-zа-я0-9])1[сc](?![a-zа-я0-9])")

    # Разбиваем составные стоп-фразы по пробелам/дефисам (напр. "колл-центр", "head of")
    tokens = [tok for tok in re.split(r"[\s\-]+", norm_w) if tok]
    if not tokens:
        return None

    escaped_parts: list[str] = []
    for tok in tokens:
        if tok in ("1с", "1c"):
            escaped_parts.append("1[сc]")
        else:
            escaped_parts.append(re.escape(tok))

    body = r"[\s\-]+".join(escaped_parts)
    first_ch = tokens[0][0]
    last_ch = tokens[-1][-1]

    left_bound = r"(?<![a-zа-я0-9])" if re.match(r"[a-zа-я0-9]", first_ch) else ""
    if re.match(r"[a-zа-я0-9]", last_ch):
        right_bound = r"(?![a-zа-я0-9])"
    elif last_ch in ("+", "#"):
        # Для C++ / C# не срабатываем на C+++, но разрешаем C++20, C++/Qt, (C++)
        right_bound = rf"(?!\{last_ch})"
    else:
        right_bound = ""

    return re.compile(f"{left_bound}{body}{right_bound}")


_STOP_WORD_REGEX_CACHE: dict[str, re.Pattern[str] | None] = {}


def _get_stop_word_regex(word: str) -> re.Pattern[str] | None:
    if word not in _STOP_WORD_REGEX_CACHE:
        if len(_STOP_WORD_REGEX_CACHE) > 4096:
            _STOP_WORD_REGEX_CACHE.clear()
        _STOP_WORD_REGEX_CACHE[word] = _build_stop_word_regex(word)
    return _STOP_WORD_REGEX_CACHE[word]


def has_stop_word(text: str, stop_words: Sequence[str]) -> bool:
    """Проверяет наличие стоп-слова в тексте строго по границам целых слов (не режет подстроки callback/leader)."""
    if not text or not stop_words:
        return False
    norm_txt = normalize_text(text)
    if not norm_txt.strip():
        return False
    for word in stop_words:
        if not word:
            continue
        pat = _get_stop_word_regex(word)
        if pat is not None and pat.search(norm_txt):
            return True
    return False


def is_blacklisted_company(
    company: str,
    blacklist: Sequence[str],
    *,
    title: str = "",
) -> bool:
    """Регистронезависимо проверяет попадание компании (и заголовка вакансии) в чёрный список по подстроке."""
    if not blacklist:
        return False
    comp_real = is_real_company(company)
    norm_comp = normalize_company(company) if comp_real else ""
    raw_comp_low = normalize_text(company) if comp_real else ""
    raw_title_low = normalize_text(title)
    norm_title = normalize_title(title) if title else ""
    for item in blacklist:
        raw_item = normalize_text(item).strip()
        if not raw_item:
            continue
        b_norm = normalize_company(item) or raw_item
        if comp_real and ((b_norm and b_norm in norm_comp) or raw_item in raw_comp_low):
            return True
        if raw_title_low and (raw_item in raw_title_low or (b_norm and len(b_norm) >= 3 and b_norm in norm_title)):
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


# ============================================================================
# Универсальные детекторы качества вакансий v12 (общие для всех пользователей)
# ============================================================================

_FULL_REMOTE_OPTION_RE = re.compile(
    r"(?:"
    r"100\s*%\s*удален\w*"
    r"|полн(?:ая|остью)\s+удален\w*"
    r"|полный\s+remote|100\s*%\s*remote|fully\s+remote"
    r"|можно\s+(?:полностью\s+)?удален\w*"
    r"|возможна\s+(?:полная\s+)?удален\w*"
    r"|офис\s*[,/]\s*(?:гибрид\s*[,/]\s*)?(?:или\s+)?удален\w*"
    r"|гибрид\s*(?:или|/|,)\s*удален\w*"
    r"|удален\w*\s*(?:или|/)\s*(?:офис|гибрид)"
    r"|офис\s+по\s+желанию|посещение\s+офиса\s+по\s+желанию"
    r"|в\s+офис\s+(?:ездить|приезжать|ходить)\s+не\s+(?:нужно|обязательно|требуется)"
    r"|без\s+посещения\s+офиса"
    r"|работа\s+из\s+любой\s+точки"
    r")",
    re.IGNORECASE,
)

_EXPLICIT_OFFICE_OR_HYBRID_RE = re.compile(
    r"(?:"
    r"офис\s*5\s*/\s*2|график(?:\s+работы)?\s*[:\-–—]?\s*5\s*/\s*2[^.\n]{0,35}?(?:в\s+офисе|офис)"
    r"|формат(?:\s+работы)?\s*[:\-–—]?\s*(?:строго\s+|только\s+)?(?:офис\w*|гибрид\w*|очн\w*|на\s+месте\s+работодателя|on[\s-]?site|hybrid)"
    r"|(?:только|строго|исключительно|100\s*%)\s+(?:в\s+)?офис\w*"
    r"|работа\s+(?:строго\s+|только\s+)?(?:в\s+офисе|из\s+офиса|на\s+месте\s+работодателя)"
    r"|обязательн\w*\s+(?:посещени\w*|присутстви\w*)\s+(?:в\s+)?офис\w*"
    r"|гибрид(?:ный\s+формат|\s*\([^)]{0,40}\)|\s*[:\-–—]?\s*\d+\s*(?:дн|раз|/))"
    r"|(?:\d+\s*(?:дн(?:я|ей)|раз(?:а)?)\s+(?:в\s+неделю\s+)?в\s+офис\w*|в\s+офис\w*\s+\d+\s*(?:дн(?:я|ей)|раз(?:а)?)\s+в\s+неделю)"
    r"|после\s+испытательн\w*\s+срока\s+(?:возможен\s+)?гибрид"
    r"|(?:на\s+время|на\s+период)\s+испытательн\w*\s+срока[^.\n]{0,40}?(?:в\s+офисе|офис)"
    r"|\bon[\s-]?site\s+only\b|\bin[\s-]?office\s+only\b"
    r")",
    re.IGNORECASE,
)

_ARCHIVE_MARKERS_RE = re.compile(
    r"(?:"
    r"вакансия\s+(?:в\s+архиве|архивирована|закрыта|неактуальна)"
    r"|позиция\s+(?:в\s+архиве|закрыта)"
    r"|архивн\w*\s+ваканси\w*"
    r"|статус\s*[:\-–—]?\s*архив\b"
    r"|\[архив\]|\(архив\)"
    r"|\barchived\s+(?:job|vacancy)\b"
    r")",
    re.IGNORECASE,
)

_SPAM_FUNNEL_RE = re.compile(
    r"(?:"
    r"скидк\w*\s+\d+\s*%\s+на\s+все\s+курсы"
    r"|акция!\s*только\s+до"
    r"|прожарк\w*\s+резюме"
    r"|мок[\s-]?собеседован\w*\s*\+\s*прожарк\w*"
    r"|поддержите\s+нас\s+подпиской"
    r"|запишись\s+на\s+бесплатный\s+(?:вебинар|интенсив|курс)"
    r"|бесплатный\s+мастер[\s-]?класс\s+по\s+входу\s+в\s+it"
    r")",
    re.IGNORECASE,
)

_CLICKBAIT_EMPTY_TITLE_RE = re.compile(
    r"(?:"
    r"без\s+опыта[,\s]+(?:начальный|младший)\s+(?:или|и|/)\s+продвинутый\s+уровень"
    r"|любой\s+уровень\s+от\s+(?:новичка|стажера|junior)\s+до\s+(?:сеньора|senior|профи)"
    r"|начальный\s+или\s+продвинутый\s+уровень"
    r")",
    re.IGNORECASE,
)

_REAL_TASK_SECTION_RE = re.compile(
    r"(?:"
    r"обязанност|задач|требован|что\s+(?:нужно|предстоит)\s+делать|стек|навык|условия|о\s+проекте|о\s+компании"
    r"|responsibilities|requirements|tasks|what\s+you.ll\s+do|tech\s+stack"
    r"|python|fastapi|django|flask|javascript|typescript|react|node|sql|docker|git|api|llm|ai|ии|бот|парсер|автоматиз"
    r")",
    re.IGNORECASE,
)

_FREELANCE_NO_SALARY_RE = re.compile(
    r"(?:"
    r"оплата\s+за\s+(?:услугу|проект|выполненн\w*\s+работу|результат)"
    r"|разов(?:ый|ая|ое|ые)\s+(?:заказ|услуга|задача|проект|подработка)"
    r"|постоплат\w*[^.\n]{0,40}?(?:после\s+демонстрац|по\s+факту|после\s+сдачи|за\s+результат)?"
    r"|оплата\s+(?:строго\s+)?после\s+демонстрации"
    r"|без\s+(?:фиксированного\s+)?оклада"
    r"|только\s+(?:процент|%\s+от|сдельн\w*)"
    r"|0\s+отзывов"
    r")",
    re.IGNORECASE,
)

_UNNAMED_PRIVATE_EMPLOYER_RE = re.compile(
    r"(?:^ип\s+[а-яёa-z]|частн(?:ое|ый)\s+(?:лицо|заказчик)|фриланс|не\s+указана|не\s+указано)",
    re.IGNORECASE,
)

_LOW_TEXT_PAY_RE = re.compile(
    r"(?:стипенди\w*|на\s+(?:время|период)\s+(?:стажировки|обучения|испытательного\s+срока)|фикс(?:ированный)?\s+оклад)"
    r"[^.\n]{0,35}?(\d{2,3}(?:[\s\u00a0]\d{3})+|\d{2,3}\s*(?:к|k|тыс\.?))",
    re.IGNORECASE,
)


def detect_fake_remote(
    location: str,
    title: str,
    description: str,
    *,
    remote_only: bool = True,
) -> str | None:
    """Детектор фейковой удалёнки (Anti-Bait-and-Switch) при поиске 100% удалёнки.

    Проверяет реальный формат работы в тексте описания, а не только тег «Удалённо» в шапке.
    Возвращает текстовую причину для red_flags или None.
    """
    if not remote_only:
        return None
    desc_norm = normalize_text(description)
    if not desc_norm.strip():
        return None

    m = _EXPLICIT_OFFICE_OR_HYBRID_RE.search(desc_norm)
    if not m:
        return None

    # Если в тексте явно указана возможность работать 100% удалённо (выбор формата) — не ложное срабатывание
    if _FULL_REMOTE_OPTION_RE.search(desc_norm):
        return None

    snippet = re.sub(r"\s+", " ", m.group(0)).strip(" .,:;-–—")
    header_norm = normalize_text(f"{location} {title}")
    header_claims_remote = any(tok in header_norm for tok in REMOTE_MARKERS)
    if header_claims_remote:
        return f"Фейковая удалёнка: в шапке указана удалёнка, но в описании требуется «{snippet}»"
    return f"Фейковая удалёнка / не 100% удалённый формат: в описании указано «{snippet}»"


def detect_empty_or_spam_vacancy(
    title: str,
    description: str,
    *,
    salary: str = "",
    salary_min_norm: int | None = None,
    salary_max_norm: int | None = None,
    hydrated: bool = True,
) -> str | None:
    """Детектор пустых карточек, архивных вакансий и кликбейтных спам-воронок.

    Возвращает причину (балл режется < 20, вердикт -> suspicious) или None.
    """
    raw_title = (title or "").strip()
    raw_desc = (description or "").strip()
    full_norm = normalize_text(f"{raw_title}\n{raw_desc}")

    # 1. Явная пометка архива или закрытой вакансии
    if _ARCHIVE_MARKERS_RE.search(full_norm):
        return "Вакансия в архиве или уже закрыта"

    # 2. Спам-воронки курсов, рекламные акции и посты-попрошайки
    if _SPAM_FUNNEL_RE.search(full_norm):
        return "Спам-воронка курсов или рекламный пост вместо реальной вакансии"

    # 3. Пустое описание или 1-2 строки, дублирующие заголовок без содержания
    desc_lines = [ln.strip() for ln in raw_desc.splitlines() if ln.strip()]
    if not raw_desc:
        return "Пустое описание вакансии (нет задач и требований)"

    norm_t = normalize_title(raw_title)
    norm_d = normalize_title(raw_desc)
    if norm_t and norm_d and (
        norm_d == norm_t
        or (len(desc_lines) <= 2 and len(raw_desc) <= len(raw_title) + 25 and norm_t in norm_d)
    ):
        return "Пустышка: описание состоит только из заголовка без задач и условий"

    if hydrated and len(desc_lines) <= 2 and len(raw_desc) < 45 and not _REAL_TASK_SECTION_RE.search(raw_desc):
        return "Пустышка: описание слишком короткое (1-2 строки без задач и требований)"

    # 4. Кликбейтно-широкий заголовок без описания задач/продукта или с аномальной вилкой
    if _CLICKBAIT_EMPTY_TITLE_RE.search(full_norm):
        wide_fork = bool(
            (salary_min_norm and salary_max_norm and salary_max_norm >= salary_min_norm * 3)
            or (salary_max_norm and salary_max_norm >= 300000)
        )
        weak_desc = len(raw_desc) < 220 or not _REAL_TASK_SECTION_RE.search(raw_desc)
        if weak_desc or wide_fork:
            return "Кликбейтный спам-заголовок (широкий уровень без описания задач/продукта)"

    return None


def detect_freelance_and_salary_clickbait(
    title: str,
    company: str,
    salary: str,
    description: str,
    *,
    salary_min_norm: int | None = None,
    salary_max_norm: int | None = None,
    seeks_permanent: bool = True,
) -> list[str]:
    """Детектор разового фриланса без оклада и зарплатного кликбейта.

    Возвращает список найденных флагов (пустой список, если рисков нет).
    """
    flags: list[str] = []
    desc_norm = normalize_text(description)
    comp_norm = normalize_text(company)
    title_norm = normalize_text(title)
    combined = f"{title_norm}\n{desc_norm}"

    # 1. Разовые услуги / постоплата / отсутствие оклада при поиске постоянной работы
    if seeks_permanent:
        m_fl = _FREELANCE_NO_SALARY_RE.search(combined)
        if m_fl:
            frag = re.sub(r"\s+", " ", m_fl.group(0)).strip()
            is_private = bool(_UNNAMED_PRIVATE_EMPLOYER_RE.search(comp_norm)) or "частн" in combined or "ип " in comp_norm
            has_postpay = "постоплат" in combined or "после демонстрац" in combined or "0 отзывов" in combined
            if is_private or has_postpay or "без оклада" in combined or "без фиксированного оклада" in combined or "оплата за услугу" in combined or "разов" in frag:
                flags.append(f"Разовая услуга / фриланс без постоянного оклада ({frag})")

    # 2. Зарплатный кликбейт: в шапке высокая вилка, а в тексте стипендия / оклад сильно ниже
    header_min = salary_min_norm
    header_max = salary_max_norm
    if header_min is None and header_max is None and salary:
        parsed_head = parse_salary_range(salary)
        header_min = parsed_head.min_rub
        header_max = parsed_head.max_rub

    m_low = _LOW_TEXT_PAY_RE.search(desc_norm)
    if m_low and (header_min or header_max):
        raw_num = m_low.group(1)
        m_tok = re.match(r"(\d[\d\s\u00a0]*)\s*(к|k|тыс\.?)?", raw_num, re.IGNORECASE)
        if m_tok:
            val = _parse_number_token(m_tok.group(1), m_tok.group(2) or "")
            if val is not None:
                if val < 1000 and ("к" in raw_num.lower() or "k" in raw_num.lower() or "тыс" in raw_num.lower()):
                    val *= 1000
                ref_high = header_max or header_min or 0
                ref_low = header_min or header_max or 0
                if (ref_low >= 50000 and val <= ref_low * 0.65) or (ref_high >= 90000 and val <= ref_high * 0.4):
                    flags.append(
                        f"Зарплатный кликбейт: в шапке указано «{salary or ref_high}», а в тексте стипендия/оклад ~{val:,} RUB".replace(",", " ")
                    )

    return flags


# ============================================================================
# Фильтры рынка/страны и зачистка технарского жаргона скоринга (v4.2)
# ============================================================================

KAZAKHSTAN_LOCATION_MARKERS: tuple[str, ...] = (
    "казахстан",
    "kazakhstan",
    "алматы",
    "almaty",
    "астана",
    "astana",
    "нур-султан",
    "шымкент",
    "караганда",
    "атырау",
    "актобе",
    "павлодар",
    "усть-каменогорск",
    "костанай",
    "актау",
    "тараз",
    "семей",
    "кокшетау",
    "талдыкорган",
    "кызылорда",
    "туркестан",
)

_KZT_SALARY_RE = re.compile(
    r"(?:₸|\bkzt\b|\bтенге\b|(?<=\d)\s*тг\.?(?![a-zа-я0-9])|\bтг\.(?![a-zа-я0-9]))",
    re.IGNORECASE,
)

_PENALTY_PAREN_RE = re.compile(
    r"\(\s*(?:штраф|penalty)\s*[-+]?\s*\d+[^)]*\)",
    re.IGNORECASE,
)
_BONUS_PLUS_RE = re.compile(
    r"\bбонус\s*\+\s*\d+(?:\s*балл\w*)?",
    re.IGNORECASE,
)
_BARE_MINUS_PENALTY_RE = re.compile(
    r"\(\s*-\d{1,2}\s*\)",
)


def should_restrict_ru_market(profile: Any) -> bool:
    """Возвращает True, если выбран рынок РФ (`ru`) и площадка `hh_kz` выключена."""
    if profile is None:
        return True
    market = str(getattr(profile, "target_market", "ru") or "ru").strip().lower()
    if market != "ru":
        return False
    sources_obj = getattr(profile, "sources", None)
    enabled_map = getattr(sources_obj, "enabled", None) if sources_obj is not None else None
    if isinstance(enabled_map, dict) and bool(enabled_map.get("hh_kz", False)):
        return False
    return True


def is_kazakhstan_or_kzt_vacancy(
    *,
    salary: str = "",
    salary_currency: str = "",
    location: str = "",
    url: str = "",
    title: str = "",
) -> bool:
    """Определяет вакансии Казахстана или в валюте KZT (тенге)."""
    curr = str(salary_currency or "").strip().upper()
    if curr == "KZT":
        return True
    sal_txt = normalize_text(salary)
    if sal_txt and _KZT_SALARY_RE.search(sal_txt):
        return True
    url_low = str(url or "").strip().lower()
    if "hh.kz" in url_low:
        return True
    loc_norm = normalize_text(location)
    title_norm = normalize_text(title)
    for marker in KAZAKHSTAN_LOCATION_MARKERS:
        if marker in loc_norm:
            return True
        if f"({marker})" in title_norm or f" {marker}" in title_norm:
            return True
    return False


def sanitize_user_scoring_text(text: str) -> str:
    """Убирает из пользовательских причин скоринга технический жаргон и длинные/средние тире."""
    if not text:
        return ""
    s = str(text).strip()
    if not s:
        return ""
    if s in ("—", "–"):
        return "-"

    s = re.sub(
        r"смежная\s+нецелевая\s+роль\s+без\s+прямой\s+сборки(?:\s*\([^)]*\))?",
        "Смежная роль: вакансия заметно отличается от вашего основного профиля, поэтому процент совпадения снижен",
        s,
        flags=re.IGNORECASE,
    )
    s = _PENALTY_PAREN_RE.sub("(процент совпадения снижен)", s)
    s = _BARE_MINUS_PENALTY_RE.sub("(процент совпадения снижен)", s)
    s = _BONUS_PLUS_RE.sub("дополнительный плюс", s)
    s = re.sub(r"\bбез\s+прямой\s+сборки\b", "без профильных практических задач", s, flags=re.IGNORECASE)
    s = re.sub(r"\bбез\s+сборки(?:\s+кода)?\b", "без прикладной реализации", s, flags=re.IGNORECASE)
    s = re.sub(r"\bсо\s+сборкой\b", "с практической разработкой", s, flags=re.IGNORECASE)
    s = re.sub(r"\bсборка\b", "разработка", s, flags=re.IGNORECASE)
    s = re.sub(r"\bсборки\b", "разработки", s, flags=re.IGNORECASE)
    s = re.sub(r"\bсборку\b", "разработку", s, flags=re.IGNORECASE)
    s = re.sub(r"\bсборке\b", "разработке", s, flags=re.IGNORECASE)
    s = re.sub(r"\bсборкой\b", "разработкой", s, flags=re.IGNORECASE)
    s = re.sub(r"\bштраф\s*[-+]?\s*\d+(?:\s*балл\w*)?", "процент совпадения снижен", s, flags=re.IGNORECASE)
    s = re.sub(r"\bштраф\w*", "снижение оценки", s, flags=re.IGNORECASE)
    s = re.sub(r"\bpenalt(?:y|ies)\b", "снижение оценки", s, flags=re.IGNORECASE)

    # Заменяем длинные и средние тире на обычный дефис
    s = re.sub(r"(\d)\s*[—–]\s*(\d)", r"\1-\2", s)
    s = re.sub(r"\s*[—–]\s*", " - ", s)
    s = re.sub(r"[ \t]{2,}", " ", s).strip()
    return s


_RU_TO_EN_KEYWORD_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("разработчик", ("developer", "engineer")),
    ("программист", ("developer", "software")),
    ("питон", ("python",)),
    ("аналитик", ("analyst", "analytics")),
    ("тестировщик", ("qa", "tester", "quality")),
    ("автоматизац", ("automation",)),
    ("менеджер", ("manager",)),
    ("проект", ("project", "product")),
    ("продукт", ("product",)),
    ("маркетолог", ("marketing", "growth")),
    ("дизайнер", ("designer", "design", "ux", "ui")),
    ("закуп", ("procurement", "buyer", "purchasing", "sourcing")),
    ("вэд", ("import", "export", "supply chain", "logistics", "customs", "procurement")),
    ("логист", ("logistics", "supply chain")),
    ("продаж", ("sales", "account")),
    ("контент", ("content", "creator", "copywriter")),
    ("видео", ("video", "editor", "motion")),
    ("поддержк", ("support", "customer")),
    ("рекрутер", ("recruiter", "talent", "hr")),
    ("бухгалтер", ("accountant", "finance")),
    ("юрист", ("legal", "counsel")),
)


def expand_keywords_for_en_sources(keywords: Sequence[str]) -> tuple[tuple[list[re.Pattern[str]], list[str]], bool]:
    """Готовит паттерны для англоязычных источников и возвращает флаг all_cyrillic."""
    cleaned = [str(k).strip() for k in (keywords or []) if str(k or "").strip()]
    if not cleaned:
        return ([], []), False

    has_latin = any(re.search(r"[a-zA-Z]", kw) for kw in cleaned)
    expanded = list(cleaned)
    for kw in cleaned:
        low = normalize_text(kw)
        for ru_stem, en_terms in _RU_TO_EN_KEYWORD_MAP:
            if ru_stem in low:
                expanded.extend(en_terms)
    return compile_keyword_patterns(expanded), (not has_latin)
