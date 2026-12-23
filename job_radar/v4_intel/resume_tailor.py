"""Быстрая рыночная аналитика по базе вакансий и честные рекомендации по усилению резюме."""

from __future__ import annotations

import json
import logging
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from job_radar.v4_intel.local_ollama_bridge import strip_think_blocks

logger = logging.getLogger(__name__)

MIN_SALARY_RUB = 10_000
MAX_SALARY_RUB = 1_500_000
DEMAND_MIN_SCORE = 45
DEFAULT_MATCHED_MIN_SCORE = 60

_CURRENCY_RATES: dict[str, float] = {
    "RUB": 1.0,
    "RUR": 1.0,
    "KZT": 0.19,
    "USD": 95.0,
    "EUR": 103.0,
    "BYN": 29.0,
    "UZS": 0.0075,
}

_PLACEHOLDER_SALARIES: frozenset[str] = frozenset(
    {"", "не указана", "не указано", "см. пост", "см. описание", "договорная", "по договоренности"}
)

# --- Строгий санитайзер длинных/средних тире (используется в resume_tailor и interview_copilot) ---

_HTML_DASH_ENTITIES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"&mdash;|&#8212;|&#x2014;", re.IGNORECASE), "\u2014"),
    (re.compile(r"&ndash;|&#8211;|&#x2013;", re.IGNORECASE), "\u2013"),
)
_DASH_CHARS = "\u2012\u2013\u2014\u2015\u2212\u2e3a\u2e3b\ufe58"
_SOFT_HYPHEN_DASH_RE = re.compile(r"[\u2010\u2011\ufe63\uff0d]")
_LIST_DASH_RE = re.compile(rf"^(\s*)[{_DASH_CHARS}]\s*")
_LABEL_DASH_RE = re.compile(
    rf"^(\s*(?:Вопрос|Ответ|Пробел|Риск|Цель|Фокус|Итог|Совет|Рекомендация|Шаг\s*\d+))\s*[{_DASH_CHARS}]\s+",
    re.IGNORECASE,
)
_NUM_RANGE_DASH_RE = re.compile(rf"(\d)\s*[{_DASH_CHARS}]\s*(\d)")
_TIGHT_WORD_DASH_RE = re.compile(rf"([A-Za-zА-Яа-яЁё0-9])[{_DASH_CHARS}]([A-Za-zА-Яа-яЁё0-9])")
_ANY_DASH_RE = re.compile(rf"\s*[{_DASH_CHARS}]\s*")


def sanitize_dashes(text: Any) -> str:
    """Убирает длинные и средние тире (U+2014, U+2013 и аналоги), заменяя их на `-` или `:`."""
    if text is None:
        return ""
    cleaned = str(text).replace("\r\n", "\n").replace("\r", "\n")
    if not cleaned:
        return ""

    if "&" in cleaned:
        for ent_re, repl in _HTML_DASH_ENTITIES:
            cleaned = ent_re.sub(repl, cleaned)

    cleaned = _SOFT_HYPHEN_DASH_RE.sub("-", cleaned)

    out_lines: list[str] = []
    for ln in cleaned.splitlines():
        ln = _LIST_DASH_RE.sub(r"\1- ", ln)
        ln = _LABEL_DASH_RE.sub(r"\1: ", ln)
        ln = _NUM_RANGE_DASH_RE.sub(r"\1-\2", ln)
        ln = _TIGHT_WORD_DASH_RE.sub(r"\1-\2", ln)
        ln = _ANY_DASH_RE.sub(" - ", ln)
        ln = re.sub(r"[ \t]{2,}", " ", ln).strip()
        out_lines.append(ln)

    res = "\n".join(out_lines).strip()
    return re.sub(r"\n{3,}", "\n\n", res)


def sanitize_dashes_deep(obj: Any) -> Any:
    """Рекурсивно применяет `sanitize_dashes` ко всем строкам внутри dict/list."""
    if isinstance(obj, str):
        return sanitize_dashes(obj)
    if isinstance(obj, list):
        return [sanitize_dashes_deep(x) for x in obj]
    if isinstance(obj, dict):
        return {k: sanitize_dashes_deep(v) for k, v in obj.items()}
    return obj


# --- Универсальный извлекатель фактов профиля (ProfileConfig, dict, Mapping, sqlite3.Row) ---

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


def to_plain_dict(obj: Any) -> dict[str, Any]:
    """Безопасно конвертирует dict, Mapping, sqlite3.Row или Pydantic-модель в обычный словарь."""
    if obj is None:
        return {}
    if type(obj) is dict:
        return dict(obj)
    if isinstance(obj, Mapping):
        return dict(obj)
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        try:
            dumped = obj.model_dump(mode="python")
            if isinstance(dumped, dict):
                return dumped
        except Exception:
            pass
    if hasattr(obj, "keys") and callable(obj.keys):
        try:
            return {k: obj[k] for k in obj.keys()}
        except Exception:
            pass
    if hasattr(obj, "__dict__"):
        try:
            return dict(vars(obj))
        except Exception:
            pass
    return {}


def _coerce_str_list(raw: Any, *, split_commas: bool = False) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    if isinstance(raw, (tuple, set)):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    if isinstance(raw, str):
        txt = raw.strip()
        if not txt:
            return []
        if txt.startswith("["):
            try:
                parsed = json.loads(txt)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x or "").strip()]
            except Exception:
                pass
        chunks = re.split(r"[\n,]+", txt) if split_commas else txt.splitlines()
        return [ln.strip(" -•*\t") for ln in chunks if ln.strip(" -•*\t")]
    return []


def _parse_json_or_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    if isinstance(raw, Mapping):
        return dict(raw)
    if hasattr(raw, "model_dump") and callable(raw.model_dump):
        try:
            d = raw.model_dump(mode="python")
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    if isinstance(raw, str):
        txt = raw.strip()
        if txt.startswith("{"):
            try:
                parsed = json.loads(txt)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                return {}
    return {}


def _parse_languages(raw_direct: Any, raw_json: Any = None) -> dict[str, str]:
    src = raw_direct if raw_direct else raw_json
    if not src:
        return {}
    parsed_dict = _parse_json_or_dict(src)
    if parsed_dict:
        return {
            str(k).strip().lower(): str(v).strip()
            for k, v in parsed_dict.items()
            if str(k or "").strip() and str(v or "").strip()
        }
    out: dict[str, str] = {}
    for line in _coerce_str_list(src):
        for sep in (":", "\u2014", "\u2013", " - "):
            if sep in line:
                k_part, v_part = line.split(sep, 1)
                k = k_part.strip().lower()
                v = v_part.strip()
                if k and v:
                    out[k] = v
                break
    return out


def extract_profile_facts(profile: Any) -> dict[str, Any]:
    """Нормализует профиль кандидата (ProfileConfig / dict / SQLite-row) в единую структуру фактов."""
    p = to_plain_dict(profile)

    tiers_raw = _parse_json_or_dict(p.get("skill_tiers")) or _parse_json_or_dict(p.get("skill_tiers_json"))
    facts_raw = _parse_json_or_dict(p.get("facts")) or _parse_json_or_dict(p.get("facts_json"))
    search_raw = _parse_json_or_dict(p.get("search"))
    scoring_raw = _parse_json_or_dict(p.get("scoring"))

    hands_on = _coerce_str_list(tiers_raw.get("hands_on_experience"))
    ai_stack = _coerce_str_list(tiers_raw.get("ai_assisted_stack"))
    hard_no = _coerce_str_list(tiers_raw.get("hard_no_claims"))

    extra_tier_skills: list[str] = []
    if tiers_raw:
        for t_key, t_val in tiers_raw.items():
            k_low = str(t_key).strip().lower()
            if k_low in ("hands_on_experience", "ai_assisted_stack", "hard_no_claims"):
                continue
            if any(neg_k in k_low for neg_k in ("hard_no", "no_claim", "forbid", "exclude")):
                hard_no.extend(_coerce_str_list(t_val))
            else:
                extra_tier_skills.extend(_coerce_str_list(t_val, split_commas=True))
    elif p.get("skill_tiers") and not isinstance(p.get("skill_tiers"), Mapping):
        extra_tier_skills.extend(_coerce_str_list(p.get("skill_tiers"), split_commas=True))
    if p.get("skills"):
        extra_tier_skills.extend(_coerce_str_list(p.get("skills"), split_commas=True))

    confirmed_skills = _coerce_str_list(facts_raw.get("confirmed_skills"))
    confirmed_domains = _coerce_str_list(facts_raw.get("confirmed_domains"))
    experience_breakdown = _coerce_str_list(facts_raw.get("experience_breakdown"))
    not_claimed_domains = _coerce_str_list(facts_raw.get("not_claimed_domains"))
    projects_brief = _coerce_str_list(facts_raw.get("projects_brief"))

    languages = _parse_languages(p.get("languages"), p.get("languages_json"))
    en_level = ""
    for k, v in languages.items():
        if k in ("en", "eng") or k.startswith(("english", "английск")):
            en_level = v
            break
    en_low = en_level.lower().replace("ё", "е")
    en_is_non_fluent = False
    if en_low:
        looks_fluent = any(
            tok in en_low for tok in ("c1", "c2", "с1", "с2", "native", "родной", "fluent", "свободно владею")
        )
        has_neg = any(tok in en_low for tok in ("не свободн", "не c1", "не с1", "не fluent"))
        if not looks_fluent or has_neg:
            en_is_non_fluent = any(
                tok in en_low
                for tok in (
                    "a1",
                    "a2",
                    "b1",
                    "b2",
                    "intermediate",
                    "elementary",
                    "beginner",
                    "техническ",
                    "начальн",
                    "средн",
                    "словар",
                    "переводчик",
                    "базов",
                    "чтение",
                    "с ии",
                    "не свободн",
                )
            )

    excluded_projects = _coerce_str_list(
        p.get("excluded_projects_for_letters") or p.get("excluded_projects_json"),
        split_commas=True,
    )
    non_target_roles = _coerce_str_list(p.get("non_target_roles") or p.get("non_target_roles_json"))
    deal_breakers = _coerce_str_list(p.get("deal_breakers"))
    must_have = _coerce_str_list(p.get("must_have"))
    nice_to_have = _coerce_str_list(p.get("nice_to_have"))

    raw_queries = [
        *_coerce_str_list(search_raw.get("queries")),
        *_coerce_str_list(p.get("queries")),
        *_coerce_str_list(p.get("search_queries")),
    ]
    queries: list[str] = []
    seen_queries_low: set[str] = set()
    for q_item in raw_queries:
        ql = q_item.lower()
        if ql not in seen_queries_low:
            seen_queries_low.add(ql)
            queries.append(q_item)

    fulltext_queries = [
        *_coerce_str_list(search_raw.get("fulltext_queries")),
        *_coerce_str_list(p.get("fulltext_queries")),
    ]
    tg_keywords = [
        *_coerce_str_list(search_raw.get("tg_keywords")),
        *_coerce_str_list(p.get("tg_keywords")),
    ]
    stop_words_title = _coerce_str_list(search_raw.get("stop_words_title") or p.get("stop_words_title"))

    raw_min_score = p.get("min_score")
    if raw_min_score is None:
        raw_min_score = scoring_raw.get("min_score")
    min_score = (
        _safe_int(raw_min_score, DEFAULT_MATCHED_MIN_SCORE)
        if raw_min_score is not None
        else DEFAULT_MATCHED_MIN_SCORE
    )
    min_score = max(0, min(100, min_score))

    bio = str(p.get("bio") or p.get("about") or "").strip()
    resume_summary = str(p.get("resume_summary") or p.get("summary") or "").strip()
    custom_instructions = str(p.get("custom_instructions") or "").strip()
    projects_bank = str(p.get("projects_bank") or "").strip()
    real_cases = str(p.get("real_cases") or "").strip()
    honesty_rules = str(p.get("honesty_rules") or "").strip()
    salary_expectation = str(p.get("salary_expectation") or "").strip()
    name = str(p.get("name") or "").strip()
    role = str(p.get("role") or p.get("target_role") or name or "").strip()

    excluded_low = [x.lower() for x in excluded_projects if x]
    raw_cases = [
        *_coerce_str_list(projects_bank),
        *_coerce_str_list(real_cases),
        *projects_brief,
    ]
    cases: list[str] = []
    seen_c: set[str] = set()
    for c in raw_cases:
        low_c = c.lower()
        if any(ex in low_c for ex in excluded_low):
            continue
        if low_c not in seen_c:
            seen_c.add(low_c)
            cases.append(c)

    return {
        "name": name,
        "role": role,
        "bio": bio,
        "resume_summary": resume_summary,
        "custom_instructions": custom_instructions,
        "hands_on_experience": hands_on,
        "ai_assisted_stack": ai_stack,
        "extra_tier_skills": extra_tier_skills,
        "hard_no_claims": hard_no,
        "confirmed_skills": confirmed_skills,
        "confirmed_domains": confirmed_domains,
        "experience_breakdown": experience_breakdown,
        "not_claimed_domains": not_claimed_domains,
        "cases": cases,
        "languages": languages,
        "en_level": en_level,
        "en_is_non_fluent": en_is_non_fluent,
        "excluded_projects": excluded_projects,
        "non_target_roles": non_target_roles,
        "deal_breakers": deal_breakers,
        "must_have": must_have,
        "nice_to_have": nice_to_have,
        "honesty_rules": honesty_rules,
        "salary_expectation": salary_expectation,
        "queries": queries,
        "fulltext_queries": fulltext_queries,
        "tg_keywords": tg_keywords,
        "stop_words_title": stop_words_title,
        "min_score": min_score,
    }


# --- Сверхбыстрый однопроходный извлекатель навыков (< 20 мс на 2000 полных описаний) ---

def _build_cp1251_skill_trans() -> bytes:
    """Строит C-таблицу cp1251: A-Z->a-z, А-Я->а-я, Ё/ё->е, сохраняет a-zа-я0-9+#, остальное->пробел."""
    tbl = bytearray(b" " * 256)
    for code in range(ord("a"), ord("z") + 1):
        tbl[code] = code
    for code in range(ord("A"), ord("Z") + 1):
        tbl[code] = code + 32
    for code in range(ord("0"), ord("9") + 1):
        tbl[code] = code
    for ch in (b"+", b"#"):
        tbl[ch[0]] = ch[0]
    for code in range(0xE0, 0x100):  # а-я
        tbl[code] = code
    for code in range(0xC0, 0xE0):  # А-Я -> а-я
        tbl[code] = code + 0x20
    tbl[0xA8] = 0xE5  # Ё -> е
    tbl[0xB8] = 0xE5  # ё -> е
    return bytes(tbl)


_CP1251_SKILL_TRANS = _build_cp1251_skill_trans()


def _enc(word: str) -> bytes:
    return word.encode("cp1251")


_ASCII_SINGLE_MAP: dict[bytes, str] = {
    b"python": "Python",
    b"python3": "Python",
    b"sql": "SQL",
    b"postgresql": "PostgreSQL",
    b"postgres": "PostgreSQL",
    b"psql": "PostgreSQL",
    b"mysql": "MySQL",
    b"mariadb": "MySQL",
    b"sqlite": "SQLite",
    b"sqlite3": "SQLite",
    b"mongodb": "MongoDB",
    b"mongo": "MongoDB",
    b"redis": "Redis",
    b"clickhouse": "ClickHouse",
    b"elasticsearch": "Elasticsearch",
    b"docker": "Docker",
    b"kubernetes": "Kubernetes",
    b"k8s": "Kubernetes",
    b"linux": "Linux",
    b"ubuntu": "Linux",
    b"debian": "Linux",
    b"git": "Git",
    b"github": "Git",
    b"gitlab": "Git",
    b"cicd": "CI/CD",
    b"fastapi": "FastAPI",
    b"django": "Django",
    b"drf": "Django",
    b"flask": "Flask",
    b"aiohttp": "aiohttp",
    b"sqlalchemy": "SQLAlchemy",
    b"pydantic": "Pydantic",
    b"celery": "Celery",
    b"asyncio": "Asyncio",
    b"pandas": "Pandas",
    b"numpy": "NumPy",
    b"pytorch": "PyTorch",
    b"tensorflow": "TensorFlow",
    b"sklearn": "Scikit-learn",
    b"airflow": "Airflow",
    b"dbt": "dbt",
    b"spark": "Apache Spark",
    b"pyspark": "Apache Spark",
    b"kafka": "Kafka",
    b"rabbitmq": "RabbitMQ",
    b"grpc": "gRPC",
    b"graphql": "GraphQL",
    b"rest": "REST API",
    b"restful": "REST API",
    b"openapi": "REST API",
    b"swagger": "REST API",
    b"javascript": "JavaScript",
    b"js": "JavaScript",
    b"typescript": "TypeScript",
    b"ts": "TypeScript",
    b"react": "React",
    b"reactjs": "React",
    b"nextjs": "Next.js",
    b"vue": "Vue.js",
    b"vuejs": "Vue.js",
    b"nuxt": "Vue.js",
    b"angular": "Angular",
    b"nodejs": "Node.js",
    b"express": "Node.js",
    b"nestjs": "Node.js",
    b"html": "HTML/CSS",
    b"html5": "HTML/CSS",
    b"css": "HTML/CSS",
    b"css3": "HTML/CSS",
    b"tailwind": "Tailwind CSS",
    b"tailwindcss": "Tailwind CSS",
    b"java": "Java",
    b"spring": "Spring",
    b"springboot": "Spring",
    b"kotlin": "Kotlin",
    b"golang": "Go",
    b"c++": "C++",
    b"cpp": "C++",
    b"c#": "C#",
    b"csharp": "C#",
    b"dotnet": ".NET",
    b"aspnet": ".NET",
    b"php": "PHP",
    b"laravel": "Laravel",
    b"symfony": "Symfony",
    b"ruby": "Ruby",
    b"rails": "Ruby",
    b"rust": "Rust",
    b"swift": "Swift",
    b"flutter": "Flutter",
    b"dart": "Flutter",
    b"1c": "1С",
    b"bitrix": "1С-Битрикс",
    b"playwright": "Playwright",
    b"selenium": "Selenium",
    b"pytest": "Pytest",
    b"qa": "QA",
    b"postman": "Postman",
    b"terraform": "Terraform",
    b"ansible": "Ansible",
    b"aws": "AWS",
    b"gcp": "GCP",
    b"azure": "Azure",
    b"nginx": "Nginx",
    b"prometheus": "Prometheus",
    b"grafana": "Grafana",
    b"tableau": "Tableau",
    b"excel": "Excel",
    b"openpyxl": "Excel",
    b"llm": "LLM / AI",
    b"ai": "LLM / AI",
    b"openai": "OpenAI API",
    b"chatgpt": "LLM / AI",
    b"langchain": "LangChain",
    b"llamaindex": "LlamaIndex",
    b"rag": "RAG",
    b"n8n": "n8n",
    b"aiogram": "Telegram Bot",
    b"telebot": "Telegram Bot",
    b"telethon": "Telegram Bot",
    b"pyrogram": "Telegram Bot",
    b"beautifulsoup": "Парсинг",
    b"bs4": "Парсинг",
    b"scrapy": "Парсинг",
    b"powershell": "PowerShell",
    b"bash": "Bash",
    b"jira": "Jira",
    b"figma": "Figma",
    b"seo": "SEO",
    b"crm": "CRM",
    b"ffmpeg": "FFmpeg",
    b"blender": "Blender",
    b"comfyui": "ComfyUI",
    b"photoshop": "Photoshop",
    b"powerbi": "Power BI",
    _enc("1с"): "1С",
    _enc("битрикс"): "1С-Битрикс",
    _enc("битрикс24"): "1С-Битрикс",
    _enc("битрикса"): "1С-Битрикс",
    _enc("питон"): "Python",
    _enc("питона"): "Python",
    _enc("питоне"): "Python",
    _enc("постгрес"): "PostgreSQL",
    _enc("постгреса"): "PostgreSQL",
    _enc("докер"): "Docker",
    _enc("докера"): "Docker",
    _enc("докере"): "Docker",
    _enc("докером"): "Docker",
    _enc("кубернетес"): "Kubernetes",
    _enc("кубер"): "Kubernetes",
    _enc("парсинг"): "Парсинг",
    _enc("парсинга"): "Парсинг",
    _enc("парсер"): "Парсинг",
    _enc("парсера"): "Парсинг",
    _enc("парсеров"): "Парсинг",
    _enc("парсеры"): "Парсинг",
    _enc("скрапинг"): "Парсинг",
    _enc("скрапинга"): "Парсинг",
    _enc("нейросети"): "LLM / AI",
    _enc("нейросетей"): "LLM / AI",
    _enc("нейросетями"): "LLM / AI",
    _enc("нейросеть"): "LLM / AI",
    _enc("ии"): "LLM / AI",
    _enc("эксель"): "Excel",
    _enc("экселя"): "Excel",
    _enc("экселе"): "Excel",
    _enc("дашборд"): "BI / Дашборды",
    _enc("дашборды"): "BI / Дашборды",
    _enc("дашбордов"): "BI / Дашборды",
    _enc("дашбордами"): "BI / Дашборды",
}

_ASCII_SKILL_KEYS: frozenset[bytes] = frozenset(_ASCII_SINGLE_MAP.keys())

_ASCII_MULTIWORD_TRIGGERS: dict[bytes, tuple[tuple[bytes, bytes, str], ...]] = {
    b"ci": ((b"cd", b"ci cd", "CI/CD"),),
    b"ux": ((b"ui", b"ux ui", "UX/UI"),),
    b"ui": ((b"ux", b"ui ux", "UX/UI"),),
    b"a": ((b"b", b"a b", "A/B-тестирование"),),
    b"power": ((b"bi", b"power bi", "Power BI"),),
    b"next": ((b"js", b"next js", "Next.js"),),
    b"node": ((b"js", b"node js", "Node.js"),),
    b"vue": ((b"js", b"vue js", "Vue.js"),),
    b"rest": ((b"api", b"rest api", "REST API"),),
    b"machine": ((b"learning", b"machine learning", "Machine Learning"),),
    b"deep": ((b"learning", b"deep learning", "Deep Learning"),),
    b"data": ((b"science", b"data science", "Data Science"),),
    b"prompt": ((b"engineering", b"prompt engineering", "Prompt Engineering"),),
    b"google": (
        (b"sheets", b"google sheets", "Google Sheets"),
        (b"analytics", b"google analytics", "Google Analytics"),
    ),
    b"active": ((b"directory", b"active directory", "Active Directory"),),
    b"after": ((b"effects", b"after effects", "After Effects"),),
    b"premiere": ((b"pro", b"premiere pro", "Premiere Pro"),),
    b"davinci": ((b"resolve", b"davinci resolve", "DaVinci Resolve"),),
    b"make": ((b"com", b"make com", "Make.com"),),
    b"telegram": (
        (b"bot", b"telegram bot", "Telegram Bot"),
        (b"api", b"telegram api", "Telegram Bot"),
    ),
    b"spring": ((b"boot", b"spring boot", "Spring"),),
    b"scikit": ((b"learn", b"scikit learn", "Scikit-learn"),),
    _enc("гугл"): (
        (_enc("таблицы"), _enc("гугл таблицы"), "Google Sheets"),
        (_enc("таблиц"), _enc("гугл таблиц"), "Google Sheets"),
        (_enc("таблицами"), _enc("гугл таблицами"), "Google Sheets"),
    ),
    _enc("яндекс"): (
        (_enc("директ"), _enc("яндекс директ"), "Яндекс Директ"),
        (_enc("директа"), _enc("яндекс директа"), "Яндекс Директ"),
        (_enc("директе"), _enc("яндекс директе"), "Яндекс Директ"),
    ),
    _enc("телеграм"): (
        (_enc("бот"), _enc("телеграм бот"), "Telegram Bot"),
        (_enc("бота"), _enc("телеграм бота"), "Telegram Bot"),
        (_enc("ботов"), _enc("телеграм ботов"), "Telegram Bot"),
        (_enc("боты"), _enc("телеграм боты"), "Telegram Bot"),
    ),
}
_ASCII_MULTI_FIRST_KEYS: frozenset[bytes] = frozenset(_ASCII_MULTIWORD_TRIGGERS.keys())


def _build_canon_to_aliases() -> dict[str, set[str]]:
    """Строит обратную карту `каноническое имя навыка -> множество всех синонимов` для Anti-Lying Guard."""
    rev: dict[str, set[str]] = {}
    for b_tok, canon in _ASCII_SINGLE_MAP.items():
        rev.setdefault(canon, {canon.lower()}).add(b_tok.decode("cp1251"))
    for _, triples in _ASCII_MULTIWORD_TRIGGERS.items():
        for _, phrase, canon in triples:
            rev.setdefault(canon, {canon.lower()}).add(phrase.decode("cp1251"))
    rev.setdefault("Go", set()).update({"go", "golang"})
    return rev


_CANON_TO_ALIASES: dict[str, set[str]] = _build_canon_to_aliases()

_GO_LANG_RE = re.compile(
    r"(?:(?<![A-Za-zА-Яа-яЁё0-9])Go(?=\s*(?:[/,|+]|developer|engineer|backend|lang|разработ|программист|бэкенд|\d))|"
    r"(?:на|стек|stack|язык|language|backend|developer)\s+Go(?![A-Za-z0-9]))"
)

_BIO_NEGATION_RE = re.compile(
    r"(?:\bнет\b|\bне\s+имею\b|\bне\s+владею\b|\bне\s+знаю\b|\bне\s+работал\w*\b|"
    r"\bбез\s+опыта\b|\bне\s+заявля\w*\b|\bотсутству\w*\b|\bкроме\b|\bисключая\b)",
    re.IGNORECASE,
)

# Оговорки способа работы («руками с нуля без ИИ»), которые ограничивают уровень, но не отрицают сам стек с ИИ
_WITHOUT_AI_QUALIFIER_RE = re.compile(
    r"\bбез\s+(?:помощи\s+)?(?:ии|ai|llm|нейросет\w*)\b",
    re.IGNORECASE,
)
_MANUAL_SCRATCH_QUALIFIER_RE = re.compile(
    r"(?:руками\s+с\s+нуля|с\s+нуля\s+руками|\bбез\s+(?:помощи\s+)?(?:ии|ai|llm|нейросет\w*)\b)",
    re.IGNORECASE,
)
_MS_SQL_SERVER_RE = re.compile(r"\bms\s+sql\b", re.IGNORECASE)

# Синонимы для честной проверки in_profile по границам слов (включая части составных навыков через '/')
_SKILL_PROFILE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "llm": (
        "llm",
        "llm api",
        "large language model",
        "large language models",
        "openai",
        "openai api",
        "chatgpt",
        "gpt",
        "claude",
        "gemini",
        "mistral",
        "ollama",
        "языковые модели",
    ),
    "llm api": ("llm", "llm api", "openai", "openai api", "claude", "gemini"),
    "ai": ("ai", "ии", "нейросеть", "нейросети", "нейросетей", "нейросетями", "искусственный интеллект"),
    "ии": ("ии", "ai", "нейросеть", "нейросети", "нейросетей", "нейросетями", "искусственный интеллект"),
    "llm / ai": (
        "llm",
        "llm api",
        "ai",
        "ии",
        "chatgpt",
        "openai",
        "openai api",
        "нейросеть",
        "нейросети",
        "нейросетей",
        "нейросетями",
        "искусственный интеллект",
    ),
    "sql": (
        "sql",
        "sqlite",
        "sqlite3",
        "postgresql",
        "postgres",
        "psql",
        "постгрес",
        "постгреса",
        "mysql",
        "mariadb",
        "clickhouse",
        "sqlalchemy",
    ),
    "sqlite": ("sqlite", "sqlite3"),
    "postgresql": ("postgresql", "postgres", "psql", "постгрес", "постгреса"),
    "ci": ("ci", "cicd", "ci cd", "github actions", "gitlab ci", "jenkins", "teamcity"),
    "cd": ("cd", "cicd", "ci cd", "github actions", "gitlab ci", "jenkins"),
    "ci/cd": ("cicd", "ci cd", "ci", "cd", "github actions", "gitlab ci", "jenkins", "teamcity"),
    "ci / cd": ("cicd", "ci cd", "ci", "cd", "github actions", "gitlab ci", "jenkins", "teamcity"),
    "rest api": ("rest api", "rest", "restful", "openapi", "swagger"),
    "linux": ("linux", "линукс", "альт линукс", "ubuntu", "debian"),
    "html": ("html", "html5"),
    "css": ("css", "css3", "tailwind", "tailwindcss"),
    "ux": ("ux", "ux ui", "ui ux", "figma"),
    "ui": ("ui", "ux ui", "ui ux", "figma"),
    "bi": ("bi", "power bi", "powerbi", "tableau"),
    "дашборды": ("дашборд", "дашборды", "дашбордов", "дашбордами", "power bi", "powerbi", "tableau"),
}
_PROFILE_WORD_TOKEN_RE = re.compile(r"[a-zа-я0-9+#]+")
_PROFILE_TECH_TOKEN_RE = re.compile(r"[a-zа-я0-9+#.]+")


def _extract_positive_sentences(*texts: str) -> list[str]:
    parts: list[str] = []
    for txt in texts:
        if not txt:
            continue
        for sent in re.split(r"[.!?\n;]+", txt):
            s = sent.strip()
            if s and not _BIO_NEGATION_RE.search(s):
                parts.append(s)
    return parts


def _collect_positive_profile_chunks(pf: dict[str, Any]) -> list[str]:
    """Собирает все позитивные поля профиля (skill_tiers, resume_summary/bio, search_queries, role и факты)."""
    return [
        *pf.get("hands_on_experience", ()),
        *pf.get("ai_assisted_stack", ()),
        *pf.get("extra_tier_skills", ()),
        *pf.get("confirmed_skills", ()),
        *pf.get("confirmed_domains", ()),
        *pf.get("experience_breakdown", ()),
        *pf.get("cases", ()),
        *pf.get("must_have", ()),
        *pf.get("nice_to_have", ()),
        *_extract_positive_sentences(
            pf.get("bio", ""),
            pf.get("resume_summary", ""),
            pf.get("custom_instructions", ""),
        ),
        *pf.get("queries", ()),
        *pf.get("fulltext_queries", ()),
        *pf.get("tg_keywords", ()),
        pf.get("role", ""),
        pf.get("name", ""),
    ]


def _build_strict_hard_no_lines(pf: dict[str, Any]) -> list[str]:
    """Отбирает безусловные запреты навыков (исключая оговорки «руками с нуля без ИИ» и узкий MS SQL Server)."""
    out: list[str] = []
    for raw_line in (*pf.get("hard_no_claims", ()), *pf.get("not_claimed_domains", ())):
        if not raw_line or _MANUAL_SCRATCH_QUALIFIER_RE.search(raw_line):
            continue
        cleaned = _WITHOUT_AI_QUALIFIER_RE.sub(" ", raw_line)
        cleaned = _MS_SQL_SERVER_RE.sub("mssqlserver", cleaned)
        if cleaned.strip():
            out.append(cleaned)
    return out


def extract_canonical_skills(text: str, *, cyr_limit: int = 500) -> set[str]:
    """Сверхбыстро извлекает каноническое множество навыков (EN + RU за один cp1251 C-проход)."""
    if not text:
        return set()

    _ = cyr_limit
    found: set[str] = set()
    btxt = text.encode("cp1251", "replace").translate(_CP1251_SKILL_TRANS)
    raw_tokens = btxt.split()
    words = set(raw_tokens)

    for tok in words & _ASCII_SKILL_KEYS:
        found.add(_ASCII_SINGLE_MAP[tok])

    multi_hits = words & _ASCII_MULTI_FIRST_KEYS
    if multi_hits:
        normalized_space: bytes | None = None
        for first_tok in multi_hits:
            for second_tok, phrase, canon in _ASCII_MULTIWORD_TRIGGERS[first_tok]:
                if second_tok not in words or canon in found:
                    continue
                if normalized_space is None:
                    normalized_space = b" " + b" ".join(raw_tokens) + b" "
                if (b" " + phrase + b" ") in normalized_space:
                    found.add(canon)

    if "Go" in text and "Go" not in found and _GO_LANG_RE.search(text):
        found.add("Go")

    return found


def extract_profile_skill_sets(pf: dict[str, Any]) -> tuple[set[str], set[str], set[str]]:
    """Возвращает (hands_on_skills, other_positive_skills, hard_no_skills) с приоритетом безусловных hard_no."""
    strict_hard_no_blob = "\n".join(_build_strict_hard_no_lines(pf))
    hard_no_set = extract_canonical_skills(strict_hard_no_blob, cyr_limit=0)

    hands_on_set = extract_canonical_skills("\n".join(pf.get("hands_on_experience", ())), cyr_limit=0) - hard_no_set

    other_pos_chunks = [
        *pf.get("ai_assisted_stack", ()),
        *pf.get("extra_tier_skills", ()),
        *pf.get("confirmed_skills", ()),
        *pf.get("confirmed_domains", ()),
        *pf.get("experience_breakdown", ()),
        *pf.get("cases", ()),
        *pf.get("must_have", ()),
        *pf.get("nice_to_have", ()),
        *_extract_positive_sentences(
            pf.get("bio", ""),
            pf.get("resume_summary", ""),
            pf.get("custom_instructions", ""),
        ),
        *pf.get("queries", ()),
        *pf.get("fulltext_queries", ()),
        *pf.get("tg_keywords", ()),
        pf.get("role", ""),
        pf.get("name", ""),
    ]
    other_pos_set = extract_canonical_skills("\n".join(other_pos_chunks), cyr_limit=0) - hard_no_set
    return hands_on_set, other_pos_set, hard_no_set


def _build_profile_skill_matcher(
    pf: dict[str, Any],
    hands_on_set: set[str],
    other_pos_set: set[str],
    hard_no_set: set[str],
) -> dict[str, Any]:
    """Индексирует все поля профиля по границам слов для точной проверки составных навыков и синонимов."""
    pos_blob = "\n".join(x for x in _collect_positive_profile_chunks(pf) if x)
    low_blob = pos_blob.lower().replace("ё", "е")

    word_seq = _PROFILE_WORD_TOKEN_RE.findall(low_blob)
    word_tokens: set[str] = set(word_seq)
    for tech_tok in _PROFILE_TECH_TOKEN_RE.findall(low_blob):
        stripped = tech_tok.strip(".")
        if stripped:
            word_tokens.add(stripped)

    strict_no_blob = "\n".join(_build_strict_hard_no_lines(pf)).lower().replace("ё", "е")
    strict_no_tokens = {
        tok
        for tok in _PROFILE_WORD_TOKEN_RE.findall(strict_no_blob)
        if tok not in _HARD_NO_STOPWORDS and (len(tok) >= 3 or tok in _SHORT_TECH_WHITELIST)
    }

    return {
        "positive_canon": (hands_on_set | other_pos_set) - hard_no_set,
        "hard_no_canon": hard_no_set,
        "hard_no_tokens": strict_no_tokens,
        "word_tokens": word_tokens,
        "norm_space": f" {' '.join(word_seq)} " if word_seq else "",
        "raw_positive": pos_blob,
    }


def is_skill_in_profile(skill_name: str, profile_or_matcher: dict[str, Any] | Any) -> bool:
    """Проверяет наличие навыка в профиле (включая группы через `/` и синонимы по границам слов)."""
    sk_clean = str(skill_name or "").strip()
    if not sk_clean:
        return False

    if isinstance(profile_or_matcher, dict) and "positive_canon" in profile_or_matcher and "word_tokens" in profile_or_matcher:
        matcher = profile_or_matcher
    else:
        pf = (
            profile_or_matcher
            if isinstance(profile_or_matcher, dict) and "hands_on_experience" in profile_or_matcher and "min_score" in profile_or_matcher
            else extract_profile_facts(profile_or_matcher)
        )
        ho_set, op_set, hn_set = extract_profile_skill_sets(pf)
        matcher = _build_profile_skill_matcher(pf, ho_set, op_set, hn_set)

    hard_no_canon: set[str] = matcher["hard_no_canon"]
    if sk_clean in hard_no_canon:
        return False
    if sk_clean in matcher["positive_canon"]:
        return True

    word_tokens: set[str] = matcher["word_tokens"]
    if not word_tokens:
        return False

    norm_space: str = matcher["norm_space"]
    hard_no_tokens: set[str] = matcher["hard_no_tokens"]

    candidates: list[str] = []
    seen_cand: set[str] = set()

    def _add_cand(raw_c: str) -> None:
        c = raw_c.strip().lower().replace("ё", "е")
        if len(c) < 2 or c in seen_cand:
            return
        seen_cand.add(c)
        candidates.append(c)

    sk_low = sk_clean.lower().replace("ё", "е")
    _add_cand(sk_low)
    for alias in _CANON_TO_ALIASES.get(sk_clean, ()):
        _add_cand(alias)
    for syn in _SKILL_PROFILE_SYNONYMS.get(sk_low, ()):
        _add_cand(syn)

    if "/" in sk_clean:
        raw_parts = [p.strip() for p in sk_clean.split("/") if p.strip()]
        # Отсекаем 1-буквенные осколки вроде 'A' и 'B' в 'A/B-тестирование'
        if not any(len(p) < 2 for p in raw_parts):
            for part in raw_parts:
                p_low = part.lower().replace("ё", "е")
                _add_cand(p_low)
                for syn in _SKILL_PROFILE_SYNONYMS.get(p_low, ()):
                    _add_cand(syn)
                for alias in _CANON_TO_ALIASES.get(part, ()):
                    _add_cand(alias)

    for cand in candidates:
        if cand == "go":
            if "Go" not in hard_no_canon and "go" not in hard_no_tokens and _GO_LANG_RE.search(matcher["raw_positive"]):
                return True
            continue

        cand_words = _PROFILE_WORD_TOKEN_RE.findall(cand)
        if not cand_words:
            continue
        if len(cand_words) == 1 and cand_words[0] == cand:
            tok = cand_words[0]
            if tok in hard_no_tokens:
                continue
            if tok in word_tokens:
                return True
        else:
            if any(w in hard_no_tokens for w in cand_words):
                continue
            phrase = " ".join(cand_words)
            if norm_space and f" {phrase} " in norm_space:
                return True

    return False


# --- Парсинг зарплат в RUB и R-7 квартили ---

_SAL_NUM_RE = re.compile(
    r"(\d{1,3}(?:[\s\u00a0\u202f\u2009,]\d{3})+(?![.,]\d)|\d{1,7}(?:[.,]\d{1,2})?)"
    r"\s*(?:(k|к|тыс\.?)(?![A-Za-zА-Яа-яЁё]))?",
    re.IGNORECASE,
)
_HOURLY_DAILY_RE = re.compile(
    r"(?:/\s*(?:час|ч\b|hour|hr|h\b|день|смен\w*|day)|в\s+(?:час|день|смену)|"
    r"per\s+(?:hour|day)|за\s+(?:час|смену|проект)|почасов\w*|\bhourly\b)",
    re.IGNORECASE,
)
_YEARLY_RE = re.compile(
    r"(?:/\s*(?:год|year|yr)\b|в\s+год|годовых|per\s+year|annually|annual|\bp\.?a\.?\b)",
    re.IGNORECASE,
)


def _parse_salary_number(raw_num: str) -> float | None:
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


def _parse_salary_text_rub(raw_sal: str, currency_hint: str = "") -> int | None:
    """Быстро парсит строковую зарплату в месячные RUB с фильтрацией [10_000, 1_500_000]."""
    if not raw_sal:
        return None
    low = raw_sal.lower().replace("ё", "е")
    if low in _PLACEHOLDER_SALARIES:
        return None
    if _HOURLY_DAILY_RE.search(low):
        return None

    matches = list(_SAL_NUM_RE.finditer(raw_sal))
    if not matches:
        return None

    curr = ""
    if "₸" in raw_sal or "kzt" in low or "тенге" in low or ("тг" in low and re.search(r"(?<![a-zа-я])тг\.?(?![a-zа-я])", low)):
        curr = "KZT"
    elif "$" in raw_sal or "usd" in low or "usdt" in low or "долл" in low:
        curr = "USD"
    elif "€" in raw_sal or "eur" in low or "евро" in low:
        curr = "EUR"
    elif "byn" in low:
        curr = "BYN"
    elif "uzs" in low:
        curr = "UZS"
    elif "₽" in raw_sal or "rub" in low or "rur" in low or "руб" in low:
        curr = "RUB"

    if not curr:
        hint = currency_hint.strip().upper()
        curr = hint if hint in _CURRENCY_RATES else "RUB"

    rate = _CURRENCY_RATES[curr]
    is_yearly = bool(_YEARLY_RE.search(low))

    last_has_k = bool(matches[min(len(matches) - 1, 1)].group(2))
    rub_vals: list[int] = []
    for idx_m, m in enumerate(matches[:2]):
        val = _parse_salary_number(m.group(1))
        if val is None:
            continue
        has_k = bool(m.group(2)) or (idx_m == 0 and len(matches) >= 2 and last_has_k and val < 1000.0)
        if has_k:
            val *= 1000.0
        if is_yearly:
            val /= 12.0
        rub = int(round(val * rate))
        if MIN_SALARY_RUB <= rub <= MAX_SALARY_RUB:
            rub_vals.append(rub)

    if not rub_vals:
        return None
    if len(rub_vals) >= 2:
        return (rub_vals[0] + rub_vals[1]) // 2
    return rub_vals[0]


def extract_salary_rub(vacancy: dict[str, Any]) -> int | None:
    """Извлекает месячную зарплату в RUB и отсекает выбросы вне [10_000, 1_500_000]."""
    raw_min = _safe_int(vacancy.get("salary_min_norm"), 0)
    raw_max = _safe_int(vacancy.get("salary_max_norm"), 0)
    valid_min = raw_min if MIN_SALARY_RUB <= raw_min <= MAX_SALARY_RUB else None
    valid_max = raw_max if MIN_SALARY_RUB <= raw_max <= MAX_SALARY_RUB else None
    if valid_min is not None and valid_max is not None:
        return (valid_min + valid_max) // 2
    if valid_min is not None:
        return valid_min
    if valid_max is not None:
        return valid_max

    raw_sal = str(vacancy.get("salary") or "").strip()
    if not raw_sal:
        return None
    return _parse_salary_text_rub(raw_sal, str(vacancy.get("salary_currency") or ""))


def _percentile_r7(sorted_vals: list[int], q: float) -> int | None:
    """Линейная интерполяция R-7 для квартилей, гарантирующая min <= p25 <= median <= p75 <= max."""
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return int(sorted_vals[0])
    pos = q * (n - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return int(sorted_vals[lo])
    frac = pos - lo
    return int(round(sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])))


def _normalize_source_key(raw_source: Any) -> str:
    low = sanitize_dashes(str(raw_source or "")).strip().lower()
    if not low:
        return "unknown"
    if low.startswith("tg:") or low.startswith("tg_") or low == "tg" or "telegram" in low:
        return "telegram"
    if ":" in low:
        return low.split(":", 1)[0].strip() or "unknown"
    return low


def _resolve_funnel_bucket(vac: dict[str, Any]) -> str:
    """Маппит `user_status`/`user_stage`/`status` в 6 корзин воронки."""
    u_status = str(vac.get("user_status") or "").strip().lower()
    u_stage = str(vac.get("user_stage") or "").strip().lower()
    pipe_status = str(vac.get("status") or "").strip().lower()

    active = ""
    if u_status and u_status != "new":
        active = u_status
    elif u_stage and u_stage != "new":
        active = u_stage
    elif pipe_status == "skipped":
        active = "skipped"
    else:
        active = u_status or u_stage or pipe_status

    if active == "offer":
        return "offer"
    if active == "interview":
        return "interview"
    if active == "rejected":
        return "rejected"
    if active == "applied":
        return "applied"
    if active in ("irrelevant", "hidden", "skipped", "archived"):
        return "skipped"
    return "inbox"


def compute_market_insights(
    vacancies: list[dict[str, Any]] | Iterable[Any] | None,
    profile: dict[str, Any] | Any = None,
) -> dict[str, Any]:
    """Чистая быстрая аналитика рынка по собранной базе вакансий без вызовов LLM (< 40 мс)."""
    pf = extract_profile_facts(profile)
    min_score = pf["min_score"]
    hands_on_set, other_pos_set, hard_no_set = extract_profile_skill_sets(pf)
    skill_matcher = _build_profile_skill_matcher(pf, hands_on_set, other_pos_set, hard_no_set)

    funnel: dict[str, int] = {
        "inbox": 0,
        "applied": 0,
        "interview": 0,
        "offer": 0,
        "rejected": 0,
        "skipped": 0,
    }
    source_stats: dict[str, dict[str, int]] = {}
    salaries_rub: list[int] = []
    skill_counts: Counter[str] = Counter()
    sal_text_cache: dict[tuple[str, str], int | None] = {}
    src_norm_cache: dict[str, str] = {}

    total_analyzed = 0
    matched_count = 0
    applied_count = 0

    iter_vacs: Iterable[Any] = (
        vacancies if isinstance(vacancies, Iterable) and not isinstance(vacancies, (str, bytes, Mapping)) else ()
    )

    for raw_vac in iter_vacs:
        if type(raw_vac) is dict:
            vac: dict[str, Any] = raw_vac
        else:
            vac = to_plain_dict(raw_vac)
            if not vac:
                continue
        total_analyzed += 1

        score = _safe_int(vac.get("score"), 0)
        bucket = _resolve_funnel_bucket(vac)
        funnel[bucket] += 1

        is_matched = score >= min_score
        if is_matched:
            matched_count += 1

        is_applied = bucket in ("applied", "interview", "offer") or (
            bucket == "rejected" and bool(str(vac.get("applied_at") or "").strip())
        )
        if is_applied:
            applied_count += 1

        raw_src = str(vac.get("source") or "")
        src = src_norm_cache.get(raw_src)
        if src is None:
            src = _normalize_source_key(raw_src)
            src_norm_cache[raw_src] = src
        s_row = source_stats.get(src)
        if s_row is None:
            s_row = {"collected": 0, "matched": 0, "applied": 0}
            source_stats[src] = s_row
        s_row["collected"] += 1
        if is_matched:
            s_row["matched"] += 1
        if is_applied:
            s_row["applied"] += 1

        raw_min = _safe_int(vac.get("salary_min_norm"), 0)
        raw_max = _safe_int(vac.get("salary_max_norm"), 0)
        v_min = raw_min if MIN_SALARY_RUB <= raw_min <= MAX_SALARY_RUB else None
        v_max = raw_max if MIN_SALARY_RUB <= raw_max <= MAX_SALARY_RUB else None
        if v_min is not None and v_max is not None:
            sal_rub: int | None = (v_min + v_max) // 2
        elif v_min is not None:
            sal_rub = v_min
        elif v_max is not None:
            sal_rub = v_max
        else:
            raw_sal = str(vac.get("salary") or "").strip()
            if raw_sal:
                raw_curr = str(vac.get("salary_currency") or "")
                skey = (raw_sal, raw_curr)
                if skey not in sal_text_cache:
                    sal_text_cache[skey] = _parse_salary_text_rub(raw_sal, raw_curr)
                sal_rub = sal_text_cache[skey]
            else:
                sal_rub = None
        if sal_rub is not None:
            salaries_rub.append(sal_rub)

        if score >= DEMAND_MIN_SCORE:
            title = str(vac.get("title") or "")
            desc = str(vac.get("description") or "")[:900]
            gaps = str(vac.get("ats_gaps") or "")[:180]
            cons = str(vac.get("cons") or "")[:180]
            blob = f"{title} {desc} {gaps} {cons}" if (gaps or cons) else f"{title} {desc}"
            for sk in extract_canonical_skills(blob):
                skill_counts[sk] += 1

    salaries_rub.sort()
    sal_n = len(salaries_rub)

    top_skills_sorted = sorted(skill_counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))[:12]
    top_demanded_skills: list[dict[str, Any]] = []
    for sk_name, cnt in top_skills_sorted:
        in_prof = is_skill_in_profile(sk_name, skill_matcher)
        top_demanded_skills.append(
            {
                "name": sk_name,
                "count": int(cnt),
                "in_profile": bool(in_prof),
            }
        )

    source_funnel: list[dict[str, Any]] = [
        {
            "source": src_name,
            "collected": st["collected"],
            "matched": st["matched"],
            "applied": st["applied"],
        }
        for src_name, st in sorted(
            source_stats.items(),
            key=lambda kv: (-kv[1]["collected"], -kv[1]["matched"], kv[0]),
        )
    ]

    return {
        "total_analyzed": total_analyzed,
        "matched_count": matched_count,
        "applied_count": applied_count,
        "salary_median_rub": _percentile_r7(salaries_rub, 0.50),
        "salary_p25_rub": _percentile_r7(salaries_rub, 0.25),
        "salary_p75_rub": _percentile_r7(salaries_rub, 0.75),
        "salary_samples_count": sal_n,
        "top_demanded_skills": top_demanded_skills,
        "source_funnel": source_funnel,
        "funnel": funnel,
    }


# --- Единый Anti-Lying Guard и адаптер LLM-роутера (для resume_tailor и interview_copilot) ---

_DECEPTION_ADVICE_RE = re.compile(
    r"(?:"
    r"(?:скаж(?:и|ите)|можно\s+сказать)\s*,?\s*что\s+(?:у\s+(?:тебя|вас)\s+)?(?:есть|был|работал\w*)\s+[^.\n]{0,35}?(?:опыт|с\s+)"
    r"|приукра(?:с|шив)\w*|преувелич\w*|припи(?:ш|с)\w*(?:\s+опыт|\s+стаж|\s+навык|\s+себе)?"
    r"|округл(?:и|ите|яй|яйте)\s+(?:опыт|стаж)|(?:дорисуй|прибавь)\s+(?:опыт|стаж)"
    r"|(?:скрой|скрывай|умолч|промолч)\w*(?:те)?\s*,?\s*(?:что|об|про)"
    r"|не\s+(?:стоит\s+)?(?:говори|упомина|акцентир)\w*(?:те)?[^.\n]{0,30}?(?:что\s+нет|ии|нейросет|chatgpt|ai)"
    r"|(?:выда(?:й|вай|вать)|позиционируй\w*|назови|оформи|подай|представь)\s+[^.\n]{0,45}?(?:пет|учебн|домашн|проект)[^.\n]{0,25}?(?:как|за)\s+(?:коммерческ\w*|продакш\w*|боев\w*|промышленн\w*)"
    r"|выда(?:й|вай|вать)\s+[^.\n]{0,40}?\s+за\s+(?:коммерческ\w*|продакш\w*|промышленн\w*)"
    r"|совр(?:и|ать)|сфабрикуй|выдум\w*\s+(?:опыт|проект|кейс|метрик)"
    r"|скаж(?:и|ите)\s*,?\s*что\s+писал\w*\s+с\s+нуля\s+руками"
    r"|embellish|exaggerate|fake\s+experience|frame\s+as\s+production"
    r")",
    re.IGNORECASE,
)

# Отрицание перед словом-обманом («без преувеличения», «не выдавай за коммерческий» — это честный совет!)
_ANTI_DECEPTION_PREFIX_RE = re.compile(
    r"(?:\bне\b|\bбез\b|\bизбегай\w*|\bне\s+стоит|\bне\s+пытай\w*|\bнельзя|\bзапрещ\w*)\s*$",
    re.IGNORECASE,
)

_NEGATION_WINDOW_RE = re.compile(
    r"(?:"
    r"\bнет\s+(?:опыта|практики|стажа|коммерческ)"
    r"|\bпока\s+нет\b"
    r"|\bопыт\w*[^.,;]{0,25}?\bнет\b"
    r"|\bне\s+(?:имею|имее\w*|было|знаю|знае\w*|владею|владе\w*|работал\w*|использу\w*|применя\w*|заявля\w*|приписыва\w*|обеща\w*|добавля\w*|указыва\w*|вписыва\w*|дописыва\w*)"
    r"|\bбез\s+(?:опыта|коммерческ|практик)"
    r"|\bотсутств\w*"
    r"|\bвне\s+(?:текущ\w*\s+)?(?:профил|стек)\w*"
    r"|\bпробел\w*\s+(?:по|в|с)\b|\bпризна\w*\s+пробел"
    r"|\b(?:честно|прямо)\s+(?:призна|обознач|скаж|объясн|подтверд)\w*"
    r")",
    re.IGNORECASE,
)

_AI_OVERCLAIM_RE = re.compile(
    r"(?:уверенно\s+(?:владе|пиш|зна)|свободно\s+владе|профессионально\s+владе|"
    r"экспертн\w*\s+уров|пиш(?:у|ешь|и)\s+(?:с\s+нуля\s+руками|без\s+ии)|"
    r"многолетн\w*\s+коммерческ\w*\s+опыт|глубок\w*\s+коммерческ\w*\s+экспертиз)",
    re.IGNORECASE,
)

_FLUENT_EN_OVERCLAIM_RE = re.compile(
    r"(?:"
    r"свободн\w*\s+(?:(?:владе\w*|разговарива\w*|говор\w*)\s+[^.\n]{0,25}?)?английск\w*"
    r"|уверенно\s+(?:говор\w*|обща\w*)\s+(?:на\s+)?английск\w*"
    r"|английск\w*[^.\n]{0,25}?(?:свободн\w*|fluent|native|advanced|\b[cс][12]\b)"
    r"|(?:[cс][12]|fluent|native|advanced)\s+(?:по\s+)?(?:английск\w*|english)"
    r"|\benglish\s+(?:[cс][12]|fluent|native|advanced)\b"
    r")",
    re.IGNORECASE,
)

_QUANT_METRIC_RE = re.compile(
    r"(?:\b\d+(?:[.,]\d+)?\s*%|\bв\s+\d+(?:[.,]\d+)?\s+раз(?:а)?\b|"
    r"\b\d+\+?\s*(?:лет|года|год)\s+(?:коммерческ\w*\s+)?опыта\b)",
    re.IGNORECASE,
)

_HARD_NO_STOPWORDS: frozenset[str] = frozenset(
    {
        "не",
        "нет",
        "без",
        "для",
        "или",
        "при",
        "под",
        "над",
        "про",
        "как",
        "что",
        "приписывать",
        "заявлять",
        "указывать",
        "опыт",
        "опыта",
        "работы",
        "работу",
        "коммерческий",
        "коммерческого",
        "управления",
        "управление",
        "большим",
        "отделом",
        "администрирования",
        "промышленных",
        "кластеров",
        "классический",
        "разработка",
        "разработки",
        "продакшн",
        "production",
        "experience",
        "management",
        "system",
        "systems",
    }
)

_SHORT_TECH_WHITELIST: frozenset[str] = frozenset({"go", "js", "ts", "qa", "1c", "1с", "c#", "ai", "bi", "ml"})


def _clause_bounds(text: str, pos: int) -> tuple[int, int]:
    """Возвращает границы текущей клаузы/предложения (отсечка по . ! ? ; \\n)."""
    left = 0
    for sep in (".", "!", "?", ";", "\n"):
        idx = text.rfind(sep, 0, pos)
        if idx != -1 and idx + 1 > left:
            left = idx + 1
    right = len(text)
    for sep in (".", "!", "?", ";", "\n"):
        idx = text.find(sep, pos)
        if idx != -1 and idx < right:
            right = idx
    return left, right


def has_negation_near(text: str, start: int, end: int) -> bool:
    """Проверяет честный маркер отрицания строго внутри того же предложения/клаузы."""
    c_start, c_end = _clause_bounds(text, start)
    before = text[max(c_start, start - 65) : start]
    after = text[end : min(c_end, end + 65)]
    if re.search(r"\bбез\s+$", before, re.IGNORECASE):
        return True
    return bool(_NEGATION_WINDOW_RE.search(before) or _NEGATION_WINDOW_RE.search(after))


def contains_deception_advice(text: str) -> bool:
    """Возвращает True, если текст советует соврать/приукрасить (игнорируя запреты вида «без преувеличения»)."""
    if not text:
        return False
    for m in _DECEPTION_ADVICE_RE.finditer(text):
        c_start, _ = _clause_bounds(text, m.start())
        prefix = text[max(c_start, m.start() - 28) : m.start()]
        if _ANTI_DECEPTION_PREFIX_RE.search(prefix):
            continue
        return True
    return False


def _compile_skill_term_patterns(canon_skills: set[str], raw_lines: list[str] | None = None) -> list[re.Pattern[str]]:
    """Строит regex-паттерны для всех алиасов канонических навыков и содержательных raw-терминов."""
    terms: set[str] = set()
    for sk in canon_skills:
        aliases = _CANON_TO_ALIASES.get(sk)
        if aliases:
            terms.update(aliases)
        else:
            terms.add(sk.lower())

    for line in raw_lines or ():
        for tok in re.findall(r"[A-Za-zА-Яа-яЁё0-9+#.-]{2,}", line):
            low = tok.strip(".-").lower()
            if not low or low.isdigit() or low in _HARD_NO_STOPWORDS:
                continue
            # Сохраняем латинские/смешанные термины (SAP, Scala, DevSecOps, ERP) и специфические русские аббревиатуры
            is_latin = bool(re.search(r"[a-z+#]", low))
            is_upper_abbr = tok.isupper() and len(low) >= 3
            if (is_latin and (len(low) >= 3 or low in _SHORT_TECH_WHITELIST)) or is_upper_abbr:
                terms.add(low)

    patterns: list[re.Pattern[str]] = []
    for t in sorted(terms, key=len, reverse=True):
        if len(t) < 2:
            continue
        esc = re.escape(t)
        right = r"(?!\+)" if t.endswith("+") else (r"(?!#)" if t.endswith("#") else r"(?![A-Za-zА-Яа-яЁё0-9])")
        patterns.append(re.compile(rf"(?<![A-Za-zА-Яа-яЁё0-9]){esc}{right}", re.IGNORECASE))
    return patterns


def violates_honesty(
    text: str,
    *,
    hard_no_patterns: list[re.Pattern[str]],
    ai_only_patterns: list[re.Pattern[str]],
    en_is_non_fluent: bool,
    excluded_low: list[str],
) -> bool:
    """Единая проверка текста на советы соврать, утечки banned-проектов, hard_no, ai_assisted и языка."""
    if not text:
        return False
    if contains_deception_advice(text):
        return True
    low = text.lower()
    if any(ex in low for ex in excluded_low):
        return True

    for pat in hard_no_patterns:
        for m in pat.finditer(text):
            if not has_negation_near(text, m.start(), m.end()):
                return True

    # Охранник ai_assisted_stack: проверяем завышение строго в той же клаузе, где упомянут ai-only навык
    if ai_only_patterns and _AI_OVERCLAIM_RE.search(text):
        for pat in ai_only_patterns:
            for m in pat.finditer(text):
                c_start, c_end = _clause_bounds(text, m.start())
                clause = text[c_start:c_end]
                if _AI_OVERCLAIM_RE.search(clause) and not has_negation_near(text, m.start(), m.end()):
                    return True

    if en_is_non_fluent:
        for m in _FLUENT_EN_OVERCLAIM_RE.finditer(text):
            if not has_negation_near(text, m.start(), m.end()):
                return True

    return False


def build_honesty_guard_context(pf: dict[str, Any]) -> dict[str, Any]:
    """Готовит предкомпилированные паттерны для `violates_honesty` по профилю."""
    hands_on_set, _, _ = extract_profile_skill_sets(pf)
    hard_no_raw = [_WITHOUT_AI_QUALIFIER_RE.sub(" ", ln) for ln in (*pf["hard_no_claims"], *pf["not_claimed_domains"])]
    guard_hard_no_set = extract_canonical_skills("\n".join(hard_no_raw), cyr_limit=0)
    ai_only_set = (
        extract_canonical_skills("\n".join(pf["ai_assisted_stack"]), cyr_limit=0) - hands_on_set - guard_hard_no_set
    )
    return {
        "hard_no_patterns": _compile_skill_term_patterns(guard_hard_no_set, hard_no_raw),
        "ai_only_patterns": _compile_skill_term_patterns(ai_only_set),
        "en_is_non_fluent": bool(pf["en_is_non_fluent"]),
        "excluded_low": [x.lower() for x in pf["excluded_projects"] if x],
    }


def call_router_structured(
    router: Any,
    system_prompt: str,
    user_prompt: str,
    schema_cls: type[BaseModel],
) -> BaseModel | None:
    """Безопасно вызывает переданный `router` (LLMRouter или duck-typed клиент) и возвращает BaseModel или None."""
    if router is None:
        return None

    try:
        avail_attr = getattr(router, "is_available", True)
        avail = avail_attr() if callable(avail_attr) else avail_attr
        if not bool(avail):
            return None

        raw_out: Any = None
        complete_structured = getattr(router, "complete_structured", None)
        if callable(complete_structured):
            raw_out = complete_structured(system_prompt, user_prompt, schema_cls)
            if isinstance(raw_out, tuple) and raw_out:
                raw_out = raw_out[0]
        else:
            for meth_name in ("complete_json", "generate_text", "generate", "complete"):
                meth = getattr(router, meth_name, None)
                if callable(meth):
                    raw_out = meth(system_prompt, user_prompt)
                    break

        if raw_out is None:
            return None
        if isinstance(raw_out, schema_cls):
            return raw_out
        if isinstance(raw_out, BaseModel):
            return schema_cls.model_validate(raw_out.model_dump())
        if isinstance(raw_out, dict):
            return schema_cls.model_validate(raw_out)

        raw_str = str(getattr(raw_out, "raw_text", raw_out) or "").strip()
        cleaned = strip_think_blocks(raw_str, json_mode=True)
        if not cleaned:
            return None
        return schema_cls.model_validate_json(cleaned)
    except Exception as exc:
        logger.warning("LLM-вызов в v4_intel завершился ошибкой, переход на fallback: %s", exc)
        return None


class _WordingImprovementItem(BaseModel):
    current_topic: str = ""
    suggested_honest_phrasing: str = ""
    reason: str = ""


class _ResumeRecsSchema(BaseModel):
    missing_high_demand: list[str] = Field(default_factory=list)
    wording_improvements: list[_WordingImprovementItem] = Field(default_factory=list)
    query_suggestions: list[str] = Field(default_factory=list)

    @field_validator("missing_high_demand", "query_suggestions", mode="before")
    @classmethod
    def _coerce_lists(cls, v: Any) -> list[str]:
        return _coerce_str_list(v)

    @field_validator("wording_improvements", mode="before")
    @classmethod
    def _coerce_wordings(cls, v: Any) -> list[Any]:
        if not v:
            return []
        items = [v] if isinstance(v, Mapping) else (list(v) if isinstance(v, list) else [])
        out: list[Any] = []
        for item in items:
            if isinstance(item, _WordingImprovementItem):
                out.append(item)
            elif isinstance(item, Mapping):
                out.append(
                    {
                        "current_topic": str(item.get("current_topic") or "").strip(),
                        "suggested_honest_phrasing": str(item.get("suggested_honest_phrasing") or "").strip(),
                        "reason": str(item.get("reason") or "").strip(),
                    }
                )
        return out


def _extract_market_skill_entries(market_stats: Any) -> list[dict[str, Any]]:
    if not isinstance(market_stats, Mapping):
        return []
    raw_list = market_stats.get("top_demanded_skills")
    if not isinstance(raw_list, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or item.get("skill") or "").strip()
        if not name:
            continue
        out.append(
            {
                "name": name,
                "count": _safe_int(item.get("count"), 0),
                "in_profile": bool(item.get("in_profile", False)),
            }
        )
    return out


def _collect_banned_query_tokens(pf: dict[str, Any]) -> set[str]:
    banned: set[str] = set()
    blobs = (
        *pf["stop_words_title"],
        *pf["non_target_roles"],
        *pf["deal_breakers"],
        *pf["hard_no_claims"],
        *pf["not_claimed_domains"],
        *pf["excluded_projects"],
    )
    for blob in blobs:
        for tok in re.findall(r"[A-Za-zА-Яа-яЁё0-9+#]{2,}", blob):
            low = tok.lower()
            if low in _HARD_NO_STOPWORDS:
                continue
            if len(low) >= 3 or low in _SHORT_TECH_WHITELIST:
                banned.add(low)
    return banned


def _build_fallback_resume_recommendations(
    market_stats: dict[str, Any],
    pf: dict[str, Any],
) -> dict[str, Any]:
    """Детерминированная честная генерация рекомендаций по резюме без LLM."""
    skill_entries = _extract_market_skill_entries(market_stats)
    hands_on_set, other_pos_set, hard_no_set = extract_profile_skill_sets(pf)
    ai_only_set = extract_canonical_skills("\n".join(pf["ai_assisted_stack"]), cyr_limit=0) - hands_on_set - hard_no_set
    excluded_low = [x.lower() for x in pf["excluded_projects"] if x]

    missing_high_demand: list[str] = []
    present_high_demand: list[str] = []
    for entry in skill_entries:
        sk = entry["name"]
        if any(ex in sk.lower() for ex in excluded_low):
            continue
        if not entry["in_profile"]:
            if sk not in missing_high_demand:
                missing_high_demand.append(sk)
        elif sk not in present_high_demand:
            present_high_demand.append(sk)
    missing_high_demand = missing_high_demand[:8]

    wording_improvements: list[dict[str, str]] = []

    matched_hands_on = [s for s in present_high_demand if s in hands_on_set]
    if matched_hands_on:
        top_ho = ", ".join(matched_hands_on[:4])
        case_hint = f" с опорой на реальный кейс ({pf['cases'][0][:90]})" if pf["cases"] else ""
        wording_improvements.append(
            {
                "current_topic": f"Подтвержденный практический стек ({top_ho})",
                "suggested_honest_phrasing": (
                    f"Вынеси в верхний блок резюме конкретные задачи на {top_ho}{case_hint}: "
                    "что именно настраивал, автоматизировал или сопровождал руками."
                ),
                "reason": "Эти технологии чаще всего встречаются в подходящих вакансиях базы и сразу проходят первичный отбор.",
            }
        )

    matched_ai = [s for s in present_high_demand if s in ai_only_set]
    if matched_ai:
        top_ai = ", ".join(matched_ai[:3])
        wording_improvements.append(
            {
                "current_topic": f"Навыки с ИИ-ассистированием ({top_ai})",
                "suggested_honest_phrasing": (
                    f"Опиши {top_ai} через реальный рабочий процесс: сборка и доработка инструментов с помощью "
                    "ИИ-ассистентов, проверка граничных случаев, ручная отладка и доведение до рабочего результата."
                ),
                "reason": "Такая формулировка честна, защищает на техническом интервью и показывает практическую пользу.",
            }
        )

    if missing_high_demand:
        top_miss = ", ".join(missing_high_demand[:3])
        wording_improvements.append(
            {
                "current_topic": f"Высокий спрос рынка без опыта в профиле ({top_miss})",
                "suggested_honest_phrasing": (
                    f"Не дописывай {top_miss} в коммерческий опыт. Если технология близка к твоим задачам, "
                    "собери небольшой открытый pet-пример и вынеси его в отдельный блок «Самостоятельная практика»."
                ),
                "reason": "Недостоверный стаж вскрывается на первых вопросах, а рабочий pet-проект честно закрывает базовый порог.",
            }
        )

    if not wording_improvements:
        topic = pf["name"] or "Блок «О себе» и ключевые задачи"
        wording_improvements.append(
            {
                "current_topic": topic,
                "suggested_honest_phrasing": (
                    "Структурируй опыт по схеме «задача - какие инструменты применял - измеримый результат», "
                    "используя только реальные факты и проекты из твоего профиля."
                ),
                "reason": "Конкретика по задачам и результатам читается лучше общих описаний и повышает конверсию в интервью.",
            }
        )

    existing_q_low = {q.lower() for q in pf["queries"]}
    banned_tokens = _collect_banned_query_tokens(pf)
    hard_no_low = {s.lower() for s in hard_no_set}

    role_base = ""
    if pf["name"]:
        role_base = pf["name"].split("/")[0].strip()
    elif pf["queries"]:
        role_base = pf["queries"][0]

    candidates_q: list[str] = []
    confirmed_pool = [s for s in present_high_demand if s.lower() not in hard_no_low]
    if not confirmed_pool:
        confirmed_pool = sorted(hands_on_set | other_pos_set)

    for sk in confirmed_pool[:6]:
        if role_base and sk.lower() not in role_base.lower():
            short_role = " ".join(role_base.split()[:2])
            candidates_q.append(f"{sk} {short_role}")
        candidates_q.append(f"{sk} удаленно")

    query_suggestions: list[str] = []
    seen_q = set(existing_q_low)
    for cand in candidates_q:
        clean_q = re.sub(r"\s+", " ", cand).strip()
        low_q = clean_q.lower()
        if not clean_q or low_q in seen_q:
            continue
        if any(ex in low_q for ex in excluded_low):
            continue
        q_toks = set(re.findall(r"[a-zа-яё0-9+#]{2,}", low_q))
        if q_toks & banned_tokens:
            continue
        seen_q.add(low_q)
        query_suggestions.append(clean_q)
        if len(query_suggestions) >= 6:
            break

    return {
        "missing_high_demand": missing_high_demand,
        "wording_improvements": wording_improvements[:5],
        "query_suggestions": query_suggestions,
    }


def _filter_honest_recommendations(
    parsed: _ResumeRecsSchema,
    fallback: dict[str, Any],
    pf: dict[str, Any],
) -> dict[str, Any]:
    """Проверяет LLM-рекомендации на честность, выдуманные метрики, hard_no, ai_stack, языки и banned-проекты."""
    guard_ctx = build_honesty_guard_context(pf)
    excluded_low: list[str] = guard_ctx["excluded_low"]
    profile_numbers = set(
        re.findall(
            r"\d+(?:[.,]\d+)?",
            " ".join([pf["bio"], *pf["cases"], *pf["hands_on_experience"], *pf["experience_breakdown"]]),
        )
    )

    clean_wordings: list[dict[str, str]] = []
    for item in parsed.wording_improvements:
        topic = item.current_topic.strip()
        phrasing = item.suggested_honest_phrasing.strip()
        reason = item.reason.strip()
        if not topic or not phrasing:
            continue
        if (
            contains_deception_advice(topic)
            or any(ex in topic.lower() for ex in excluded_low)
            or violates_honesty(phrasing, **guard_ctx)
            or violates_honesty(reason, **guard_ctx)
        ):
            continue

        def _clean_metric(match: re.Match[str]) -> str:
            nums = set(re.findall(r"\d+(?:[.,]\d+)?", match.group(0)))
            if nums and nums.issubset(profile_numbers):
                return match.group(0)
            return "[уточнить: реальный показатель]"

        phrasing = _QUANT_METRIC_RE.sub(_clean_metric, phrasing)
        clean_wordings.append(
            {
                "current_topic": topic,
                "suggested_honest_phrasing": phrasing,
                "reason": reason or "Усиливает точность формулировки без искажения фактов.",
            }
        )
        if len(clean_wordings) >= 5:
            break

    if not clean_wordings:
        clean_wordings = list(fallback["wording_improvements"])

    existing_q_low = {q.lower() for q in pf["queries"]}
    banned_words = _collect_banned_query_tokens(pf)
    clean_queries: list[str] = []
    seen_q = set(existing_q_low)
    for q in [*parsed.query_suggestions, *fallback["query_suggestions"]]:
        cq = re.sub(r"\s+", " ", str(q or "")).strip()
        low = cq.lower()
        if not cq or low in seen_q:
            continue
        if contains_deception_advice(cq) or any(ex in low for ex in excluded_low):
            continue
        if set(re.findall(r"[a-zа-яё0-9+#]{2,}", low)) & banned_words:
            continue
        seen_q.add(low)
        clean_queries.append(cq)
        if len(clean_queries) >= 6:
            break

    clean_missing: list[str] = []
    seen_m: set[str] = set()
    for m_sk in parsed.missing_high_demand:
        s = m_sk.strip()
        low_s = s.lower()
        if not s or low_s in seen_m or contains_deception_advice(s) or any(ex in low_s for ex in excluded_low):
            continue
        seen_m.add(low_s)
        clean_missing.append(s)
        if len(clean_missing) >= 8:
            break
    if not clean_missing:
        clean_missing = list(fallback["missing_high_demand"])

    return {
        "missing_high_demand": clean_missing,
        "wording_improvements": clean_wordings,
        "query_suggestions": clean_queries,
    }


def generate_resume_recommendations(
    market_stats: dict[str, Any] | None,
    profile: dict[str, Any] | Any = None,
    router: Any = None,
) -> dict[str, Any]:
    """Сопоставляет рыночную статистику с профилем кандидата и даёт честные рекомендации по резюме."""
    safe_stats = to_plain_dict(market_stats)
    pf = extract_profile_facts(profile)
    fallback = _build_fallback_resume_recommendations(safe_stats, pf)

    if router is not None:
        skill_lines = [
            f"- {s['name']}: {s['count']} вакансий ({'есть в профиле' if s['in_profile'] else 'нет в профиле'})"
            for s in _extract_market_skill_entries(safe_stats)[:12]
        ]
        lang_lines = ", ".join(f"{k}: {v}" for k, v in pf["languages"].items()) or "не указаны"
        excl_line = ", ".join(pf["excluded_projects"][:6]) or "нет"
        system_prompt = (
            "Ты карьерный консультант. Сопоставь востребованные навыки рынка с реальным профилем кандидата "
            "и предложи честные улучшения резюме.\n"
            "СТРОГИЕ ПРАВИЛА:\n"
            "1. ЗАПРЕЩЕНО советовать врать, приписывать несуществующий коммерческий опыт, выдумывать проценты или стаж.\n"
            "2. Навыки из hard_no_claims нельзя предлагать вписать как опыт.\n"
            "3. Для ai_assisted_stack предлагай честные формулировки (сборка и проверка с ИИ-инструментами).\n"
            "4. Уважай реальный уровень языков и не упоминай проекты из excluded_projects.\n"
            "5. НЕ используй длинные и средние тире (используй только дефис '-' или двоеточие ':').\n\n"
            "ВЕРНИ СТРОГО JSON:\n"
            "{\n"
            '  "missing_high_demand": ["навыки высокого спроса, которых нет в профиле"],\n'
            '  "wording_improvements": [\n'
            '    {"current_topic": "тема", "suggested_honest_phrasing": "честная формулировка", "reason": "зачем"}\n'
            "  ],\n"
            '  "query_suggestions": ["короткие поисковые запросы без дублей"]\n'
            "}"
        )
        user_prompt = (
            f"ПРОФИЛЬ:\nНазвание: {pf['name'] or 'не указано'}\n"
            f"О себе: {pf['bio'][:800]}\n"
            f"Реальный опыт руками (hands_on_experience): {'; '.join(pf['hands_on_experience'][:6]) or 'нет'}\n"
            f"Стек с ИИ (ai_assisted_stack): {'; '.join(pf['ai_assisted_stack'][:6]) or 'нет'}\n"
            f"Запрещено заявлять (hard_no_claims): {'; '.join(pf['hard_no_claims'][:6]) or 'нет'}\n"
            f"Языки: {lang_lines}\n"
            f"Закрытые проекты (не упоминать): {excl_line}\n"
            f"Кейсы: {'; '.join(pf['cases'][:4]) or 'нет'}\n"
            f"Текущие запросы: {', '.join(pf['queries'][:8]) or 'нет'}\n\n"
            f"АНАЛИТИКА РЫНКА:\n"
            f"Всего вакансий: {safe_stats.get('total_analyzed', 0)}, "
            f"подходящих: {safe_stats.get('matched_count', 0)}, "
            f"медиана ЗП RUB: {safe_stats.get('salary_median_rub')}\n"
            f"Топ навыков:\n" + ("\n".join(skill_lines) if skill_lines else "- нет данных")
        )
        parsed = call_router_structured(router, system_prompt, user_prompt, _ResumeRecsSchema)
        if isinstance(parsed, _ResumeRecsSchema):
            result = _filter_honest_recommendations(parsed, fallback, pf)
            return sanitize_dashes_deep(result)

    return sanitize_dashes_deep(fallback)


# ============================================================================
# Resume Studio v2 (Отклик v4.2.0): честный аудит, анти-мусорный фильтр и сборка
# ============================================================================

AuditCategory = Literal["clarity", "impact", "keywords", "structure"]
_VALID_AUDIT_CATEGORIES: frozenset[str] = frozenset({"clarity", "impact", "keywords", "structure"})

_AUDIT_STOPWORDS: frozenset[str] = frozenset(
    {
        "и",
        "в",
        "во",
        "на",
        "с",
        "со",
        "к",
        "ко",
        "по",
        "из",
        "от",
        "до",
        "за",
        "у",
        "о",
        "об",
        "обо",
        "при",
        "под",
        "над",
        "для",
        "про",
        "через",
        "между",
        "без",
        "или",
        "а",
        "но",
        "да",
        "же",
        "ли",
        "бы",
        "не",
        "ни",
        "то",
        "как",
        "что",
        "это",
        "так",
        "также",
        "того",
        "тем",
        "все",
        "всё",
        "их",
        "его",
        "её",
        "ее",
        "мой",
        "моя",
        "мои",
        "моих",
        "свой",
        "свои",
        "своих",
        "наш",
        "наши",
        "the",
        "a",
        "an",
        "and",
        "or",
        "in",
        "on",
        "at",
        "to",
        "for",
        "of",
        "with",
        "by",
        "from",
        "as",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "that",
        "this",
        "it",
        "my",
        "our",
    }
)

# Стеммы пустых/общеупотребительных глаголов и шаблонных слов (для отлова пустых замен синонимов)
_GENERIC_SWAP_STEMS: frozenset[str] = frozenset(
    {
        "дел",
        "сдел",
        "выполн",
        "осуществл",
        "заним",
        "работ",
        "проработ",
        "взаимодейств",
        "производ",
        "провед",
        "провод",
        "помог",
        "участв",
        "приним",
        "участ",
        "вел",
        "вест",
        "веден",
        "сопровожд",
        "пис",
        "напис",
        "созд",
        "создав",
        "разраб",
        "разрабат",
        "готов",
        "подготов",
        "формир",
        "сформир",
        "обеспеч",
        "контрол",
        "реализ",
        "оказ",
        "предоставл",
        "организ",
        "поддерж",
        "вход",
        "обязан",
        "обязанност",
        "задач",
        "функц",
        "функционал",
        "вопрос",
        "процесс",
        "деятельност",
        "проект",
        "успешн",
        "эффективн",
        "качествен",
        "различн",
        "разн",
        "хорош",
        "отличн",
        "активн",
        "did",
        "mad",
        "mak",
        "work",
        "handl",
        "perform",
        "creat",
        "built",
        "build",
        "assist",
        "help",
        "manag",
        "maintain",
        "support",
        "task",
        "duti",
        "respons",
        "various",
        "good",
        "effect",
    }
)

# Маркеры «воды» и канцеляризмов (их удаление считается реальным улучшением clarity)
_WATER_PHRASE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bв\s+мои\s+(?:ежедневн\w*\s+)?(?:должностн\w*\s+)?обязанности\s+входил[оаи]?\b", re.IGNORECASE),
    re.compile(r"\bосуществля\w*\s+(?:работ\w*\s+по|деятельност\w*\s+по|процесс\w*)?", re.IGNORECASE),
    re.compile(r"\bзанима\w*\s+(?:выполнени\w*|ведени\w*|решени\w*\s+задач)?", re.IGNORECASE),
    re.compile(r"\b(?:стрессоустойчив\w*|коммуникабельн\w*|пунктуальн\w*|быстро\s+обучаем\w*|легкообучаем\w*)\b", re.IGNORECASE),
    re.compile(r"\b(?:ответственн\w*\s+подход|высокая\s+ответственност\w*|нацелен\w*\s+на\s+результат)\b", re.IGNORECASE),
    re.compile(r"\b(?:уверенн\w*\s+пользовател\w*\s+пк|знание\s+пк\s+на\s+уровне\s+пользователя)\b", re.IGNORECASE),
    re.compile(r"\b(?:легко\s+нахожу\s+общий\s+язык|работа\s+в\s+команде\s+и\s+самостоятельно)\b", re.IGNORECASE),
    re.compile(r"\b(?:являюсь\s+специалистом|имею\s+большое\s+желание\s+развиваться)\b", re.IGNORECASE),
    re.compile(r"\b(?:responsible\s+for|duties\s+included|team\s+player|fast\s+learner|hardworking)\b", re.IGNORECASE),
)

_WATER_STEMS: frozenset[str] = frozenset(
    {
        "обязанност",
        "должностн",
        "осуществл",
        "заним",
        "стрессоустойчив",
        "коммуникабельн",
        "пунктуальн",
        "обучаем",
        "ответствен",
        "нацелен",
        "явля",
        "вход",
        "выполнен",
    }
)

_LEGAL_COMPANY_RE = re.compile(
    r"(?:"
    r"(?<![A-Za-zА-Яа-яЁё])(?:ООО|ОАО|ЗАО|ПАО|АО|ТОО|ИП)\s*[«\"']?[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё0-9\- ]{1,36}[»\"']?"
    r"|\b[A-Z][A-Za-z0-9&\-]{1,28}\s+(?:LLC|Inc\.?|Ltd\.?|GmbH|Corp\.?|AG)\b"
    r")"
)

_EXPLICIT_COMPANY_CONTEXT_RE = re.compile(
    r"(?:"
    r"\b(?:в\s+компании|в\s+компанию|для\s+компании|в\s+корпорации|в\s+банке|в\s+группе)\s+"
    r"[«\"']?([A-ZА-ЯЁ][A-Za-zА-Яа-яЁё0-9\-]{1,30}(?:\s+[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё0-9\-]{1,24})?)[»\"']?"
    r"|\b(?:at|for)\s+(?:company\s+)?([A-Z][A-Za-z0-9&\-]{2,24})\b"
    r")"
)

_KNOWN_COMPANY_BRANDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("yandex", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:яндекс\w*|yandex)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("sber", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:сбербанк\w*|сбертех\w*|сбер(?:е|а|у|ом)?|sber(?:bank|tech)?)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("tbank", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:тинькофф\w*|tinkoff|т-банк\w*)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("ozon", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:ozon|озон\w*)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("wildberries", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:wildberries|вайлдберриз\w*)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("avito", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:avito|авито)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("gazprom", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:газпром\w*|gazprom)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("vtb", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:втб|vtb)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("mts", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:мтс)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("kaspi", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:kaspi|каспи\w*)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("google", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:google|гугл)(?!\s*(?:sheets|docs|drive|analytics|ads|cloud|workspace|colab|таблиц\w*|документ\w*|диск\w*))(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("amazon", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:amazon|амазон)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("microsoft", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:microsoft|майкрософт)(?!\s*(?:excel|word|office|power\s*bi|teams|outlook|windows|sql))(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("meta", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:facebook|meta\s+platforms)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("apple", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:apple)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
    ("epam", re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:epam|luxoft|accenture|mckinsey|deloitte|pwc|kpmg)(?![A-Za-zА-Яа-яЁё])", re.IGNORECASE)),
)

# Не-организации после английских "at/for" (инструменты, дни, общие слова)
_NON_COMPANY_CAP_WORDS: frozenset[str] = frozenset(
    {
        "python",
        "sql",
        "postgresql",
        "mysql",
        "sqlite",
        "excel",
        "word",
        "docker",
        "linux",
        "git",
        "github",
        "gitlab",
        "fastapi",
        "django",
        "flask",
        "react",
        "typescript",
        "javascript",
        "telegram",
        "figma",
        "jira",
        "notion",
        "english",
        "russian",
        "chinese",
        "german",
        "french",
        "spanish",
        "monday",
        "friday",
        "b2b",
        "b2c",
        "crm",
        "erp",
        "api",
        "rest",
        "saas",
        "bi",
        "ai",
        "llm",
        "hr",
        "it",
        "qa",
        "seo",
        "smm",
        "kpi",
        "sla",
    }
)

_RU_ENDINGS_ORDERED: tuple[str, ...] = (
    "иями",
    "овать",
    "евать",
    "ивать",
    "ывать",
    "аться",
    "иться",
    "еться",
    "яться",
    "лись",
    "лась",
    "лось",
    "ями",
    "ами",
    "иям",
    "иях",
    "ием",
    "ими",
    "ыми",
    "его",
    "ого",
    "ему",
    "ому",
    "ться",
    "ется",
    "ются",
    "ится",
    "атся",
    "овал",
    "евал",
    "ивал",
    "ывал",
    "ала",
    "али",
    "ало",
    "яла",
    "яли",
    "яло",
    "ила",
    "или",
    "ило",
    "ела",
    "ели",
    "ело",
    "ать",
    "ить",
    "еть",
    "ять",
    "уть",
    "лся",
    "ных",
    "ным",
    "ной",
    "ную",
    "ный",
    "ная",
    "ное",
    "ные",
    "ских",
    "ским",
    "ской",
    "скую",
    "ский",
    "ская",
    "ское",
    "ские",
    "ение",
    "ание",
    "ения",
    "ания",
    "ений",
    "аний",
    "ов",
    "ев",
    "ей",
    "ой",
    "ий",
    "ый",
    "ая",
    "яя",
    "ое",
    "ее",
    "ие",
    "ые",
    "их",
    "ых",
    "им",
    "ым",
    "ую",
    "юю",
    "ия",
    "ии",
    "ию",
    "ам",
    "ям",
    "ах",
    "ях",
    "ом",
    "ем",
    "ал",
    "ял",
    "ил",
    "ел",
    "ол",
    "ул",
    "ет",
    "ит",
    "ут",
    "ют",
    "ат",
    "ят",
    "а",
    "я",
    "о",
    "е",
    "ы",
    "и",
    "у",
    "ю",
    "ь",
)

_EN_ENDINGS_ORDERED: tuple[str, ...] = (
    "ations",
    "ation",
    "ments",
    "ment",
    "ings",
    "ing",
    "ies",
    "ied",
    "ed",
    "es",
    "ly",
    "er",
    "s",
)

_TOKEN_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9+#]+")
_BULLET_LINE_RE = re.compile(r"^\s*(?:[-*•]|(?:\d+[.)]))\s+")
_NUMBER_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)?")

# Расширенный словарь универсальных (в т.ч. не-IT) навыков для аудита резюме
_UNIVERSAL_AUDIT_SKILL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Китайский язык", re.compile(r"(?<![а-яё])(?:китайск\w*|hsk\s*[1-6]?)(?![а-яё])", re.IGNORECASE)),
    ("Английский язык", re.compile(r"(?<![а-яёa-z])(?:английск\w*|english)(?![а-яёa-z])", re.IGNORECASE)),
    ("Письменный перевод", re.compile(r"(?<![а-яё])(?:письменн\w*\s+перевод\w*|перевод\w*\s+(?:документ\w*|договор\w*|текст\w*|контракт\w*))", re.IGNORECASE)),
    ("Устный перевод", re.compile(r"(?<![а-яё])(?:устн\w*\s+перевод\w*|синхронн\w*\s+перевод\w*|последовательн\w*\s+перевод\w*)", re.IGNORECASE)),
    ("ВЭД и закупки", re.compile(r"(?<![а-яё])(?:вэд|внешнеэкономич\w*|закупк\w*|поставщик\w*|таможенн\w*)", re.IGNORECASE)),
    ("Логистика", re.compile(r"(?<![а-яё])(?:логистик\w*|цеп\w*\s+поставок|отгрузк\w*|инвойс\w*)", re.IGNORECASE)),
    ("Документооборот", re.compile(r"(?<![а-яё])(?:документооборот\w*|эдо|делопроизводств\w*|договорн\w*\s+работ\w*)", re.IGNORECASE)),
    ("Деловая переписка", re.compile(r"(?<![а-яё])(?:делов\w*\s+переписк\w*|переговоры|переписк\w*\s+с\s+(?:клиент\w*|поставщик\w*|партнер\w*))", re.IGNORECASE)),
    ("Управление проектами", re.compile(r"(?<![а-яёa-z])(?:управлени\w*\s+проект\w*|project\s+management|agile|scrum|kanban)(?![а-яёa-z])", re.IGNORECASE)),
    ("Аналитика данных", re.compile(r"(?<![а-яёa-z])(?:аналитик\w*\s+данных|data\s+analyt\w*|продуктов\w*\s+аналитик\w*)(?![а-яёa-z])", re.IGNORECASE)),
    ("Автоматизация процессов", re.compile(r"(?<![а-яёa-z])(?:автоматизац\w*|automation)(?![а-яёa-z])", re.IGNORECASE)),
    ("Отчётность", re.compile(r"(?<![а-яё])(?:отчетност\w*|отчётност\w*|сводн\w*\s+таблиц\w*|регулярн\w*\s+отчет\w*)", re.IGNORECASE)),
    ("Копирайтинг", re.compile(r"(?<![а-яёa-z])(?:копирайтинг\w*|редактур\w*|контент-план\w*|copywriting)(?![а-яёa-z])", re.IGNORECASE)),
    ("Маркетинг", re.compile(r"(?<![а-яёa-z])(?:маркетинг\w*|таргет\w*|контекстн\w*\s+реклам\w*|performance\s+marketing)(?![а-яёa-z])", re.IGNORECASE)),
    ("Бухгалтерия", re.compile(r"(?<![а-яё])(?:бухгалтер\w*|первичн\w*\s+документац\w*|налогов\w*\s+учет\w*)", re.IGNORECASE)),
    ("Юриспруденция", re.compile(r"(?<![а-яё])(?:юридическ\w*|правов\w*\s+сопровожден\w*|претензионн\w*)", re.IGNORECASE)),
    ("Техническая поддержка", re.compile(r"(?<![а-яёa-z])(?:техподдержк\w*|техническ\w*\s+поддержк\w*|service\s*desk|help\s*desk)(?![а-яёa-z])", re.IGNORECASE)),
)


def _stem_token(token: str) -> str:
    """Лёгкий детерминированный стеммер для русских и английских слов (без внешних библиотек)."""
    low = token.lower().replace("ё", "е").strip()
    if len(low) <= 3 or low.isdigit():
        return low
    if any("а" <= ch <= "я" for ch in low):
        for suf in _RU_ENDINGS_ORDERED:
            if low.endswith(suf) and len(low) - len(suf) >= 3:
                return low[: -len(suf)]
        return low
    if any("a" <= ch <= "z" for ch in low) and len(low) >= 5:
        for suf in _EN_ENDINGS_ORDERED:
            if low.endswith(suf) and len(low) - len(suf) >= 3:
                return low[: -len(suf)]
    return low


def _extract_content_stems(text: str) -> list[str]:
    """Извлекает список стеммов содержательных слов (без служебных предлогов и знаков препинания)."""
    stems: list[str] = []
    for raw in _TOKEN_WORD_RE.findall(text or ""):
        low = raw.lower().replace("ё", "е")
        if low in _AUDIT_STOPWORDS:
            continue
        if len(low) == 1 and not low.isdigit():
            continue
        stems.append(_stem_token(low))
    return stems


def _extract_numbers_set(text: str) -> set[str]:
    """Извлекает все числовые значения в нормализованном виде (запятая -> точка)."""
    return {m.replace(",", ".") for m in _NUMBER_TOKEN_RE.findall(text or "")}


def _extract_company_markers(text: str) -> set[str]:
    """Извлекает явные упоминания компаний, юрлиц и крупных брендов для анти-галлюцинационной проверки."""
    markers: set[str] = set()
    if not text:
        return markers
    for m in _LEGAL_COMPANY_RE.finditer(text):
        norm = re.sub(r"[\s«»\"']+", " ", m.group(0)).strip().lower().replace("ё", "е")
        if norm:
            markers.add(f"legal:{norm}")
    for m in _EXPLICIT_COMPANY_CONTEXT_RE.finditer(text):
        ent = (m.group(1) or m.group(2) or "").strip()
        ent_low = ent.lower().replace("ё", "е")
        if ent_low and ent_low not in _NON_COMPANY_CAP_WORDS and ent_low not in _AUDIT_STOPWORDS:
            markers.add(f"ctx:{ent_low}")
    for brand_key, pat in _KNOWN_COMPANY_BRANDS:
        if pat.search(text):
            markers.add(f"brand:{brand_key}")
    return markers


def _count_water_hits(text: str) -> int:
    hits = sum(1 for pat in _WATER_PHRASE_PATTERNS if pat.search(text))
    stems = set(_extract_content_stems(text))
    hits += len(stems & _WATER_STEMS)
    return hits


def _is_meaningful_edit(
    before: str,
    after: str,
    *,
    source_corpus: str = "",
    allowed_numbers: set[str] | None = None,
    allowed_entities: set[str] | None = None,
) -> bool:
    """Жёсткий анти-мусорный фильтр правок резюме.

    Отбрасывает:
    - пустой/отсутствующий `before` или `after`, либо совпадение после нормализации;
    - перестановки тех же слов (Jaccard / multiset совпадение стеммов > 0.85 без конкретики,
      сокращения воды или превращения длинного абзаца в маркированный список);
    - пустые замены синонимов без заметного изменения длины и без новой конкретики;
    - выдуманные цифры/проценты/стаж и несуществующие названия компаний.
    """
    if not isinstance(before, str) or not isinstance(after, str):
        return False

    b_clean = sanitize_dashes(before).strip()
    a_clean = sanitize_dashes(after).strip()
    if len(b_clean) < 3 or len(a_clean) < 3:
        return False

    b_norm = re.sub(r"\W+", " ", b_clean.lower().replace("ё", "е")).strip()
    a_norm = re.sub(r"\W+", " ", a_clean.lower().replace("ё", "е")).strip()
    if not b_norm or not a_norm or b_norm == a_norm:
        return False

    if contains_deception_advice(a_clean):
        return False

    # 1. Анти-галлюцинация по цифрам/метрикам: в `after` не должно появляться выдуманных чисел
    ref_blob = f"{b_clean}\n{source_corpus}" if source_corpus else b_clean
    known_nums = set(allowed_numbers) if allowed_numbers is not None else set()
    known_nums.update(_extract_numbers_set(ref_blob))
    after_nums = _extract_numbers_set(a_clean)
    if after_nums - known_nums:
        return False

    # 2. Анти-галлюцинация по компаниям и юрлицам
    known_companies = set(allowed_entities) if allowed_entities is not None else set()
    known_companies.update(_extract_company_markers(ref_blob))
    after_companies = _extract_company_markers(a_clean)
    if after_companies - known_companies:
        return False

    # 3. Токенно-лемматизированное сравнение (Jaccard + multiset overlap)
    b_stems = _extract_content_stems(b_clean)
    a_stems = _extract_content_stems(a_clean)
    if not b_stems or not a_stems:
        return False

    b_set = set(b_stems)
    a_set = set(a_stems)
    union_len = len(b_set | a_set)
    jaccard = (len(b_set & a_set) / union_len) if union_len else 1.0

    b_cnt = Counter(b_stems)
    a_cnt = Counter(a_stems)
    inter_multiset = sum((b_cnt & a_cnt).values())
    max_multiset = max(sum(b_cnt.values()), sum(a_cnt.values()), 1)
    multiset_sim = inter_multiset / max_multiset

    # Проверяем реальные полезные трансформации:
    # (а) структурирование сплошного длинного абзаца в маркированный список
    b_bullets = sum(1 for ln in b_clean.splitlines() if _BULLET_LINE_RE.match(ln))
    a_bullets = sum(1 for ln in a_clean.splitlines() if _BULLET_LINE_RE.match(ln))
    added_real_structure = b_bullets == 0 and a_bullets >= 2 and len(b_clean) >= 90

    # (б) реальное сокращение «воды» и канцеляризмов
    water_before = _count_water_hits(b_clean)
    water_after = _count_water_hits(a_clean)
    len_reduction = (len(b_clean) - len(a_clean)) / max(len(b_clean), 1)

    # (в) добавление новых содержательных (не шаблонных) терминов
    added_stems = a_set - b_set
    removed_stems = b_set - a_set
    concrete_added = {s for s in added_stems if s not in _GENERIC_SWAP_STEMS and len(s) >= 2}
    cut_water = water_before > water_after and (len_reduction >= 0.15 or bool(concrete_added))

    # Жёсткий барьер от перестановки слов (Jaccard или multiset > 0.85)
    if jaccard > 0.85 or multiset_sim > 0.85:
        if not (added_real_structure or cut_water or len(concrete_added) >= 2):
            return False

    # Также отсекаем косметическую перестановку с изменением 1 служебного слова (например, 80-85% и без новой конкретики)
    if (jaccard >= 0.80 or multiset_sim >= 0.80) and not concrete_added and not added_real_structure and not cut_water:
        return False

    # 4. Отсев пустой замены синонимов при почти неизменной длине
    len_delta_ratio = abs(len(a_clean) - len(b_clean)) / max(len(b_clean), 1)
    if not added_real_structure and not cut_water:
        # Все добавленные слова - общие глаголы/канцелярские синонимы без конкретики
        if added_stems and not concrete_added and len_delta_ratio < 0.35:
            return False
        # Поменялось ровно <= 1 слово без добавления конкретных инструментов/результата и почти той же длины
        if len(added_stems) <= 1 and len(removed_stems) <= 1 and len_delta_ratio < 0.22:
            # Исключение: если заменили размытое слово конкретным каноническим навыком (например, "таблицы" -> "PostgreSQL")
            if not (extract_canonical_skills(a_clean) - extract_canonical_skills(b_clean)):
                return False

    # 5. Если ничего не добавлено, структура не изменилась и текст сократился менее чем на 15% - правка пустая
    if not added_stems and not added_real_structure and len_reduction < 0.15:
        return False

    return True


def _extract_base_resume_text(profile: Any, resume_text_override: str | None = None) -> str:
    """Извлекает полный исходный текст резюме пользователя из override или профиля."""
    if resume_text_override is not None and str(resume_text_override).strip():
        return sanitize_dashes(str(resume_text_override))

    p = to_plain_dict(profile)
    direct = str(p.get("resume_text") or "").strip()
    if direct:
        return sanitize_dashes(direct)

    pf = extract_profile_facts(profile)
    bio = (pf["bio"] or pf["resume_summary"]).strip()

    # Если у пользователя уже заполнен текст резюме/bio - возвращаем его без синтетических обёрток
    if bio:
        return sanitize_dashes(bio)

    # Иначе аккуратно собираем исходный текст из заполненных полей профиля
    sections: list[str] = []
    if pf["role"]:
        sections.append(f"Желаемая должность: {pf['role']}")
    if bio:
        sections.append(f"О себе\n{bio}")

    skills_parts = [
        *pf["hands_on_experience"],
        *pf["ai_assisted_stack"],
        *pf["confirmed_skills"],
    ]
    if skills_parts:
        sections.append("Ключевые навыки\n" + "\n".join(f"- {s}" for s in skills_parts[:8]))

    if pf["cases"]:
        sections.append("Опыт и проекты\n" + "\n".join(f"- {c}" for c in pf["cases"][:6]))

    if pf["languages"]:
        lang_lines = [f"- {k.upper()}: {v}" for k, v in pf["languages"].items()]
        sections.append("Языки\n" + "\n".join(lang_lines))

    return sanitize_dashes("\n\n".join(sections)) if sections else sanitize_dashes(bio)


def _extract_audit_skills_from_text(text: str) -> set[str]:
    """Извлекает IT- и универсальные (не-IT) навыки для честного аудита резюме."""
    found = extract_canonical_skills(text)
    if not text:
        return found
    for label, pat in _UNIVERSAL_AUDIT_SKILL_PATTERNS:
        if pat.search(text):
            found.add(label)
    return found


def _analyze_skills_against_vacancies(
    pf: dict[str, Any],
    base_resume_text: str,
    vacancies: list[dict[str, Any]],
    target_vacancy: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Сопоставляет навыки профиля с живыми вакансиями -> (highlight_skills, market_gaps)."""
    hands_on_set, other_pos_set, hard_no_set = extract_profile_skill_sets(pf)
    skill_matcher = _build_profile_skill_matcher(pf, hands_on_set, other_pos_set, hard_no_set)
    excluded_low = [x.lower() for x in pf["excluded_projects"] if x]

    # Дополняем индекс профиля универсальными навыками (не только IT) из резюме и полей профиля
    pos_corpus = "\n".join([base_resume_text, *_collect_positive_profile_chunks(pf)])
    profile_universal = _extract_audit_skills_from_text(pos_corpus) - hard_no_set
    hard_no_universal = _extract_audit_skills_from_text(
        "\n".join(_build_strict_hard_no_lines(pf))
    )
    profile_universal -= hard_no_universal

    # Также учитываем собственные фразы профиля (например, нестандартные навыки)
    custom_profile_skills: list[str] = []
    for raw_line in (*pf["hands_on_experience"], *pf["confirmed_skills"], *pf["must_have"]):
        for chunk in re.split(r"[,;\n]+", raw_line):
            clean = re.sub(r"\([^)]*\)", "", chunk).strip(" -•*\t.")
            if 2 <= len(clean) <= 38 and len(clean.split()) <= 3:
                if clean.lower() not in {x.lower() for x in custom_profile_skills}:
                    custom_profile_skills.append(clean)

    pool = list(vacancies)
    if target_vacancy is not None:
        tv_id = target_vacancy.get("id")
        if tv_id is None or not any(v.get("id") == tv_id for v in pool):
            pool.insert(0, target_vacancy)

    freq: Counter[str] = Counter()
    target_skills: set[str] = set()
    total_vacs = len(pool)

    for vac in pool:
        title = str(vac.get("title") or "")
        desc = str(vac.get("description") or "")[:2500]
        gaps = str(vac.get("ats_gaps") or "")[:300]
        blob = f"{title} {desc} {gaps}"
        vac_skills = _extract_audit_skills_from_text(blob)
        blob_low = blob.lower().replace("ё", "е")
        for csk in custom_profile_skills:
            c_low = csk.lower().replace("ё", "е")
            if re.search(rf"(?<![a-zа-я0-9]){re.escape(c_low)}(?![a-zа-я0-9])", blob_low):
                vac_skills.add(csk)

        for sk in vac_skills:
            if any(ex in sk.lower() for ex in excluded_low):
                continue
            freq[sk] += 1
            if target_vacancy is not None and vac is target_vacancy:
                target_skills.add(sk)

    highlight_skills: list[dict[str, Any]] = []
    market_gaps: list[dict[str, Any]] = []

    ranked = sorted(
        freq.items(),
        key=lambda kv: (kv[0] in target_skills, kv[1], kv[0].lower()),
        reverse=True,
    )
    resume_low = base_resume_text.lower().replace("ё", "е")

    for sk, cnt in ranked:
        if sk in hard_no_set or sk in hard_no_universal:
            in_prof = False
        else:
            in_prof = (
                sk in profile_universal
                or is_skill_in_profile(sk, skill_matcher)
                or sk in custom_profile_skills
            )

        if in_prof:
            if len(highlight_skills) >= 8:
                continue
            in_top_resume = sk.lower().replace("ё", "е") in resume_low[:350]
            if sk in target_skills and target_vacancy is not None:
                v_title = sanitize_dashes(str(target_vacancy.get("title") or "выбранной вакансии"))[:60]
                why = (
                    f"Ключевой навык для «{v_title}» (встречается в {cnt} из {total_vacs} вакансий). "
                    + (
                        "Уже заметен вверху резюме - подкрепи его конкретной задачей."
                        if in_top_resume
                        else "Подними выше в блок ключевых навыков и краткое описание опыта."
                    )
                )
            else:
                why = (
                    f"Подтверждён в профиле и встречается в {cnt} из {total_vacs} вакансий - "
                    + (
                        "усиль конкретным рабочим примером в опыте."
                        if in_top_resume
                        else "вынеси на первый экран резюме, чтобы проходить первичный скрининг."
                    )
                )
            highlight_skills.append({"skill": sk, "frequency": int(cnt), "why": sanitize_dashes(why)})
        else:
            if len(market_gaps) >= 8:
                continue
            note = (
                f"Встречается в {cnt} из {total_vacs} вакансий, но отсутствует в резюме. "
                "Не дописывай коммерческий опыт, если его нет - при наличии базовой практики "
                "укажи это честно в отдельном блоке самостоятельного изучения."
            )
            market_gaps.append({"skill": sk, "frequency": int(cnt), "note": sanitize_dashes(note)})

    # Если вакансий нет, но в профиле есть подтверждённые навыки - даём честную опору по профилю
    if not highlight_skills and (hands_on_set or profile_universal):
        for sk in sorted(hands_on_set | profile_universal)[:6]:
            highlight_skills.append(
                {
                    "skill": sk,
                    "frequency": 0,
                    "why": "Подтверждённый навык профиля - стоит явно закрепить в верхнем блоке резюме.",
                }
            )

    return highlight_skills, market_gaps


class _AuditEditItemSchema(BaseModel):
    section: str = "Общее"
    before: str = ""
    after: str = ""
    why: str = ""
    category: str = "clarity"


class _ResumeAuditSchema(BaseModel):
    edits: list[_AuditEditItemSchema] = Field(default_factory=list)

    @field_validator("edits", mode="before")
    @classmethod
    def _coerce_edits(cls, v: Any) -> list[Any]:
        if not v:
            return []
        items = [v] if isinstance(v, Mapping) else (list(v) if isinstance(v, list) else [])
        out: list[Any] = []
        for item in items:
            if isinstance(item, _AuditEditItemSchema):
                out.append(item)
            elif isinstance(item, Mapping):
                out.append(
                    {
                        "section": str(item.get("section") or "Общее").strip(),
                        "before": str(item.get("before") or "").strip(),
                        "after": str(item.get("after") or "").strip(),
                        "why": str(item.get("why") or item.get("reason") or "").strip(),
                        "category": str(item.get("category") or "clarity").strip().lower(),
                    }
                )
        return out


def _locate_substring_in_resume(base_text: str, fragment: str) -> str | None:
    """Находит точный или пробельно-нормализованный срез `fragment` внутри `base_text`."""
    if not base_text or not fragment:
        return None
    frag_clean = fragment.strip()
    if not frag_clean:
        return None
    if frag_clean in base_text:
        return frag_clean

    # Пробельно-нечувствительный поиск с допуском на разные типы дефисов
    parts = re.split(r"\s+", frag_clean)
    if not parts:
        return None
    pat_parts = [re.escape(p).replace(r"\-", r"[-–—]") for p in parts]
    flex_re = re.compile(r"\s+".join(pat_parts), re.IGNORECASE)
    m = flex_re.search(base_text)
    if m:
        return base_text[m.start() : m.end()]
    return None


_SECTION_HEADER_CANDIDATE_RE = re.compile(
    r"^(?:#{1,3}\s+)?("
    r"о себе|кратко о себе|профиль|резюме|желаемая должность|целевая должность|"
    r"ключевые навыки|навыки|стек|технологии|инструменты|"
    r"опыт работы|опыт и достижения|опыт|проекты|достижения|кейсы|"
    r"языки|иностранные языки|образование|курсы|сертификаты|контакты|"
    r"summary|about|target role|skills|key skills|experience|experience and achievements|"
    r"projects|languages|education|contacts"
    r")\s*:?$",
    re.IGNORECASE,
)


def _segment_resume_blocks(base_resume_text: str) -> list[tuple[str, str]]:
    """Разбивает резюме на пары (section_name, block_text) для точечного детерминированного аудита."""
    blocks: list[tuple[str, str]] = []
    current_section = "О себе"
    for raw_line in (base_resume_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_hdr = _SECTION_HEADER_CANDIDATE_RE.match(line)
        if m_hdr:
            current_section = m_hdr.group(1).strip().capitalize()
            continue
        if line.startswith("#"):
            current_section = line.lstrip("#").strip(" :").capitalize() or current_section
            continue
        blocks.append((current_section, line))
    return blocks


def _strip_water_from_line(line: str) -> str:
    """Убирает типовые канцеляризмы и пустые клише, сохраняя фактическую основу строки."""
    res = line
    # Убираем вводные бюрократические штампы
    res = re.sub(
        r"^\s*([-*•]\s*)?(?:в\s+мои\s+(?:ежедневн\w*\s+)?(?:должностн\w*\s+)?обязанности\s+входил[оаи]?\s*[:\-]?\s*)",
        r"\1",
        res,
        flags=re.IGNORECASE,
    )
    res = re.sub(
        r"\b(?:осуществля\w*|занима\w*)\s+(?:работ\w*\s+по|деятельност\w*\s+по|выполнени\w*|ведени\w*)\s*",
        "",
        res,
        flags=re.IGNORECASE,
    )
    res = re.sub(
        r"\b(?:стрессоустойчив\w*|коммуникабельн\w*|пунктуальн\w*|быстро\s+обучаем\w*|легкообучаем\w*|"
        r"высокая\s+ответственност\w*|ответственн\w*\s+подход|уверенн\w*\s+пользовател\w*\s+пк|"
        r"легко\s+нахожу\s+общий\s+язык|нацелен\w*\s+на\s+результат|являюсь\s+специалистом)\s*[,;.]?\s*",
        "",
        res,
        flags=re.IGNORECASE,
    )
    res = re.sub(r"\s*[,;]{2,}\s*", ", ", res)
    res = re.sub(r"\s{2,}", " ", res).strip(" ,;.")
    if res and res[0].islower():
        res = res[0].upper() + res[1:]
    return res


def _split_wall_of_text_to_bullets(paragraph: str) -> str:
    """Разбивает длинный нечитаемый абзац на короткие пункты маркированного списка."""
    clean = paragraph.strip()
    parts = [p.strip(" .;,-") for p in re.split(r"(?<=[.!?])\s+|;\s+", clean) if p.strip(" .;,-")]
    if len(parts) < 2:
        parts = [p.strip(" .;,-") for p in re.split(r",\s+(?=[А-Яа-яA-Za-z]{4,})", clean) if len(p.strip()) >= 18]
    if len(parts) < 2:
        return clean
    bullets: list[str] = []
    for p in parts[:5]:
        item = p[0].upper() + p[1:] if p and p[0].islower() else p
        bullets.append(f"- {item}")
    return "\n".join(bullets)


_SKILL_DEDUP_STOPWORDS: frozenset[str] = frozenset(
    {"и", "или", "в", "во", "на", "по", "с", "со", "к", "для", "из", "от", "and", "or", "of", "in", "with"}
)


def _skill_token_set(text: str) -> frozenset[str]:
    """Возвращает нормализованное множество значимых слов навыка (без регистра и союзов)."""
    cleaned = str(text or "").lower().replace("ё", "е")
    tokens = re.findall(r"[a-zа-я0-9+#.]+", cleaned)
    meaningful = {tok for tok in tokens if tok not in _SKILL_DEDUP_STOPWORDS}
    return frozenset(meaningful or tokens)


def _build_deterministic_audit_edits(
    base_resume_text: str,
    pf: dict[str, Any],
    highlight_skills: list[dict[str, Any]],
    full_grounding_corpus: str,
    guard_ctx: dict[str, Any],
) -> list[dict[str, str]]:
    """Детерминированный fallback-аудитор: формирует конкретные и полезные правки без LLM."""
    if not base_resume_text.strip():
        return []

    blocks = _segment_resume_blocks(base_resume_text)
    candidates: list[dict[str, str]] = []
    used_befores: set[str] = set()

    def _try_add(section: str, before: str, after: str, why: str, category: AuditCategory) -> None:
        b_exact = _locate_substring_in_resume(base_resume_text, before) or before.strip()
        if not b_exact or b_exact.lower() in used_befores:
            return
        a_clean = sanitize_dashes(after)
        w_clean = sanitize_dashes(why)
        if not _is_meaningful_edit(b_exact, a_clean, source_corpus=full_grounding_corpus):
            return
        if violates_honesty(a_clean, **guard_ctx) or violates_honesty(w_clean, **guard_ctx):
            return
        used_befores.add(b_exact.lower())
        candidates.append(
            {
                "section": sanitize_dashes(section) or "Общее",
                "before": b_exact,
                "after": a_clean,
                "why": w_clean,
                "category": category,
            }
        )

    # 1. Clarity: чистка канцеляризмов и пустых клише
    for sec, line in blocks:
        if _count_water_hits(line) >= 1 and len(line) >= 35:
            stripped = _strip_water_from_line(line)
            if stripped and len(stripped) >= 15:
                _try_add(
                    sec,
                    line,
                    stripped,
                    "Убраны шаблонные клише и канцеляризмы - рекрутер сразу видит суть опыта без «воды».",
                    "clarity",
                )
            elif len(line) >= 35 and pf["role"]:
                top_sk = ", ".join(h["skill"] for h in highlight_skills[:3])
                replacement = (
                    f"Специализация: {pf['role']} ({top_sk})."
                    if top_sk
                    else f"Специализация: {pf['role']}."
                )
                _try_add(
                    sec,
                    line,
                    replacement,
                    "Заменена шаблонная строка с общими прилагательными на конкретный профиль и реальный стек.",
                    "clarity",
                )

    # 2. Structure: разбивка длинных сплошных абзацев («стен текста») на сканируемые пункты
    for sec, line in blocks:
        if len(line) >= 165 and not _BULLET_LINE_RE.match(line):
            bulleted = _split_wall_of_text_to_bullets(line)
            if bulleted != line:
                _try_add(
                    sec,
                    line,
                    bulleted,
                    "Длинный сплошной абзац разбит на короткие пункты - так резюме сканируется за 10 секунд.",
                    "structure",
                )

    # 3. Keywords: вывод востребованных подтверждённых навыков из профиля в блок навыков/начало резюме
    missing_from_skills_line: list[str] = []
    seen_missing_token_sets: list[frozenset[str]] = []
    resume_low = base_resume_text.lower().replace("ё", "е")
    existing_segment_token_sets: list[frozenset[str]] = []
    for raw_seg in re.split(r"[\n,;.|]+", base_resume_text):
        seg_tokens = _skill_token_set(raw_seg)
        if seg_tokens:
            existing_segment_token_sets.append(seg_tokens)

    skills_anchor: tuple[str, str] | None = None
    for sec, line in blocks:
        if any(k in sec.lower() for k in ("навык", "стек", "skill", "технолог")) or line.lower().startswith(
            ("навыки:", "ключевые навыки:", "стек:", "skills:")
        ):
            skills_anchor = (sec, line)
            break
    if skills_anchor is None and blocks:
        skills_anchor = blocks[0]
    anchor_tokens = _skill_token_set(skills_anchor[1]) if skills_anchor is not None else frozenset()

    for h in highlight_skills:
        sk = h["skill"]
        sk_low = sk.lower().replace("ё", "е")
        sk_tokens = _skill_token_set(sk)
        if sk_low in resume_low:
            continue
        if sk_tokens and (
            sk_tokens <= anchor_tokens
            or any(sk_tokens <= seg_t or sk_tokens == seg_t for seg_t in existing_segment_token_sets)
            or any(sk_tokens <= seen_t or seen_t <= sk_tokens for seen_t in seen_missing_token_sets)
        ):
            continue
        missing_from_skills_line.append(sk)
        if sk_tokens:
            seen_missing_token_sets.append(sk_tokens)

    if missing_from_skills_line and skills_anchor is not None:
        sec, line = skills_anchor
        add_str = ", ".join(missing_from_skills_line[:4])
        if line.endswith("."):
            after_kw = f"{line[:-1]}, {add_str}."
        else:
            after_kw = f"{line}, {add_str}" if len(line) < 120 else f"{line}\nКлючевые навыки: {add_str}"
        _try_add(
            sec,
            line,
            after_kw,
            "Подняты подтверждённые навыки из профиля, которые регулярно встречаются в целевых вакансиях.",
            "keywords",
        )

    # 4. Impact: усиление пассивных/размытых формулировок обязанностей конкретными инструментами или результатом
    passive_re = re.compile(
        r"^(?:[-*•]\s*)?(?:занимал\w*|работал\w*\s+с|помогал\w*|участвовал\w*\s+в|делал\w*|выполнял\w*|отвечал\w*\s+за)\b",
        re.IGNORECASE,
    )
    confirmed_tools = [h["skill"] for h in highlight_skills[:3]]
    for sec, line in blocks:
        if len(candidates) >= 7:
            break
        if passive_re.search(line) and len(line) <= 130:
            body_part = re.sub(r"^\s*[-*•]\s*", "", line).strip(" .")
            prefix = "- " if _BULLET_LINE_RE.match(line) else ""
            # Подбираем подтверждённые инструменты, которых ещё нет в этой строке (по подстроке и токенам)
            body_tokens = _skill_token_set(body_part)
            extra_tools = [
                t
                for t in confirmed_tools
                if t.lower() not in body_part.lower()
                and not (_skill_token_set(t) and _skill_token_set(t) <= body_tokens)
            ][:2]
            if extra_tools:
                tools_str = ", ".join(extra_tools)
                improved = (
                    f"{prefix}{body_part} с применением {tools_str} "
                    "(итог: [уточнить: конкретный рабочий результат или объём])"
                )
            else:
                improved = (
                    f"{prefix}{body_part}: "
                    "указать личный вклад и измеримый итог [уточнить: что именно ускорили или улучшили]"
                )
            _try_add(
                sec,
                line,
                improved,
                "Общая формулировка процесса переведена в формат «действие - инструмент - результат» без выдумки цифр.",
                "impact",
            )

    # 5. Impact: если в профиле есть реальный кейс, которого ещё нет в тексте резюме - предлагаем добавить
    if pf["cases"] and blocks and len(candidates) < 6:
        for case_text in pf["cases"][:2]:
            c_clean = sanitize_dashes(case_text).strip(" -•")
            if len(c_clean) < 25:
                continue
            if c_clean[:35].lower() in base_resume_text.lower():
                continue
            exp_anchor = next(
                ((s, ln) for s, ln in blocks if any(k in s.lower() for k in ("опыт", "проект", "experience", "о себе"))),
                blocks[-1],
            )
            sec, line = exp_anchor
            _try_add(
                sec,
                line,
                f"{line}\n- Практический кейс: {c_clean}",
                "В резюме добавлен реальный подтверждённый кейс из профиля - предметные примеры сильнее общих фраз.",
                "impact",
            )
            break

    # Присваиваем стабильные id
    out: list[dict[str, str]] = []
    for idx, item in enumerate(candidates[:8], start=1):
        out.append({"id": f"edit_{idx}", **item})
    return out


def audit_resume(
    profile: dict[str, Any] | Any,
    vacancies: list[dict[str, Any]] | Iterable[Any] | None = None,
    vacancy_id: int | str | None = None,
    *,
    router: Any = None,
    llm_router: Any = None,
    resume_text: str | None = None,
) -> dict[str, Any]:
    """Проводит честный, предметный аудит резюме с LLM + строгим анти-мусорным фильтром и fallback.

    Возвращает:
    - `edits`: до 8 конкретных правок `{id, section, before, after, why, category}`;
    - `highlight_skills`: реальные навыки профиля, востребованные в живых вакансиях;
    - `market_gaps`: частые требования рынка вне резюме (справочно, без навязывания выдумок);
    - `base_resume_text`: исходный полный текст резюме пользователя.
    """
    pf = extract_profile_facts(profile)
    base_resume_text = _extract_base_resume_text(profile, resume_text_override=resume_text)
    active_router = router if router is not None else llm_router

    vac_list: list[dict[str, Any]] = []
    if isinstance(vacancies, Iterable) and not isinstance(vacancies, (str, bytes, Mapping)):
        for raw_v in vacancies:
            vd = raw_v if type(raw_v) is dict else to_plain_dict(raw_v)
            if vd:
                vac_list.append(vd)

    target_vacancy: dict[str, Any] | None = None
    if vacancy_id is not None and str(vacancy_id).strip():
        vid_str = str(vacancy_id).strip()
        for v in vac_list:
            if v.get("id") is not None and str(v.get("id")).strip() == vid_str:
                target_vacancy = v
                break

    highlight_skills, market_gaps = _analyze_skills_against_vacancies(
        pf,
        base_resume_text,
        vac_list,
        target_vacancy=target_vacancy,
    )

    guard_ctx = build_honesty_guard_context(pf)
    full_grounding_corpus = "\n".join(
        [
            base_resume_text,
            pf["bio"],
            pf["resume_summary"],
            pf["role"],
            pf["name"],
            *pf["hands_on_experience"],
            *pf["ai_assisted_stack"],
            *pf["confirmed_skills"],
            *pf["confirmed_domains"],
            *pf["experience_breakdown"],
            *pf["cases"],
            *(f"{k}: {v}" for k, v in pf["languages"].items()),
        ]
    )

    edits: list[dict[str, str]] = []
    used_llm = False

    if active_router is not None and base_resume_text.strip():
        hi_lines = ", ".join(f"{h['skill']} ({h['frequency']})" for h in highlight_skills[:8]) or "нет данных"
        gap_lines = ", ".join(f"{g['skill']} ({g['frequency']})" for g in market_gaps[:6]) or "нет данных"
        target_vac_block = ""
        if target_vacancy is not None:
            target_vac_block = (
                f"\nЦЕЛЕВАЯ ВАКАНСИЯ:\n"
                f"Название: {target_vacancy.get('title') or ''}\n"
                f"Компания: {target_vacancy.get('company') or ''}\n"
                f"Описание: {str(target_vacancy.get('description') or '')[:1400]}\n"
            )

        system_prompt = (
            "Ты строгий редактор резюме (Resume Studio). Проведи честный, предметный аудит резюме кандидата.\n"
            "ПРЕДЛАГАЙ ТОЛЬКО КОНКРЕТНЫЕ, ДЕЙСТВИТЕЛЬНО ПОЛЕЗНЫЕ ПРАВКИ (от 3 до 8 штук).\n"
            "СТРОГИЕ ПРАВИЛА:\n"
            "1. Поле `before` ДОЛЖНО быть точной цитатой (строкой или абзацем) из исходного текста резюме.\n"
            "2. Поле `after` должно реально усиливать фрагмент одним из способов:\n"
            "   - clarity: убрать канцеляризмы, клише и воду, сделать мысль короче и яснее;\n"
            "   - impact: перевести пассивное описание процесса в формат «действие - инструмент - результат» "
            "СТРОГО на фактах профиля (если нужен показатель, пиши [уточнить: реальный показатель], но НЕ выдумывай цифры);\n"
            "   - keywords: встроить реальные подтверждённые навыки кандидата из блока highlight_skills;\n"
            "   - structure: разбить длинный сплошной абзац на короткие пункты `- `.\n"
            "3. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО:\n"
            "   - просто менять слова местами без новой пользы;\n"
            "   - делать пустую замену синонима («делал отчеты» -> «выполнял отчеты»);\n"
            "   - выдумывать цифры, проценты, годы опыта, названия компаний или навыки из market_gaps / hard_no_claims;\n"
            "   - использовать длинные и средние тире (только обычный дефис `-`, запятые или двоеточие).\n"
            "4. `category` строго одно из: clarity | impact | keywords | structure.\n\n"
            "ВЕРНИ СТРОГО JSON:\n"
            "{\n"
            '  "edits": [\n'
            '    {"section": "Опыт работы", "before": "точная цитата", "after": "усиленный вариант", '
            '"why": "коротко зачем", "category": "impact"}\n'
            "  ]\n"
            "}"
        )
        user_prompt = (
            f"ТЕКСТ РЕЗЮМЕ КАНДИДАТА:\n{base_resume_text[:4500]}\n\n"
            f"ПОДТВЕРЖДЁННЫЕ ФАКТЫ ПРОФИЛЯ:\n"
            f"Роль: {pf['role'] or 'не указана'}\n"
            f"Опыт руками: {'; '.join(pf['hands_on_experience'][:6]) or 'нет'}\n"
            f"Стек с ИИ: {'; '.join(pf['ai_assisted_stack'][:6]) or 'нет'}\n"
            f"Запрещено заявлять (hard_no): {'; '.join(pf['hard_no_claims'][:6]) or 'нет'}\n"
            f"Реальные кейсы: {'; '.join(pf['cases'][:4]) or 'нет'}\n"
            f"Подтверждённые навыки с высоким спросом (можно поднимать выше): {hi_lines}\n"
            f"Пробелы рынка (НЕ дописывать как опыт): {gap_lines}\n"
            f"{target_vac_block}"
        )

        parsed = call_router_structured(active_router, system_prompt, user_prompt, _ResumeAuditSchema)
        if isinstance(parsed, _ResumeAuditSchema):
            used_llm = True
            seen_before_low: set[str] = set()
            gap_skill_names = {g["skill"] for g in market_gaps}
            for item in parsed.edits:
                b_exact = _locate_substring_in_resume(base_resume_text, item.before)
                if not b_exact:
                    continue
                if b_exact.lower() in seen_before_low:
                    continue
                a_clean = sanitize_dashes(item.after)
                w_clean = sanitize_dashes(item.why) or "Делает формулировку конкретнее и заметнее для рекрутера."
                sec_clean = sanitize_dashes(item.section) or "Общее"
                cat_clean = item.category.strip().lower()
                if cat_clean not in _VALID_AUDIT_CATEGORIES:
                    cat_clean = "clarity"

                if not _is_meaningful_edit(b_exact, a_clean, source_corpus=full_grounding_corpus):
                    continue
                if violates_honesty(a_clean, **guard_ctx) or violates_honesty(w_clean, **guard_ctx):
                    continue
                # Не пропускаем правки, которые приписывают отсутствующие навыки из market_gaps
                newly_added_skills = _extract_audit_skills_from_text(a_clean) - _extract_audit_skills_from_text(
                    full_grounding_corpus
                )
                if newly_added_skills & gap_skill_names:
                    continue

                seen_before_low.add(b_exact.lower())
                edits.append(
                    {
                        "id": f"edit_{len(edits) + 1}",
                        "section": sec_clean,
                        "before": b_exact,
                        "after": a_clean,
                        "why": w_clean,
                        "category": cat_clean,
                    }
                )
                if len(edits) >= 8:
                    break

    # Если LLM недоступен или после жёсткого анти-мусорного фильтра осталось мало правок - дополняем fallback
    if len(edits) < 2 and base_resume_text.strip():
        fallback_edits = _build_deterministic_audit_edits(
            base_resume_text,
            pf,
            highlight_skills,
            full_grounding_corpus,
            guard_ctx,
        )
        existing_low = {e["before"].lower() for e in edits}
        for fb in fallback_edits:
            if fb["before"].lower() in existing_low:
                continue
            existing_low.add(fb["before"].lower())
            edits.append({**fb, "id": f"edit_{len(edits) + 1}"})
            if len(edits) >= 8:
                break

    result: dict[str, Any] = {
        "edits": edits[:8],
        "highlight_skills": highlight_skills[:8],
        "market_gaps": market_gaps[:8],
        "base_resume_text": base_resume_text,
        "used_llm": used_llm,
    }
    if target_vacancy is not None:
        result["target_vacancy_title"] = sanitize_dashes(str(target_vacancy.get("title") or ""))
    return sanitize_dashes_deep(result)


def _insert_into_section(text: str, section: str, content: str) -> str:
    """Безопасно вставляет `content` в нужную секцию текста резюме (или добавляет секцию в конец)."""
    clean_content = content.strip()
    if not clean_content:
        return text
    if not text.strip():
        return f"{section}\n{clean_content}" if section else clean_content

    sec_low = section.strip().lower()
    if sec_low:
        lines = text.splitlines()
        header_idx: int | None = None
        for i, ln in enumerate(lines):
            stripped = ln.strip().lstrip("#").strip(" :").lower()
            if stripped == sec_low or (len(sec_low) >= 4 and sec_low in stripped and len(stripped) <= 45):
                header_idx = i
                break

        if header_idx is not None:
            # Ищем конец секции (следующий заголовок секции или конец текста)
            insert_at = len(lines)
            for j in range(header_idx + 1, len(lines)):
                cand = lines[j].strip()
                if not cand:
                    continue
                if cand.startswith("#") or _SECTION_HEADER_CANDIDATE_RE.match(cand):
                    insert_at = j
                    break
            # Вставляем перед хвостовыми пустыми строками внутри секции
            while insert_at > header_idx + 1 and not lines[insert_at - 1].strip():
                insert_at -= 1
            new_lines = [*lines[:insert_at], clean_content, *lines[insert_at:]]
            return "\n".join(new_lines)

    if section and section.strip().lower() not in ("общее", "general"):
        return f"{text.rstrip()}\n\n{section.strip()}\n{clean_content}"
    return f"{text.rstrip()}\n\n{clean_content}"


def _clean_assembled_resume_text(text: str) -> str:
    """Нормализует переводы строк, убирает длинные тире и схлопывает двойные пустые строки."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    raw = sanitize_dashes(raw)
    lines = [ln.rstrip() for ln in raw.splitlines()]
    joined = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", joined)


def assemble_improved_resume(
    base_resume_text: str,
    accepted_edits: list[dict[str, Any]] | Iterable[Any] | None,
) -> dict[str, Any]:
    """Применяет выбранные пользователем правки к исходному тексту резюме.

    Алгоритм для каждой правки:
    1. Точное совпадение `before -> after`.
    2. Поиск с нормализацией пробелов и дефисов.
    3. Безопасная вставка в указанную секцию (`section`), если точное вхождение не найдено.
    Возвращает `{ok: True, assembled_text, applied_count}`.
    """
    text = str(base_resume_text or "").replace("\r\n", "\n").replace("\r", "\n")
    applied_count = 0

    edits_iter: list[dict[str, Any]] = []
    if isinstance(accepted_edits, Iterable) and not isinstance(accepted_edits, (str, bytes, Mapping)):
        for item in accepted_edits:
            d = item if type(item) is dict else to_plain_dict(item)
            if d:
                edits_iter.append(d)

    for edit in edits_iter:
        # Если в словаре явно передан флаг accepted=False - пропускаем
        if "accepted" in edit and not bool(edit["accepted"]):
            continue

        before = str(edit.get("before") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        after = sanitize_dashes(str(edit.get("after") or "")).strip()
        section = sanitize_dashes(str(edit.get("section") or "")).strip()

        if not after:
            continue

        # 1. Точное совпадение подстроки
        if before and before in text:
            text = text.replace(before, after, 1)
            applied_count += 1
            continue

        # 2. Поиск с нормализацией пробелов, переводов строк и дефисов
        if before:
            parts = re.split(r"\s+", before)
            if parts:
                pat = r"\s+".join(re.escape(p).replace(r"\-", r"[-–—]") for p in parts)
                m = re.search(pat, text, flags=re.IGNORECASE)
                if m:
                    text = f"{text[: m.start()]}{after}{text[m.end() :]}"
                    applied_count += 1
                    continue

        # 3. Fallback: безопасная вставка в нужную секцию (без дублирования уже присутствующего текста)
        norm_after = re.sub(r"\s+", " ", after).strip().lower()
        norm_text = re.sub(r"\s+", " ", text).strip().lower()
        if norm_after and norm_after not in norm_text:
            text = _insert_into_section(text, section, after)
            applied_count += 1

    assembled_text = _clean_assembled_resume_text(text)
    return {
        "ok": True,
        "assembled_text": assembled_text,
        "applied_count": applied_count,
    }
