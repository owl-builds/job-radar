"""Кросс-площадочная O(N) дедупликация и кластеризация вакансий на чистом stdlib Python."""

from __future__ import annotations

import hashlib
import math
import re
import urllib.parse
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

# Курсы валют для сопоставления зарплатных интервалов в RUB
_CURRENCY_RATES: dict[str, float] = {
    "RUB": 1.0,
    "RUR": 1.0,
    "KZT": 0.19,
    "USD": 95.0,
    "EUR": 103.0,
    "BYN": 29.0,
    "UZS": 0.0075,
}

# Приоритет площадок: прямые job-борды строго выше репостов Telegram
_SOURCE_PRIORITY: dict[str, float] = {
    "getmatch": 32.0,
    "habr": 30.0,
    "hh": 30.0,
    "hh_kz": 28.0,
    "geekjob": 26.0,
    "remoteok": 24.0,
    "remotive": 24.0,
    "zarplata": 22.0,
    "rabota": 20.0,
    "telegram": 0.0,
    "tg": 0.0,
}

_PLACEHOLDER_COMPANIES: frozenset[str] = frozenset(
    {
        "",
        "не указана",
        "не указано",
        "неизвестно",
        "см. описание",
        "см. пост",
        "см. работа.ру",
        "см описание",
        "см пост",
        "см работа ру",
        "unknown",
        "confidential",
        "nda",
        "telegram",
        "частное лицо",
        "прямой работодатель",
        "кадровое агентство",
    }
)

_PLACEHOLDER_SALARIES: frozenset[str] = frozenset(
    {"", "не указана", "не указано", "см. пост", "см. описание", "по договоренности", "договорная"}
)

_LEGAL_FORMS_SET: frozenset[str] = frozenset(
    {
        "ооо",
        "ао",
        "пао",
        "зао",
        "оао",
        "ип",
        "тоо",
        "чп",
        "нко",
        "фгуп",
        "гк",
        "llc",
        "inc",
        "ltd",
        "corp",
        "corporation",
        "gmbh",
        "limited",
        "plc",
        "sa",
        "bv",
        "ag",
        "pte",
    }
)

_DOTTED_LEGAL_RE = re.compile(r"\b(?:l\.l\.c|s\.a|b\.v|o\.o\.o|p\.l\.c)\.?", re.IGNORECASE)
_BRACKETS_RE = re.compile(r"\([^)]{0,80}\)|\[[^\]]{0,80}\]")
_HTML_TAG_RE = re.compile(r"<[^>]{1,120}>")
_CPP_RE = re.compile(r"(?<![a-zа-яё0-9])[cс]\+\+", re.IGNORECASE)
_CSHARP_RE = re.compile(r"(?<![a-zа-яё0-9])[cс]#", re.IGNORECASE)
_DOTNET_RE = re.compile(r"(?<![a-zа-яё0-9])\.net(?![a-zа-яё0-9])", re.IGNORECASE)

# Нормализация казахских/украинских и частых диакритических символов до cp1251
_EXT_CYR_TRANS = str.maketrans(
    {
        "қ": "к",
        "Қ": "К",
        "ә": "а",
        "Ә": "А",
        "ө": "о",
        "Ө": "О",
        "ү": "у",
        "Ү": "У",
        "ұ": "у",
        "Ұ": "У",
        "ғ": "г",
        "Ғ": "Г",
        "ң": "н",
        "Ң": "Н",
        "һ": "х",
        "Һ": "Х",
        "і": "и",
        "І": "И",
        "ї": "и",
        "Ї": "И",
        "є": "е",
        "Є": "Е",
        "ґ": "г",
        "Ґ": "Г",
    }
)


def _build_cp1251_trans() -> bytes:
    """256-байтная C-таблица cp1251: A-Z->a-z, А-Я->а-я, Ё/ё->е, пунктуация->пробел."""
    tbl = bytearray(b" " * 256)
    for c in range(ord("a"), ord("z") + 1):
        tbl[c] = c
    for c in range(ord("A"), ord("Z") + 1):
        tbl[c] = c + 32
    for c in range(ord("0"), ord("9") + 1):
        tbl[c] = c
    for c in range(0xE0, 0x100):  # а-я
        tbl[c] = c
    for c in range(0xC0, 0xE0):  # А-Я -> а-я
        tbl[c] = c + 0x20
    tbl[0xA8] = 0xE5  # Ё -> е
    tbl[0xB8] = 0xE5  # ё -> е
    return bytes(tbl)


_CP1251_DESC_TRANS = _build_cp1251_trans()

# Бренд-канонизация крупных работодателей (RU <-> EN и ребрендинги)
_BRAND_ALIASES: dict[str, str] = {
    "яндекс": "yandex",
    "yandeks": "yandex",
    "yandex": "yandex",
    "сбер": "sber",
    "сбербанк": "sber",
    "sber": "sber",
    "sberbank": "sber",
    "sbertech": "sber",
    "сбертех": "sber",
    "т банк": "tbank",
    "тбанк": "tbank",
    "t bank": "tbank",
    "tbank": "tbank",
    "тинькофф": "tbank",
    "тинькофф банк": "tbank",
    "tinkoff": "tbank",
    "озон": "ozon",
    "ozon": "ozon",
    "вк": "vk",
    "vk": "vk",
    "vk tech": "vk",
    "вк тех": "vk",
    "авито": "avito",
    "avito": "avito",
    "касперский": "kaspersky",
    "лаборатория касперского": "kaspersky",
    "kaspersky": "kaspersky",
    "kaspersky lab": "kaspersky",
    "вайлдберриз": "wildberries",
    "wildberries": "wildberries",
    "wb": "wildberries",
    "рвб": "wildberries",
    "rvb": "wildberries",
    "альфа банк": "alfabank",
    "alfa bank": "alfabank",
    "alfabank": "alfabank",
    "мтс": "mts",
    "mts": "mts",
    "мтс диджитал": "mts",
    "mts digital": "mts",
    "билайн": "beeline",
    "beeline": "beeline",
    "вымпелком": "beeline",
    "х5": "x5",
    "x5": "x5",
    "х5 тех": "x5",
    "x5 tech": "x5",
    "скб контур": "kontur",
    "контур": "kontur",
    "kontur": "kontur",
    "2гис": "2gis",
    "2gis": "2gis",
    "ламода": "lamoda",
    "lamoda": "lamoda",
    "мегафон": "megafon",
    "megafon": "megafon",
    "ростелеком": "rostelecom",
    "rostelecom": "rostelecom",
    "иннотех": "innotech",
    "innotech": "innotech",
    "казахтелеком": "kazahtelekom",
    "казактелеком": "kazahtelekom",
    "kazahtelekom": "kazahtelekom",
    "kazaktelekom": "kazahtelekom",
    "kazakhtelecom": "kazahtelekom",
}

_COMPANY_SUFFIXES: frozenset[str] = frozenset(
    {
        "tech",
        "teh",
        "tehnologii",
        "digital",
        "didzhital",
        "group",
        "grupp",
        "lab",
        "labs",
        "soft",
        "software",
        "solutions",
        "resheniya",
        "technologies",
        "technology",
        "systems",
        "sistemy",
        "ru",
        "kz",
        "russia",
        "it",
    }
)

_GENERIC_COMPANY_ROOTS: frozenset[str] = frozenset(
    {
        "smart",
        "media",
        "data",
        "cloud",
        "web",
        "dev",
        "pro",
        "first",
        "best",
        "global",
        "next",
        "open",
        "prime",
        "alpha",
        "alfa",
        "nova",
        "star",
        "mega",
        "meta",
        "info",
        "net",
        "sys",
        "app",
        "code",
        "digital",
        "group",
        "tech",
        "rus",
        "fin",
        "pay",
        "bank",
        "soft",
    }
)

_CYR_TRANSLIT_TABLE = str.maketrans(
    {
        "а": "a",
        "б": "b",
        "в": "v",
        "г": "g",
        "д": "d",
        "е": "e",
        "ё": "e",
        "ж": "zh",
        "з": "z",
        "и": "i",
        "й": "y",
        "к": "k",
        "л": "l",
        "м": "m",
        "н": "n",
        "о": "o",
        "п": "p",
        "р": "r",
        "с": "s",
        "т": "t",
        "у": "u",
        "ф": "f",
        "х": "h",
        "ц": "ts",
        "ч": "ch",
        "ш": "sh",
        "щ": "sch",
        "ъ": "",
        "ы": "y",
        "ь": "",
        "э": "e",
        "ю": "yu",
        "я": "ya",
    }
)

_TITLE_NOISE_WORDS: frozenset[str] = frozenset(
    {
        "удаленно",
        "удаленка",
        "удаленная",
        "удаленный",
        "remote",
        "гибрид",
        "hybrid",
        "офис",
        "office",
        "москва",
        "спб",
        "санкт",
        "петербург",
        "новосибирск",
        "екатеринбург",
        "казань",
        "алматы",
        "астана",
        "минск",
        "рф",
        "снг",
        "мир",
        "worldwide",
        "fulltime",
        "b2b",
        "срочно",
        "вакансия",
        "ищем",
        "требуется",
        "нужен",
        "нужна",
        "команду",
        "проект",
        "в",
        "на",
        "по",
        "и",
        "с",
        "для",
        "of",
        "in",
        "for",
        "and",
        "to",
    }
)

_GRADE_MAP: dict[str, str] = {
    "intern": "intern",
    "стажер": "intern",
    "trainee": "intern",
    "junior": "junior",
    "jun": "junior",
    "джун": "junior",
    "младший": "junior",
    "middle": "middle",
    "mid": "middle",
    "мидл": "middle",
    "миддл": "middle",
    "senior": "senior",
    "sen": "senior",
    "сеньор": "senior",
    "синьор": "senior",
    "старший": "senior",
    "lead": "lead",
    "teamlead": "lead",
    "techlead": "lead",
    "лид": "lead",
    "тимлид": "lead",
    "техлид": "lead",
    "head": "lead",
    "principal": "lead",
    "staff": "lead",
    "architect": "lead",
    "архитектор": "lead",
    "ведущий": "lead",
    "главный": "lead",
    "cto": "lead",
}

_SPEC_MAP: dict[str, str] = {
    "frontend": "frontend",
    "фронтенд": "frontend",
    "front": "frontend",
    "backend": "backend",
    "бэкенд": "backend",
    "бэкэнд": "backend",
    "back": "backend",
    "fullstack": "fullstack",
    "фулстек": "fullstack",
    "фуллстек": "fullstack",
    "ios": "mobile_ios",
    "android": "mobile_android",
    "devops": "devops",
    "sre": "devops",
    "ml": "ml_ds",
    "mlops": "ml_ds",
    "ds": "ml_ds",
    "аналитик": "analytics",
    "analyst": "analytics",
    "bi": "analytics",
    "дизайнер": "design",
    "designer": "design",
    "ux": "design",
    "ui": "design",
    "сисадмин": "sysadmin",
    "sysadmin": "sysadmin",
    "product": "product",
    "продакт": "product",
    "security": "security",
    "appsec": "security",
    "infosec": "security",
}

_STACK_MAP: dict[str, str] = {
    "python": "python",
    "питон": "python",
    "java": "java",
    "golang": "go",
    "go": "go",
    "php": "php",
    "cpp": "cpp",
    "dotnet": "dotnet",
    "ruby": "ruby",
    "rust": "rust",
    "1c": "1c",
    "1с": "1c",
    "javascript": "js_ts",
    "typescript": "js_ts",
    "react": "js_ts",
    "vue": "js_ts",
    "angular": "js_ts",
    "nodejs": "js_ts",
    "scala": "scala",
    "swift": "swift",
    "kotlin": "kotlin",
    "flutter": "flutter",
    "bitrix": "bitrix",
    "битрикс": "bitrix",
    "sap": "sap",
}

_TITLE_SYNONYMS: dict[str, str] = {
    "разработчик": "dev",
    "программист": "dev",
    "developer": "dev",
    "dev": "dev",
    "инженер": "eng",
    "engineer": "eng",
    "бэкенд": "backend",
    "бэкэнд": "backend",
    "фронтенд": "frontend",
    "фулстек": "fullstack",
    "фуллстек": "fullstack",
    "аналитик": "analyst",
    "тестировщик": "qa",
    "питон": "python",
    "golang": "go",
    "1с": "1c",
    "битрикс": "bitrix",
    "дизайнер": "designer",
    "менеджер": "manager",
    "автоматизация": "automation",
    "автоматизации": "automation",
    "парсинг": "parsing",
    "парсеров": "parsing",
    "ии": "ai",
    "телеграм": "telegram",
}

_HR_BOILERPLATE_STOPWORDS: frozenset[str] = frozenset(
    {
        "работа",
        "работы",
        "работу",
        "работе",
        "опыт",
        "опыта",
        "опытом",
        "компания",
        "компании",
        "компанию",
        "команда",
        "команде",
        "команду",
        "задачи",
        "задач",
        "требования",
        "требование",
        "условия",
        "обязанности",
        "график",
        "оформление",
        "удаленно",
        "удаленный",
        "удаленная",
        "гибрид",
        "офис",
        "офисе",
        "зарплата",
        "вилка",
        "оклад",
        "бонусы",
        "отпуск",
        "коллектив",
        "аккредитованная",
        "ищем",
        "требуется",
        "будет",
        "плюсом",
        "знание",
        "знания",
        "умение",
        "навыки",
        "разработка",
        "разработки",
        "проект",
        "проекта",
        "проекты",
        "проектов",
        "продукт",
        "продукта",
        "решений",
        "решения",
        "систем",
        "система",
        "данных",
        "сервисов",
        "сервисы",
        "возможность",
        "уровень",
        "формат",
        "полная",
        "занятость",
        "для",
        "или",
        "при",
        "под",
        "что",
        "как",
        "это",
        "все",
        "его",
        "они",
        "нам",
        "вас",
        "также",
        "более",
        "менее",
        "очень",
        "experience",
        "work",
        "team",
        "company",
        "requirements",
        "responsibilities",
        "remote",
        "salary",
        "skills",
        "with",
        "from",
        "that",
        "this",
        "have",
        "will",
        "your",
        "about",
        "the",
        "and",
        "for",
    }
)
_HR_STOP_CP1251: frozenset[bytes] = frozenset(w.encode("cp1251") for w in _HR_BOILERPLATE_STOPWORDS)

_EXT_ID_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("hh", re.compile(r"(?:[a-z0-9\-]+\.)?(?:hh\.ru|hh\.kz|zarplata\.ru)/vacancy/(\d{5,12})", re.IGNORECASE)),
    ("habr", re.compile(r"career\.habr\.com/vacancies/(\d{4,12})", re.IGNORECASE)),
    ("getmatch", re.compile(r"getmatch\.ru/vacancies/(\d{3,12})", re.IGNORECASE)),
    ("geekjob", re.compile(r"geekjob\.ru/vacancy/([a-z0-9]{6,32})", re.IGNORECASE)),
    ("rabota", re.compile(r"rabota\.ru/vacancy/(\d{5,12})", re.IGNORECASE)),
    ("tg", re.compile(r"t\.me/(?:s/)?([a-z0-9_]{4,32})/(\d{1,12})", re.IGNORECASE)),
)

_KNOWN_DESC_HOSTS = ("hh.ru", "hh.kz", "zarplata.ru", "habr.com", "getmatch.ru", "geekjob.ru", "rabota.ru")
_GENERIC_URL_PATHS: frozenset[str] = frozenset(
    {"", "careers", "career", "jobs", "vacancies", "vacancy", "work", "join", "team", "about"}
)
_SIGNIFICANT_QUERY_KEYS: frozenset[str] = frozenset(
    {"id", "vacancy_id", "vacancyid", "job_id", "jobid", "gh_jid", "jid", "posting_id"}
)

_EMAIL_CONTACT_RE = re.compile(r"\b([a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,8})\b", re.IGNORECASE)
_TG_CONTACT_RE = re.compile(r"(?<![a-z0-9._%+-])@([a-z][a-z0-9_]{3,31})\b", re.IGNORECASE)
_ROLE_EMAIL_PREFIXES: frozenset[str] = frozenset(
    {
        "hr",
        "jobs",
        "job",
        "career",
        "careers",
        "cv",
        "resume",
        "recruiting",
        "recruitment",
        "talent",
        "info",
        "team",
        "hello",
        "contact",
        "noreply",
    }
)
_TG_RESERVED: frozenset[str] = frozenset({"joinchat", "addstickers", "share", "proxy", "iv", "s", "login"})

_SAL_NUM_RE = re.compile(
    r"(\d{1,3}(?:[\s\u00a0\u202f\u2009,]\d{3})+(?![.,]\d)|\d{1,7}(?:[.,]\d{1,2})?)"
    r"\s*(?:(k|к|тыс\.?)(?![A-Za-zА-Яа-яЁё]))?",
    re.IGNORECASE,
)
_UP_TO_NUM_RE = re.compile(r"(?:^|\s)(?:до|up\s+to)\s+\d", re.IGNORECASE)


@dataclass(slots=True)
class _VacItem:
    idx: int
    vid: int
    source: str
    source_group: str
    url: str
    salary_raw: str
    score: int
    description: str
    audit_verdict: str
    company_canon: str
    company_core: str
    title_canon: str
    title_tokens: frozenset[str]
    grades: frozenset[str]
    specs: frozenset[str]
    stacks: frozenset[str]


def _safe_int(value: Any, default: int = 0) -> int:
    if type(value) is int:
        return value
    if value is None or isinstance(value, bool):
        return default
    try:
        f = float(value)
        if not math.isfinite(f):
            return default
        return int(f)
    except (TypeError, ValueError, OverflowError):
        return default


def _parse_id(value: Any) -> int | None:
    if type(value) is int:
        return value
    if value is None or isinstance(value, (bool, float)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _source_group(source: str) -> str:
    low = source.strip().lower()
    if not low:
        return "unknown"
    if low.startswith("tg:") or low.startswith("tg_") or low == "tg" or "telegram" in low:
        return "telegram"
    if ":" in low:
        return low.split(":", 1)[0].strip() or "unknown"
    return low


def _to_cp1251_lower_tokens(src: str) -> list[str]:
    """Сверхбыстрая cp1251-токенизация с поддержкой казахских/украинских букв в редкой ветке UnicodeEncodeError."""
    try:
        raw_b = src.encode("cp1251")
    except UnicodeEncodeError:
        raw_b = src.translate(_EXT_CYR_TRANS).encode("cp1251", "replace")
    return raw_b.translate(_CP1251_DESC_TRANS).decode("cp1251").split()


def _normalize_company_pair(company: str) -> tuple[str, str]:
    """Возвращает (company_canon, company_core) или ('', '') для заглушек."""
    if not company:
        return "", ""
    c_strip = company.strip()
    if not c_strip:
        return "", ""
    c_head = c_strip[:12].lower()
    if c_head.startswith("telegram @") or c_head.startswith("см."):
        return "", ""

    c_norm = _DOTTED_LEGAL_RE.sub(" ", c_strip) if "." in c_strip else c_strip

    def _tokenize_comp(src: str) -> list[str]:
        toks = _to_cp1251_lower_tokens(src)
        filt = [t for t in toks if t not in _LEGAL_FORMS_SET]
        if len(filt) >= 2 and filt[0] == "группа" and filt[1] == "компаний":
            filt = filt[2:]
        return filt

    text = _BRACKETS_RE.sub(" ", c_norm) if ("(" in c_norm or "[" in c_norm) else c_norm
    filtered = _tokenize_comp(text)
    if len(" ".join(filtered)) < 2 and text is not c_norm:
        filtered = _tokenize_comp(c_norm)
    if not filtered:
        return "", ""

    if filtered[0] == "telegram" and (len(filtered) == 1 or "@" in c_strip):
        return "", ""
    if filtered[0] == "см" and len(filtered) >= 2 and filtered[1] in ("описание", "пост", "работа", "в"):
        return "", ""

    cleaned = " ".join(filtered)
    if len(cleaned) < 2 or cleaned in _PLACEHOLDER_COMPANIES:
        return "", ""

    alias = _BRAND_ALIASES.get(cleaned)
    if alias is not None:
        return alias, alias

    translit = cleaned.translate(_CYR_TRANSLIT_TABLE) if not cleaned.isascii() else cleaned
    alias_tr = _BRAND_ALIASES.get(translit)
    if alias_tr is not None:
        return alias_tr, alias_tr

    words = translit.split()
    canon = " ".join(words)
    core = canon
    if len(words) >= 2 and words[-1] in _COMPANY_SUFFIXES:
        cand_core = " ".join(words[:-1])
        alias_core = _BRAND_ALIASES.get(cand_core)
        if alias_core is not None:
            return alias_core, alias_core
        if len(cand_core) >= 4 and cand_core not in _GENERIC_COMPANY_ROOTS:
            core = cand_core
    return canon, core


def _parse_title(
    title: str,
) -> tuple[str, frozenset[str], frozenset[str], frozenset[str], frozenset[str]]:
    """Извлекает (title_canon, core_tokens, grades, specs, stacks) с сохранением грейдов/стеков в скобках."""
    if not title:
        return "", frozenset(), frozenset(), frozenset(), frozenset()

    text = title
    if "+" in text or "#" in text or ".net" in text.lower():
        text = _CPP_RE.sub(" cpp ", text)
        text = _CSHARP_RE.sub(" dotnet ", text)
        text = _DOTNET_RE.sub(" dotnet ", text)

    raw_tokens = text.encode("cp1251", "replace").translate(_CP1251_DESC_TRANS).decode("cp1251").split()
    if not raw_tokens:
        return "", frozenset(), frozenset(), frozenset(), frozenset()

    grades: set[str] = set()
    specs: set[str] = set()
    stacks: set[str] = set()
    core: set[str] = set()

    has_qa = False
    has_explicit_aqa = False
    has_auto_word = False
    has_manual_qa = False
    has_data = False
    has_eng = False
    has_sci = False

    grade_get = _GRADE_MAP.get
    spec_get = _SPEC_MAP.get
    stack_get = _STACK_MAP.get
    syn_get = _TITLE_SYNONYMS.get
    noise = _TITLE_NOISE_WORDS

    for tok in raw_tokens:
        g = grade_get(tok)
        if g is not None:
            grades.add(g)
            continue
        if tok in ("qa", "тестировщик", "тестирование", "quality"):
            has_qa = True
        elif tok in ("aqa", "sdet", "автотестировщик"):
            has_explicit_aqa = True
        elif tok in ("automation", "auto", "автоматизатор"):
            has_auto_word = True
        elif tok in ("manual", "ручной", "ручного"):
            has_manual_qa = True
        elif tok in ("data", "данных"):
            has_data = True
        elif tok in ("engineer", "инженер"):
            has_eng = True
        elif tok in ("scientist", "science"):
            has_sci = True

        sp = spec_get(tok)
        if sp is not None:
            specs.add(sp)
        st = stack_get(tok)
        if st is not None:
            stacks.add(st)

        if tok in noise or tok.isdigit():
            continue
        mapped = syn_get(tok, tok)
        if len(mapped) >= 2:
            core.add(mapped)

    if has_explicit_aqa:
        specs.add("qa_auto")
    elif has_qa:
        if has_auto_word and not has_manual_qa:
            specs.add("qa_auto")
        elif has_manual_qa and not has_auto_word:
            specs.add("qa_manual")
        else:
            specs.add("qa")
    if has_data and has_eng:
        specs.add("data_eng")
    if has_data and has_sci:
        specs.add("ml_ds")

    title_canon = " ".join(sorted(core)) if len(core) > 1 else (next(iter(core)) if core else "")
    return title_canon, frozenset(core), frozenset(grades), frozenset(specs), frozenset(stacks)


def _normalize_specific_url(raw_url: str) -> str:
    """Сверхбыстрая нормализация URL конкретной вакансии без urlsplit; отбрасывает /careers и каналы t.me."""
    u = raw_url.strip().lower()
    if not u:
        return ""
    if u.startswith("https://"):
        u = u[8:]
    elif u.startswith("http://"):
        u = u[7:]
    elif "://" in u:
        return ""
    if u.startswith("www."):
        u = u[4:]

    if "#" in u:
        u = u.split("#", 1)[0]
    query = ""
    if "?" in u:
        u, query = u.split("?", 1)

    slash_pos = u.find("/")
    if slash_pos == -1:
        return ""
    host = u[:slash_pos]
    if ":" in host:
        host = host.split(":", 1)[0]
    if not host or "." not in host:
        return ""

    path = u[slash_pos:].rstrip("/")
    if not path:
        return ""
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        return ""

    if host in ("t.me", "telegram.me") and (len(segments) < 2 or not segments[-1].isdigit()):
        return ""

    kept_query: list[tuple[str, str]] = []
    if query:
        for k, v in urllib.parse.parse_qsl(query, keep_blank_values=False):
            kl = k.lower()
            if kl in _SIGNIFICANT_QUERY_KEYS and v.strip():
                kept_query.append((kl, v.strip().lower()))
        kept_query.sort()

    if len(segments) == 1 and segments[0] in _GENERIC_URL_PATHS and not kept_query:
        return ""
    if segments[0] in ("employer", "company", "companies") and len(segments) <= 2 and not kept_query:
        return ""

    base = f"{host}{path}"
    if kept_query:
        q_str = "&".join(f"{k}={v}" for k, v in kept_query)
        return f"u:{base}?{q_str}"
    return f"u:{base}" if len(base) >= 8 else ""


def _extract_canonical_url_and_ext(url: str, description: str) -> tuple[str, list[str]]:
    """Возвращает (canonical_url_key, [external_job_id_keys...]); для TG-постов также ищет ссылку на борд в тексте."""
    canon_url = ""
    ext_keys: list[str] = []
    if url:
        u_low = url.strip().lower()
        if "vacanc" in u_low or "t.me/" in u_low:
            for prefix, pat in _EXT_ID_PATTERNS:
                m = pat.search(u_low)
                if m:
                    ext_keys.append(f"{prefix}:{':'.join(m.groups())}")
                    break
        canon_url = _normalize_specific_url(u_low)

    # Ищем ссылку на внешний job-борд в описании, если ext_key отсутствует ИЛИ это Telegram-пост (`tg:...`)
    need_desc_ext = (not ext_keys) or ext_keys[0].startswith("tg:")
    if need_desc_ext and description and ("http" in description or "HTTP" in description or ".ru/" in description or ".kz/" in description):
        snippet = description if len(description) <= 1800 else f"{description[:900]} {description[-900:]}"
        snip_low = snippet.lower()
        if "vacanc" in snip_low and any(h in snip_low for h in _KNOWN_DESC_HOSTS):
            found_keys: set[str] = set()
            for prefix, pat in _EXT_ID_PATTERNS[:5]:
                for m in pat.finditer(snip_low):
                    found_keys.add(f"{prefix}:{':'.join(m.groups())}")
                    if len(found_keys) > 1:
                        break
                if len(found_keys) > 1:
                    break
            if len(found_keys) == 1:
                desc_key = next(iter(found_keys))
                if desc_key not in ext_keys:
                    ext_keys.append(desc_key)

    return canon_url, ext_keys


def _extract_personal_contacts(contacts_raw: str, description: str, source: str) -> list[str]:
    """Извлекает личные контакты рекрутера (исключая ролевые hr@ и боты)."""
    has_at_contacts = "@" in contacts_raw if contacts_raw else False
    has_at_desc = "@" in description if description else False
    if not has_at_contacts and not has_at_desc:
        return []

    if has_at_desc:
        desc_part = description if len(description) <= 1000 else f"{description[:350]} {description[-650:]}"
        blob = f"{contacts_raw} {desc_part}" if contacts_raw else desc_part
    else:
        blob = contacts_raw

    own_channel = ""
    src_low = source.lower()
    if src_low.startswith("tg:"):
        own_channel = src_low.split(":", 1)[1].lstrip("@").strip()

    found: list[str] = []
    seen: set[str] = set()
    for em in _EMAIL_CONTACT_RE.findall(blob):
        low = em.lower()
        prefix = low.split("@", 1)[0]
        if prefix in _ROLE_EMAIL_PREFIXES or "example." in low:
            continue
        if low not in seen:
            seen.add(low)
            found.append(f"em:{low}")
            if len(found) >= 2:
                return found

    for handle in _TG_CONTACT_RE.findall(blob):
        low = handle.lower()
        if low == own_channel or low.endswith("bot") or low in _TG_RESERVED:
            continue
        key = f"tg:@{low}"
        if key not in seen:
            seen.add(key)
            found.append(key)
            if len(found) >= 2:
                return found
    return found


def _parse_num_clean(raw_num: str) -> float | None:
    s = raw_num.replace(" ", "").replace("\u00a0", "").replace("\u202f", "").replace("\u2009", "")
    if "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) <= 2:
            s = f"{parts[0]}.{parts[1]}"
        else:
            s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def _quick_salary_interval_rub(vac: dict[str, Any]) -> tuple[int | None, int | None] | None:
    """Лениво извлекает интервал зарплаты (min_rub, max_rub) только для пар-кандидатов."""
    s_min = _safe_int(vac.get("salary_min_norm"), 0)
    s_max = _safe_int(vac.get("salary_max_norm"), 0)
    lo = s_min if 10_000 <= s_min <= 1_500_000 else None
    hi = s_max if 10_000 <= s_max <= 1_500_000 else None
    if lo is not None or hi is not None:
        if lo is not None and hi is not None and lo > hi:
            lo, hi = hi, lo
        return (lo, hi)

    raw = str(vac.get("salary") or "").strip()
    if not raw:
        return None
    low = raw.lower().replace("ё", "е")
    if low in _PLACEHOLDER_SALARIES:
        return None
    if "/час" in low or "в час" in low or "per hour" in low or "/день" in low or "в смену" in low:
        return None

    matches = list(_SAL_NUM_RE.finditer(raw))
    if not matches:
        return None

    curr = "RUB"
    if "₸" in raw or "kzt" in low or "тенге" in low or "тг" in low:
        curr = "KZT"
    elif "$" in raw or "usd" in low or "usdt" in low or "долл" in low:
        curr = "USD"
    elif "€" in raw or "eur" in low or "евро" in low:
        curr = "EUR"
    elif "byn" in low:
        curr = "BYN"
    elif "uzs" in low:
        curr = "UZS"
    else:
        hint = str(vac.get("salary_currency") or "").strip().upper()
        if hint in _CURRENCY_RATES:
            curr = hint

    rate = _CURRENCY_RATES[curr]
    is_yearly = "/year" in low or "/yr" in low or "per year" in low or "в год" in low or "годовых" in low

    vals: list[int] = []
    last_has_k = bool(matches[min(len(matches) - 1, 1)].group(2))
    for idx_m, m in enumerate(matches[:2]):
        val = _parse_num_clean(m.group(1))
        if val is None:
            continue
        has_k = bool(m.group(2)) or (idx_m == 0 and len(matches) >= 2 and last_has_k and val < 1000.0)
        if has_k:
            val *= 1000.0
        if is_yearly:
            val /= 12.0
        rub = int(round(val * rate))
        if 10_000 <= rub <= 1_500_000:
            vals.append(rub)

    if not vals:
        return None
    if len(vals) >= 2:
        return (min(vals[0], vals[1]), max(vals[0], vals[1]))
    low_no_tax = low.replace("до вычета", " ")
    if _UP_TO_NUM_RE.search(low_no_tax):
        return (None, vals[0])
    return (vals[0], None)


def _salaries_diverge(
    a: tuple[int | None, int | None] | None,
    b: tuple[int | None, int | None] | None,
) -> bool:
    """Возвращает True только если интервалы зарплат в RUB не пересекаются и расходятся > 2.2x."""
    if a is None or b is None:
        return False
    a_lo = a[0] if a[0] is not None else 0
    a_hi = a[1] if a[1] is not None else 10_000_000
    b_lo = b[0] if b[0] is not None else 0
    b_hi = b[1] if b[1] is not None else 10_000_000
    if max(a_lo, b_lo) <= min(a_hi, b_hi):
        return False
    low_of_higher = max(a_lo, b_lo)
    high_of_lower = min(a_hi, b_hi)
    if high_of_lower <= 0:
        return False
    return (low_of_higher / high_of_lower) > 2.2


def _extract_audit_verdict_fast(vac: dict[str, Any]) -> str:
    """Быстро извлекает вердикт аудита (только лениво для участников кластеров)."""
    direct = str(vac.get("audit_verdict") or "").strip().lower()
    if direct in ("clean", "suspicious", "high_risk"):
        return direct
    raw = str(vac.get("deep_audit_json") or "")
    if not raw:
        return ""
    low = raw.lower()
    if '"high_risk"' in low or '"scam"' in low:
        return "high_risk"
    if '"suspicious"' in low:
        return "suspicious"
    if '"clean"' in low:
        return "clean"
    return ""


def _fast_desc_anchors(desc: str) -> list[tuple[bytes, bytes]]:
    """Сверхбыстрые C-level детерминированные якоря описания (1 cp1251 bytes.translate + split)."""
    if len(desc) < 55:
        return []
    head = desc[:280]
    if "<" in head:
        head = _HTML_TAG_RE.sub(" ", head)
    words = head.encode("cp1251", "replace").translate(_CP1251_DESC_TRANS).split(None, 24)
    stop = _HR_STOP_CP1251
    sig = [w for w in words if len(w) >= 5 and w not in stop]
    if len(sig) < 3:
        return []
    anchors: list[tuple[bytes, bytes]] = [(sig[0], sig[1])]
    w1 = b""
    w2 = b""
    l1 = 0
    l2 = 0
    for w in sig:
        lw = len(w)
        if lw > l1 and w != w1:
            w2, l2 = w1, l1
            w1, l1 = w, lw
        elif lw > l2 and w != w1 and w != w2:
            w2, l2 = w, lw
    if w1 and w2:
        pair = (w1, w2) if w1 <= w2 else (w2, w1)
        if pair != anchors[0]:
            anchors.append(pair)
    return anchors


def _lazy_desc_tokens(desc: str) -> set[bytes]:
    """C-level ленивая cp1251-токенизация описания (вызывается только для пар-кандидатов)."""
    if not desc:
        return set()
    chunk = desc[:1400]
    if "<" in chunk:
        chunk = _HTML_TAG_RE.sub(" ", chunk)
    stop = _HR_STOP_CP1251
    return {
        w
        for w in chunk.encode("cp1251", "replace").translate(_CP1251_DESC_TRANS).split()
        if len(w) >= 4 and w not in stop
    }


def _companies_match(a: _VacItem, b: _VacItem) -> bool:
    if not a.company_canon or not b.company_canon:
        return False
    return a.company_canon == b.company_canon or a.company_core == b.company_core


def _companies_conflict(a: _VacItem, b: _VacItem) -> bool:
    if not a.company_canon or not b.company_canon:
        return False
    return not _companies_match(a, b)


def _title_dice(a: _VacItem, b: _VacItem) -> float:
    if not a.title_tokens or not b.title_tokens:
        return 0.0
    if a.title_canon == b.title_canon:
        return 1.0
    inter = len(a.title_tokens & b.title_tokens)
    if inter == 0:
        return 0.0
    return (2.0 * inter) / (len(a.title_tokens) + len(b.title_tokens))


def _recommend_rank(item: _VacItem) -> tuple[float, int, int, int]:
    """Ключ максимизации для выбора лучшей (`recommended_id`) карточки в кластере."""
    audit_bonus = 0.0
    if item.audit_verdict == "clean":
        audit_bonus = 25.0
    elif item.audit_verdict == "suspicious":
        audit_bonus = -15.0
    elif item.audit_verdict == "high_risk":
        audit_bonus = -60.0

    src_bonus = _SOURCE_PRIORITY.get(item.source_group, 8.0)
    desc_len = len(item.description)
    desc_bonus = min(18.0, desc_len / 120.0) - (10.0 if desc_len < 180 else 0.0)
    sal_low = item.salary_raw.strip().lower().replace("ё", "е")
    sal_bonus = 8.0 if (sal_low and sal_low not in _PLACEHOLDER_SALARIES) else 0.0
    comp_bonus = 6.0 if item.company_canon else 0.0
    score_pts = max(0, min(100, item.score)) * 0.2

    total = audit_bonus + src_bonus + desc_bonus + sal_bonus + comp_bonus + score_pts
    return (round(total, 4), item.score, desc_len, -item.vid)


class _SparseClusterAwareDSU:
    """Разреженный Union-Find только для активных узлов с пересечением грейдов/спеков/стеков."""

    __slots__ = ("items", "parent", "size", "grades", "specs", "stacks", "companies")

    def __init__(self, items: dict[int, _VacItem]) -> None:
        self.items = items
        self.parent: dict[int, int] = {}
        self.size: dict[int, int] = {}
        self.grades: dict[int, set[str]] = {}
        self.specs: dict[int, set[str]] = {}
        self.stacks: dict[int, set[str]] = {}
        self.companies: dict[int, set[str]] = {}

    def _ensure(self, x: int) -> None:
        if x not in self.parent:
            it = self.items[x]
            self.parent[x] = x
            self.size[x] = 1
            self.grades[x] = set(it.grades)
            self.specs[x] = set(it.specs)
            self.stacks[x] = set(it.stacks)
            self.companies[x] = {it.company_core} if it.company_core else set()

    def find(self, x: int) -> int:
        p = self.parent
        root = x
        while p[root] != root:
            root = p[root]
        while p[x] != root:
            nxt = p[x]
            p[x] = root
            x = nxt
        return root

    def try_union(self, a: int, b: int, *, allow_diff_company: bool = False) -> bool:
        self._ensure(a)
        self._ensure(b)
        ra = self.find(a)
        rb = self.find(b)
        if ra == rb:
            return False
        if self.size[ra] + self.size[rb] > 15:
            return False
        if self.grades[ra] and self.grades[rb] and self.grades[ra].isdisjoint(self.grades[rb]):
            return False
        if self.specs[ra] and self.specs[rb] and self.specs[ra].isdisjoint(self.specs[rb]):
            return False
        if self.stacks[ra] and self.stacks[rb] and self.stacks[ra].isdisjoint(self.stacks[rb]):
            return False
        if (
            not allow_diff_company
            and self.companies[ra]
            and self.companies[rb]
            and self.companies[ra].isdisjoint(self.companies[rb])
        ):
            return False

        if self.size[ra] < self.size[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.size[ra] += self.size[rb]
        # Сужаем непустые множества до пересечения, исключая транзитивную склейку Junior ~ Middle ~ Senior
        self.grades[ra] = (
            (self.grades[ra] & self.grades[rb])
            if (self.grades[ra] and self.grades[rb])
            else (self.grades[ra] | self.grades[rb])
        )
        self.specs[ra] = (
            (self.specs[ra] & self.specs[rb])
            if (self.specs[ra] and self.specs[rb])
            else (self.specs[ra] | self.specs[rb])
        )
        self.stacks[ra] = (
            (self.stacks[ra] & self.stacks[rb])
            if (self.stacks[ra] and self.stacks[rb])
            else (self.stacks[ra] | self.stacks[rb])
        )
        self.companies[ra] |= self.companies[rb]
        return True


def _bucket_put(first: dict[Any, int], multi: dict[Any, list[int]], key: Any, idx: int) -> None:
    """Кладет idx в бакет key без аллокации списка, пока ключ встречается 1 раз."""
    prev = first.get(key)
    if prev is None:
        first[key] = idx
        return
    lst = multi.get(key)
    if lst is None:
        multi[key] = [prev, idx]
    else:
        lst.append(idx)


def compute_duplicate_clusters(vacancies: list[dict[str, Any]] | None) -> dict[int, dict[str, Any]]:
    """Находит кросс-площадочные дубли вакансий за O(N) и выбирает лучшую карточку в каждом кластере.

    Возвращает словарь только для вакансий с `duplicate_count >= 2`:
    `vacancy_id -> {"cluster_id", "duplicate_count", "recommended_id", "siblings"}`.
    """
    if not vacancies or isinstance(vacancies, (str, bytes, dict)):
        return {}

    # 1. Входная гигиена и дедупликация по int(id) (оставляем наиболее полную запись)
    by_id: dict[int, dict[str, Any]] = {}
    for raw in vacancies:
        if type(raw) is not dict and not isinstance(raw, dict):
            continue
        vid = _parse_id(raw.get("id"))
        if vid is None:
            continue
        prev = by_id.get(vid)
        if prev is None:
            by_id[vid] = raw
        else:
            prev_len = len(str(prev.get("description") or ""))
            cur_len = len(str(raw.get("description") or ""))
            if cur_len > prev_len or (
                cur_len == prev_len and _safe_int(raw.get("score")) > _safe_int(prev.get("score"))
            ):
                by_id[vid] = raw

    n = len(by_id)
    if n < 2:
        return {}

    sorted_ids = sorted(by_id.keys())
    raw_rows: list[dict[str, Any]] = [by_id[vid] for vid in sorted_ids]
    comp_pairs: list[tuple[str, str]] = [("", "")] * n

    comp_cache: dict[str, tuple[str, str]] = {}
    b0_ext_first: dict[str, int] = {}
    b0_ext_multi: dict[str, list[int]] = {}
    b0_url_first: dict[str, int] = {}
    b0_url_multi: dict[str, list[int]] = {}
    b1_first: dict[str, int] = {}
    b1_multi: dict[str, list[int]] = {}
    b3_first: dict[str, int] = {}
    b3_multi: dict[str, list[int]] = {}

    unknown_idxs: list[int] = []
    known_idxs: list[int] = []

    # Pass 1: сверхлёгкая индексация только по company, url, contacts
    for idx, vac in enumerate(raw_rows):
        raw_c = vac.get("company")
        company_raw = raw_c if type(raw_c) is str else str(raw_c or "")
        comp_pair = comp_cache.get(company_raw)
        if comp_pair is None:
            comp_pair = _normalize_company_pair(company_raw)
            comp_cache[company_raw] = comp_pair
        comp_pairs[idx] = comp_pair
        comp_canon, comp_core = comp_pair

        if comp_core:
            known_idxs.append(idx)
            _bucket_put(b1_first, b1_multi, comp_core, idx)
            if comp_canon != comp_core:
                _bucket_put(b1_first, b1_multi, comp_canon, idx)
        else:
            unknown_idxs.append(idx)

        raw_u = vac.get("url")
        url = raw_u if type(raw_u) is str else str(raw_u or "")
        raw_d = vac.get("description")
        description = raw_d if type(raw_d) is str else str(raw_d or "")

        if url or ("http" in description or "HTTP" in description or ".ru/" in description or ".kz/" in description):
            canon_url, ext_keys = _extract_canonical_url_and_ext(url, description)
            for ek in ext_keys:
                _bucket_put(b0_ext_first, b0_ext_multi, ek, idx)
            if canon_url:
                _bucket_put(b0_url_first, b0_url_multi, canon_url, idx)

        raw_ct = vac.get("contacts")
        if raw_ct or ("@" in description):
            contacts_raw = raw_ct if type(raw_ct) is str else str(raw_ct or "")
            raw_s = vac.get("source")
            source = raw_s if type(raw_s) is str else str(raw_s or "")
            for contact in _extract_personal_contacts(contacts_raw, description, source):
                _bucket_put(b3_first, b3_multi, contact, idx)

    # Ленивая сборка _VacItem только для записей, реально участвующих в кандидатных бакетах
    items: dict[int, _VacItem] = {}
    title_cache: dict[str, tuple[str, frozenset[str], frozenset[str], frozenset[str], frozenset[str]]] = {}
    src_cache: dict[str, str] = {}

    def _get_item(idx: int) -> _VacItem:
        it = items.get(idx)
        if it is not None:
            return it
        vac = raw_rows[idx]
        raw_t = vac.get("title")
        title_raw = raw_t if type(raw_t) is str else str(raw_t or "")
        t_parsed = title_cache.get(title_raw)
        if t_parsed is None:
            t_parsed = _parse_title(title_raw)
            title_cache[title_raw] = t_parsed
        title_canon, title_tokens, grades, specs, stacks = t_parsed

        raw_s = vac.get("source")
        source = raw_s if type(raw_s) is str else str(raw_s or "")
        s_grp = src_cache.get(source)
        if s_grp is None:
            s_grp = _source_group(source)
            src_cache[source] = s_grp

        raw_u = vac.get("url")
        raw_sal = vac.get("salary")
        raw_d = vac.get("description")
        comp_canon, comp_core = comp_pairs[idx]
        it = _VacItem(
            idx=idx,
            vid=sorted_ids[idx],
            source=source,
            source_group=s_grp,
            url=raw_u if type(raw_u) is str else str(raw_u or ""),
            salary_raw=raw_sal if type(raw_sal) is str else str(raw_sal or ""),
            score=_safe_int(vac.get("score"), 0),
            description=raw_d if type(raw_d) is str else str(raw_d or ""),
            audit_verdict="",
            company_canon=comp_canon,
            company_core=comp_core,
            title_canon=title_canon,
            title_tokens=title_tokens,
            grades=grades,
            specs=specs,
            stacks=stacks,
        )
        items[idx] = it
        return it

    # 2. Сбор уникальных пар-кандидатов за O(N) с битами: 1=B0_ext, 2=B1, 4=B1b/B2, 8=B3, 16=B0_url
    candidate_flags: dict[tuple[int, int], int] = {}

    def _add_pair(i: int, j: int, flag: int) -> None:
        if i == j:
            return
        pair = (i, j) if i < j else (j, i)
        candidate_flags[pair] = candidate_flags.get(pair, 0) | flag

    for idxs in b0_ext_multi.values():
        m = len(idxs)
        if m <= 20:
            for a_pos in range(m):
                ia = idxs[a_pos]
                for b_pos in range(a_pos + 1, m):
                    _add_pair(ia, idxs[b_pos], 1)

    for idxs in b0_url_multi.values():
        m = len(idxs)
        if m <= 12:
            for a_pos in range(m):
                ia = idxs[a_pos]
                for b_pos in range(a_pos + 1, m):
                    _add_pair(ia, idxs[b_pos], 16)

    for idxs in b1_multi.values():
        m = len(idxs)
        if m <= 24:
            for a_pos in range(m):
                ia = idxs[a_pos]
                for b_pos in range(a_pos + 1, m):
                    _add_pair(ia, idxs[b_pos], 2)
        else:
            # Дробим супербакет по (spec, stack), не теряя пары из-за min(title_tokens)
            sub_buckets: dict[tuple[str, str], list[int]] = defaultdict(list)
            for idx in idxs:
                it = _get_item(idx)
                sp = min(it.specs) if it.specs else ""
                st = min(it.stacks) if it.stacks else ""
                sub_buckets[(sp, st)].append(idx)
            for sub in sub_buckets.values():
                sm = len(sub)
                if sm < 2:
                    continue
                if sm <= 16:
                    for a_pos in range(sm):
                        ia = sub[a_pos]
                        for b_pos in range(a_pos + 1, sm):
                            _add_pair(ia, sub[b_pos], 2)
                else:
                    sub_sorted = sorted(sub, key=lambda k: (items[k].title_canon, items[k].vid))
                    for a_pos in range(sm):
                        ia = sub_sorted[a_pos]
                        end_pos = min(sm, a_pos + 8)
                        for b_pos in range(a_pos + 1, end_pos):
                            _add_pair(ia, sub_sorted[b_pos], 2)

    # B1b и B2 строятся раздельно для unknown_idxs и known_idxs (переполнение known не обнуляет бакет!)
    if unknown_idxs:
        b1b_unk: dict[str, list[int]] = defaultdict(list)
        b2_unk: dict[tuple[bytes, bytes], list[int]] = defaultdict(list)
        unk_title_words: set[bytes] = set()
        unk_anchor_words: set[bytes] = set()

        for idx in unknown_idxs:
            vac = raw_rows[idx]
            raw_t = vac.get("title")
            title_raw = raw_t if type(raw_t) is str else str(raw_t or "")
            t_parsed = title_cache.get(title_raw)
            if t_parsed is None:
                t_parsed = _parse_title(title_raw)
                title_cache[title_raw] = t_parsed
            if t_parsed[0] and len(t_parsed[1]) >= 2:
                b1b_unk[t_parsed[0]].append(idx)
                for tok in t_parsed[1]:
                    unk_title_words.add(tok.encode("cp1251", "replace"))
                for bt in title_raw.encode("cp1251", "replace").translate(_CP1251_DESC_TRANS).split():
                    if len(bt) >= 2:
                        unk_title_words.add(bt)

            raw_d = vac.get("description")
            desc = raw_d if type(raw_d) is str else str(raw_d or "")
            if len(desc) >= 55:
                for anchor in _fast_desc_anchors(desc):
                    b2_unk[anchor].append(idx)
                    unk_anchor_words.add(anchor[0])

        b1b_known: dict[str, list[int]] = {k: [] for k, v in b1b_unk.items() if len(v) <= 12}
        b2_known: dict[tuple[bytes, bytes], list[int]] = {k: [] for k, v in b2_unk.items() if len(v) <= 14}
        has_b1b = bool(b1b_known)
        has_b2 = bool(b2_known)

        for idx in known_idxs:
            vac = raw_rows[idx]
            if has_b1b:
                raw_t = vac.get("title")
                title_raw = raw_t if type(raw_t) is str else str(raw_t or "")
                t_parsed = title_cache.get(title_raw)
                if t_parsed is None:
                    t_bwords = title_raw.encode("cp1251", "replace").translate(_CP1251_DESC_TRANS).split()
                    if any(w in unk_title_words for w in t_bwords):
                        t_parsed = _parse_title(title_raw)
                        title_cache[title_raw] = t_parsed
                if t_parsed is not None:
                    k_list = b1b_known.get(t_parsed[0])
                    if k_list is not None and len(k_list) < 25:
                        k_list.append(idx)

            if has_b2:
                raw_d = vac.get("description")
                desc = raw_d if type(raw_d) is str else str(raw_d or "")
                if len(desc) >= 55:
                    head = desc[:280]
                    if "<" in head:
                        head = _HTML_TAG_RE.sub(" ", head)
                    words = head.encode("cp1251", "replace").translate(_CP1251_DESC_TRANS).split(None, 24)
                    if any(w in unk_anchor_words for w in words):
                        stop = _HR_STOP_CP1251
                        sig = [w for w in words if len(w) >= 5 and w not in stop]
                        if len(sig) >= 3:
                            a0 = (sig[0], sig[1])
                            bl0 = b2_known.get(a0)
                            if bl0 is not None and len(bl0) < 20:
                                bl0.append(idx)
                            w1 = b""
                            w2 = b""
                            l1 = 0
                            l2 = 0
                            for w in sig:
                                lw = len(w)
                                if lw > l1 and w != w1:
                                    w2, l2 = w1, l1
                                    w1, l1 = w, lw
                                elif lw > l2 and w != w1 and w != w2:
                                    w2, l2 = w, lw
                            if w1 and w2:
                                a1 = (w1, w2) if w1 <= w2 else (w2, w1)
                                if a1 != a0:
                                    bl1 = b2_known.get(a1)
                                    if bl1 is not None and len(bl1) < 20:
                                        bl1.append(idx)

        for key, u_list in b1b_unk.items():
            if len(u_list) > 12:
                continue
            for a_pos in range(len(u_list)):
                for b_pos in range(a_pos + 1, len(u_list)):
                    _add_pair(u_list[a_pos], u_list[b_pos], 4)
            k_list = b1b_known.get(key)
            if k_list and len(u_list) * len(k_list) <= 200:
                for iu in u_list:
                    for ik in k_list:
                        _add_pair(iu, ik, 4)

        for key, u_list in b2_unk.items():
            if len(u_list) > 14:
                continue
            for a_pos in range(len(u_list)):
                for b_pos in range(a_pos + 1, len(u_list)):
                    _add_pair(u_list[a_pos], u_list[b_pos], 4)
            k_list = b2_known.get(key)
            if k_list and len(u_list) * len(k_list) <= 200:
                for iu in u_list:
                    for ik in k_list:
                        _add_pair(iu, ik, 4)

    for idxs in b3_multi.values():
        m = len(idxs)
        if m <= 10:
            for a_pos in range(m):
                ia = idxs[a_pos]
                for b_pos in range(a_pos + 1, m):
                    _add_pair(ia, idxs[b_pos], 8)

    if not candidate_flags:
        return {}

    # 3. Ленивая верификация пар-кандидатов
    desc_cache: dict[int, set[bytes]] = {}
    sal_cache: dict[int, tuple[int | None, int | None] | None] = {}
    sal_str_cache: dict[tuple[str, str], tuple[int | None, int | None] | None] = {}

    def _get_desc_tokens(idx: int) -> set[bytes]:
        toks = desc_cache.get(idx)
        if toks is None:
            toks = _lazy_desc_tokens(items[idx].description)
            desc_cache[idx] = toks
        return toks

    def _get_sal_interval(idx: int) -> tuple[int | None, int | None] | None:
        if idx not in sal_cache:
            vac = raw_rows[idx]
            if vac.get("salary_min_norm") is not None or vac.get("salary_max_norm") is not None:
                sal_cache[idx] = _quick_salary_interval_rub(vac)
            else:
                skey = (items[idx].salary_raw, str(vac.get("salary_currency") or ""))
                if skey not in sal_str_cache:
                    sal_str_cache[skey] = _quick_salary_interval_rub(vac)
                sal_cache[idx] = sal_str_cache[skey]
        return sal_cache[idx]

    verified_edges: list[tuple[float, int, int, bool]] = []

    for (ia, ib), flags in candidate_flags.items():
        a = _get_item(ia)
        b = _get_item(ib)
        is_b0_ext = bool(flags & 1)
        is_b0_url = bool(flags & 16)
        is_b3 = bool(flags & 8)

        if a.grades and b.grades and a.grades.isdisjoint(b.grades):
            continue
        if a.specs and b.specs and a.specs.isdisjoint(b.specs):
            continue
        if a.stacks and b.stacks and a.stacks.isdisjoint(b.stacks):
            continue

        # Путь A1: точный внешний ID площадки (hh:12345, habr:9876, t.me/chan/42)
        if is_b0_ext:
            verified_edges.append((100.0, ia, ib, True))
            continue

        if _companies_conflict(a, b):
            continue

        same_comp = _companies_match(a, b)
        # Разные Telegram-каналы (tg:@chan1 vs tg:@chan2) считаются разными источниками
        if a.source_group == "telegram" and b.source_group == "telegram":
            a_src = a.source.strip().lower()
            b_src = b.source.strip().lower()
            same_source = bool(a_src and a_src == b_src)
        else:
            same_source = a.source_group == b.source_group and a.source_group != "unknown"
        t_sim = _title_dice(a, b)

        # Путь A2: совпал специфический канонический URL (с подтверждением заголовка/описания)
        if is_b0_url:
            if t_sim >= 0.60:
                verified_edges.append((95.0, ia, ib, False))
                continue
            da_u = _get_desc_tokens(ia)
            db_u = _get_desc_tokens(ib)
            min_u = min(len(da_u), len(db_u))
            if min_u >= 8 and (len(da_u & db_u) / min_u) >= 0.50:
                verified_edges.append((92.0, ia, ib, False))
                continue

        if same_source and (not same_comp or t_sim < 0.78):
            continue

        if _salaries_diverge(_get_sal_interval(ia), _get_sal_interval(ib)):
            continue

        da = _get_desc_tokens(ia)
        db = _get_desc_tokens(ib)
        min_tok = min(len(da), len(db))
        max_tok = max(len(da), len(db))
        inter = len(da & db) if min_tok > 0 else 0
        union = len(da) + len(db) - inter
        jaccard = (inter / union) if union > 0 else 0.0
        overlap = (inter / min_tok) if min_tok > 0 else 0.0
        is_asymmetric = min_tok >= 8 and (max_tok / min_tok) >= 2.5

        if same_source:
            if min_tok >= 10 and (jaccard >= 0.72 or (is_asymmetric and overlap >= 0.85)):
                verified_edges.append((70.0 + jaccard * 20.0, ia, ib, False))
            continue

        if same_comp:
            if t_sim >= 0.85:
                if min_tok >= 16:
                    if jaccard >= 0.20 or overlap >= 0.40 or (is_asymmetric and inter >= 6 and overlap >= 0.50):
                        verified_edges.append((85.0 + jaccard * 10.0, ia, ib, False))
                elif min_tok < 5:
                    if t_sim >= 0.88:
                        verified_edges.append((80.0, ia, ib, False))
                elif overlap >= 0.35 or inter >= 3:
                    verified_edges.append((82.0 + overlap * 5.0, ia, ib, False))
            elif t_sim >= 0.55:
                if (min_tok >= 10 and (jaccard >= 0.38 or overlap >= 0.58)) or (
                    is_asymmetric and inter >= 8 and overlap >= 0.65
                ):
                    verified_edges.append((65.0 + overlap * 15.0, ia, ib, False))
            elif min_tok >= 14 and (jaccard >= 0.62 or overlap >= 0.76):
                verified_edges.append((60.0 + jaccard * 15.0, ia, ib, False))
            continue

        if t_sim >= 0.60 and min_tok >= 10 and (jaccard >= 0.45 or (inter >= 8 and overlap >= 0.65)):
            verified_edges.append((55.0 + overlap * 15.0, ia, ib, False))
        elif min_tok >= 14 and (jaccard >= 0.65 or (inter >= 10 and overlap >= 0.75)):
            verified_edges.append((52.0 + overlap * 15.0, ia, ib, False))
        elif is_b3 and t_sim >= 0.70 and (min_tok < 5 or overlap >= 0.45):
            verified_edges.append((50.0 + overlap * 10.0, ia, ib, False))

    if not verified_edges:
        return {}

    # 4. Детерминированная сборка кластеров через разреженный Cluster-Aware DSU
    verified_edges.sort(key=lambda e: (-e[0], items[e[1]].vid, items[e[2]].vid))
    dsu = _SparseClusterAwareDSU(items)
    for _, ia, ib, allow_diff_comp in verified_edges:
        dsu.try_union(ia, ib, allow_diff_company=allow_diff_comp)

    groups: dict[int, list[_VacItem]] = defaultdict(list)
    for idx in dsu.parent:
        groups[dsu.find(idx)].append(items[idx])

    # 5. Формирование результата только для кластеров размера >= 2
    result: dict[int, dict[str, Any]] = {}
    for members in groups.values():
        if len(members) < 2:
            continue

        for m in members:
            m.audit_verdict = _extract_audit_verdict_fast(raw_rows[m.idx])

        ranked = sorted(members, key=_recommend_rank, reverse=True)
        recommended_id = ranked[0].vid
        member_ids_sorted = sorted(m.vid for m in members)
        cluster_hash = hashlib.blake2b(
            ",".join(str(x) for x in member_ids_sorted).encode("ascii"),
            digest_size=6,
        ).hexdigest()
        cluster_id = f"cl_{cluster_hash}"
        dup_count = len(members)

        sibling_payloads: list[dict[str, Any]] = [
            {
                "id": m.vid,
                "source": m.source,
                "url": m.url,
                "salary": m.salary_raw,
                "score": m.score,
            }
            for m in ranked
        ]

        for m in members:
            siblings = [dict(s) for s in sibling_payloads if s["id"] != m.vid]
            result[m.vid] = {
                "cluster_id": cluster_id,
                "duplicate_count": dup_count,
                "recommended_id": recommended_id,
                "siblings": siblings,
            }

    return result
