"""Быстрая рыночная аналитика по базе вакансий и честные рекомендации по усилению резюме."""

from __future__ import annotations

import json
import logging
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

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
