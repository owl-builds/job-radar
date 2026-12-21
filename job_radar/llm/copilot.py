"""AI Career Copilot: перезапись писем, подготовка к собеседованию и импорт резюме в YAML-профиль."""

from __future__ import annotations

import io
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from job_radar.config_schema import (
    CandidateFactSheet,
    FilterConfig,
    ProfileConfig,
    ScoringConfig,
    SourcesConfig,
    normalize_languages_map,
)
from job_radar.llm.router import LLMRouter

logger = logging.getLogger(__name__)

SUPPORTED_EDIT_FIELDS: dict[str, str] = {
    "about": "О себе",
    "queries": "Поисковые запросы",
    "fulltext_queries": "Маркеры по описанию",
    "title_exclude": "Стоп-слова в заголовке",
    "custom_instructions": "Пожелания и ограничения для AI",
    "allowed_office_cities": "Города для офиса/гибрида",
    "min_score": "Мин. балл AI",
}

_FIELD_ALIASES: dict[str, str] = {
    "bio": "about",
    "stop_words_title": "title_exclude",
}

_LIST_EDIT_FIELDS: set[str] = {
    "queries",
    "fulltext_queries",
    "title_exclude",
    "allowed_office_cities",
}

_MAX_QUERIES = 7
_MAX_FULLTEXT_QUERIES = 7

# Слишком широкие маркеры, которые бесполезны или вредны в fulltext_queries
_BROAD_FULLTEXT_STOPWORDS: frozenset[str] = frozenset(
    {
        "python",
        "питон",
        "ai",
        "ии",
        "artificial intelligence",
        "искусственный интеллект",
        "api",
        "rest",
        "rest api",
        "restful",
        "restful api",
        "git",
        "github",
        "gitlab",
        "linux",
        "windows",
        "sql",
        "it",
        "ит",
        "код",
        "code",
        "coding",
        "разработка",
        "разработчик",
        "developer",
        "backend",
        "frontend",
        "fullstack",
        "software",
        "программирование",
    }
)

# Популярные технологии, которые LLM часто выдумывает «по ассоциации»
_HALLUCINATION_PRONE_TECHS: tuple[tuple[str, str], ...] = (
    ("langchain", r"(?<![a-z0-9])langchain(?![a-z0-9])"),
    ("llamaindex", r"(?<![a-z0-9])llama\s*index(?![a-z0-9])"),
    ("crewai", r"(?<![a-z0-9])crew\s*ai(?![a-z0-9])"),
    ("autogen", r"(?<![a-z0-9])autogen(?![a-z0-9])"),
    ("docker", r"(?<![a-zа-я0-9])(?:docker|докер)(?![a-zа-я0-9])"),
    ("kubernetes", r"(?<![a-zа-я0-9])(?:kubernetes|k8s|кубернетес)(?![a-zа-я0-9])"),
    ("postgresql", r"(?<![a-zа-я0-9])(?:postgresql|postgres|постгрес)(?![a-zа-я0-9])"),
    ("mysql", r"(?<![a-z0-9])mysql(?![a-z0-9])"),
    ("mongodb", r"(?<![a-z0-9])mongo(?:db)?(?![a-z0-9])"),
    ("redis", r"(?<![a-z0-9])redis(?![a-z0-9])"),
    ("kafka", r"(?<![a-z0-9])kafka(?![a-z0-9])"),
    ("rabbitmq", r"(?<![a-z0-9])rabbitmq(?![a-z0-9])"),
    ("celery", r"(?<![a-z0-9])celery(?![a-z0-9])"),
    ("fastapi", r"(?<![a-z0-9])fastapi(?![a-z0-9])"),
    ("django", r"(?<![a-z0-9])django(?![a-z0-9])"),
    ("flask", r"(?<![a-z0-9])flask(?![a-z0-9])"),
    ("asyncio", r"(?<![a-z0-9])asyncio(?![a-z0-9])"),
    ("aiohttp", r"(?<![a-z0-9])aiohttp(?![a-z0-9])"),
    ("n8n", r"(?<![a-z0-9])n8n(?![a-z0-9])"),
    ("airflow", r"(?<![a-z0-9])airflow(?![a-z0-9])"),
    ("pytorch", r"(?<![a-z0-9])pytorch(?![a-z0-9])"),
    ("tensorflow", r"(?<![a-z0-9])tensorflow(?![a-z0-9])"),
    ("terraform", r"(?<![a-z0-9])terraform(?![a-z0-9])"),
    ("ansible", r"(?<![a-z0-9])ansible(?![a-z0-9])"),
    ("graphql", r"(?<![a-z0-9])graphql(?![a-z0-9])"),
    ("grpc", r"(?<![a-z0-9])grpc(?![a-z0-9])"),
    ("clickhouse", r"(?<![a-z0-9])clickhouse(?![a-z0-9])"),
    ("elasticsearch", r"(?<![a-z0-9])elasticsearch(?![a-z0-9])"),
)

# Запрещённые домены из custom_instructions -> паттерны вырезания и гарантированные стоп-слова
_FORBIDDEN_DOMAIN_SPECS: dict[str, dict[str, tuple[str, ...]]] = {
    "1c": {
        "triggers": ("1с", "1c", "1с-битрикс", "1c-bitrix"),
        "strip_patterns": ("1с", "1c"),
        "stop_words": ("1с", "1c"),
    },
    "support": {
        "triggers": (
            "поддержк",
            "техподдержк",
            "саппорт",
            "helpdesk",
            "service desk",
            "servicedesk",
            "support",
        ),
        "strip_patterns": (
            "поддержк",
            "техподдержк",
            "саппорт",
            "helpdesk",
            "service desk",
            "servicedesk",
            "support",
        ),
        "stop_words": ("поддержка", "техподдержка", "helpdesk", "support"),
    },
    "calls": {
        "triggers": (
            "звонк",
            "обзвон",
            "телефонн",
            "колл-центр",
            "колл центр",
            "call-центр",
            "call center",
            "телемаркет",
            "холодн",
        ),
        "strip_patterns": (
            "звонк",
            "обзвон",
            "телефонн",
            "колл-центр",
            "колл центр",
            "call-центр",
            "call center",
            "телемаркет",
            "оператор call",
            "оператор колл",
        ),
        "stop_words": ("звонки", "колл-центр", "call-центр"),
    },
    "sales": {
        "triggers": ("продаж", "sales", "сейлз", "телемаркет"),
        "strip_patterns": ("продаж", "sales", "сейлз", "телемаркет"),
        "stop_words": ("продажи", "менеджер по продажам", "sales"),
    },
    "meetings": {
        "triggers": ("митинг", "созвон"),
        "strip_patterns": ("митинг", "созвон"),
        "stop_words": (),
    },
}

_NEGATION_RE = re.compile(
    r"(?:(?<![a-zа-яё])(?:без|не|нет|убрать|убери|исключить|исключи|никаких|никакого|"
    r"запрет|избегать|избегай|отсеять|отсей|мимо|кроме|стоп|no|without|avoid|exclude|never)"
    r"(?![a-zа-яё])|не\s+предлаг|не\s+рассматрив|не\s+хочу|не\s+интересу)",
    re.IGNORECASE,
)

# Группы алиасов/синонимов для программного заземления (grounding) терминов в тексте резюме
_GROUNDING_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("1с", "1c"),
    ("llm", "ии", "нейросет", "языков модел", "ai-агент", "ai агент", "ai-автоматиз", "ai автоматиз", "openai", "gpt", "gemini", "claude"),
    ("автоматиз", "automation", "automate", "автоматизация"),
    ("парсинг", "парсер", "парс", "скрап", "scraping", "scraper", "parsing", "parser"),
    ("telegram", "телеграм", "tg"),
    ("бот", "боты", "ботов", "bot", "bots"),
    ("ui.vision", "uivision", "ui vision"),
    ("отчетн", "отчет", "reporting", "report"),
    ("скрипт", "script", "scripting"),
    ("утилит", "инструмент", "tools", "tooling", "utility"),
    ("postgresql", "postgres", "постгрес"),
    ("docker", "докер"),
    ("kubernetes", "k8s", "кубернетес"),
    ("beautifulsoup", "bs4"),
)

_CONNECTOR_WORDS: frozenset[str] = frozenset(
    {
        "и",
        "в",
        "на",
        "по",
        "с",
        "для",
        "из",
        "от",
        "до",
        "под",
        "при",
        "к",
        "или",
        "of",
        "for",
        "and",
        "with",
        "to",
        "in",
        "on",
        "данных",
        "данные",
        "задач",
        "процессов",
        "интеграции",
        "интеграций",
        "интеграция",
        "инструментов",
        "инструменты",
        "утилит",
        "утилиты",
        "скриптов",
        "скрипты",
        "систем",
        "сайтов",
        "сервисов",
        "разработка",
        "решений",
        "automation",
        "integration",
        "integrations",
        "tools",
        "scripts",
        "data",
    }
)

_AI_CONTEXT_FOLLOW_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё])Al(?=(?:\s*[-/]\s*|\s+)(?:"
    r"автоматиз|агент|инструм|бот|модел|видео|генерац|пайплайн|промпт|проект|"
    r"разработ|решени|сервис|систем|инженер|помощник|интеграц|ассистент|скрипт|"
    r"утилит|функци|технолог|automation|agent|tools?|bots?|video|engineer|"
    r"driven|based|powered|assistant|workflow|llm|api|ml))",
    re.IGNORECASE,
)

_AI_CONTEXT_PAIR_RE = re.compile(
    r"((?:[(/+]\s*|(?:LLM|ML|Python|базе|помощью|использованием|интеграция|интеграции)\s+))Al(?![A-Za-zА-Яа-яЁё])"
)
_AI_CONTEXT_BEFORE_OP_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё])Al(?=\s*[+/]\s*(?:LLM|ML|Python|ИИ|боты|автоматиз))"
)

_CYR_HOMOGLYPH_TERMS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])[АA][РP][ІI](?![A-Za-zА-Яа-яЁё])"), "API"),
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:[ІI]Т|І[ТT])(?![A-Za-zА-Яа-яЁё])"), "IT"),
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:СR[МM]|[СC]Р[МM]|[СC]RМ)(?![A-Za-zА-Яа-яЁё])"), "CRM"),
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])LLМ(?![A-Za-zА-Яа-яЁё])"), "LLM"),
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])G(?:Р[ТT]|PТ)(?![A-Za-zА-Яа-яЁё])"), "GPT"),
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])СQL(?![A-Za-zА-Яа-яЁё])"), "SQL"),
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:НTML|HТML|HTМL|НТМL)(?![A-Za-zА-Яа-яЁё])"), "HTML"),
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])СSS(?![A-Za-zА-Яа-яЁё])"), "CSS"),
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])РDF(?![A-Za-zА-Яа-яЁё])"), "PDF"),
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:СLI|CLІ|СLІ)(?![A-Za-zА-Яа-яЁё])"), "CLI"),
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])GUІ(?![A-Za-zА-Яа-яЁё])"), "GUI"),
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])Рython(?![A-Za-zА-Яа-яЁё])"), "Python"),
    (re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:ОpenAI|OpenАI|OpenAІ|ОpenАІ)(?![A-Za-zА-Яа-яЁё])"), "OpenAI"),
)


def normalize_resume_text(text: str) -> str:
    """Аккуратно нормализует артефакты PDF (переносы, пробелы, визуальные подмены в техтерминах)."""
    if not text:
        return ""
    out = (
        text.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\u00a0", " ")
        .replace("\u200b", "")
        .replace("\ufeff", "")
        .replace("\u00ad", "")
    )
    # Склеиваем разорванные переносом слова на границе строк (строчные буквы одного алфавита)
    out = re.sub(r"([а-яё]{2,})-\n([а-яё]{2,})", r"\1\2", out)
    out = re.sub(r"([a-z]{2,})-\n([a-z]{2,})", r"\1\2", out)
    # Сжимаем множественные пробелы/табы внутри строк, сохраняя структуру абзацев
    lines = [re.sub(r"[ \t]{2,}", " ", line).strip() for line in out.split("\n")]
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out)

    # Исправляем частые PDF-подмены l/I и кириллицы/латиницы в техтерминах
    out = re.sub(r"(?<![A-Za-zА-Яа-яЁё])Ul\s*\.\s*Vision(?![A-Za-zА-Яа-яЁё])", "UI.Vision", out)
    out = re.sub(r"(?<![A-Za-zА-Яа-яЁё])Ul\s+Vision(?![A-Za-zА-Яа-яЁё])", "UI.Vision", out)
    out = re.sub(r"(?<![A-Za-zА-Яа-яЁё])Ul\s*/\s*UX(?![A-Za-zА-Яа-яЁё])", "UI/UX", out)
    out = re.sub(r"(?<![A-Za-zА-Яа-яЁё])UX\s*/\s*Ul(?![A-Za-zА-Яа-яЁё])", "UX/UI", out)
    out = re.sub(r"(?<![A-Za-zА-Яа-яЁё])Al-(?=[A-Za-zА-Яа-яЁё])", "AI-", out)
    out = _AI_CONTEXT_FOLLOW_RE.sub("AI", out)
    out = _AI_CONTEXT_PAIR_RE.sub(r"\1AI", out)
    out = _AI_CONTEXT_BEFORE_OP_RE.sub("AI", out)

    for pattern, repl in _CYR_HOMOGLYPH_TERMS:
        out = pattern.sub(repl, out)

    # Латинское 1C -> кириллическое 1С
    out = re.sub(r"(?<![0-9A-Za-zА-Яа-яЁё])1C(?![0-9A-Za-z])", "1С", out)
    return out.strip()


def _norm_ground_text(text: str) -> str:
    low = normalize_resume_text(text).lower().replace("ё", "е")
    low = re.sub(r"(?<![0-9a-zа-я])1c(?![0-9a-z])", "1с", low)
    return re.sub(r"\s+", " ", low).strip()


def _split_instruction_clauses(instructions: str) -> tuple[str, list[str]]:
    """Разделяет custom_instructions на позитивную часть (для grounding) и запретительные клаузы."""
    cleaned = normalize_resume_text(instructions)
    if not cleaned:
        return "", []
    # Делим по основным разделителям и перед позитивными союзами («, приоритет», «, только», «, но»)
    raw_clauses = re.split(
        r"[\n;.!?]+|,\s*(?=(?:приоритет|желательно|предпочтительно|интересу|только\b|но\b|ищу\b|нужн))",
        cleaned,
        flags=re.IGNORECASE,
    )
    pos_parts: list[str] = []
    neg_parts: list[str] = []
    for clause in raw_clauses:
        c = clause.strip()
        if not c:
            continue
        if _NEGATION_RE.search(c):
            neg_parts.append(c)
        else:
            pos_parts.append(c)
    return "\n".join(pos_parts), neg_parts


def _extract_forbidden_domains(instructions: str) -> set[str]:
    """Определяет домены, явно запрещённые пользователем в custom_instructions."""
    _, neg_clauses = _split_instruction_clauses(instructions)
    if not neg_clauses:
        return set()
    neg_blob = _norm_ground_text(" ; ".join(neg_clauses))
    forbidden: set[str] = set()

    # Уточнение «без голосовой / телефонной техподдержки» относится к звонкам (calls),
    # а не к полному запрету любых ИТ/support-навыков
    voice_support_re = re.compile(
        r"(?:голосов\w+|телефонн\w+|на\s+телефоне|входящ\w+\s+звонк\w*)\s+(?:тех)?поддержк\w*",
        re.IGNORECASE,
    )
    if voice_support_re.search(neg_blob):
        forbidden.add("calls")
    neg_blob_for_support = voice_support_re.sub(" ", neg_blob)

    for domain, spec in _FORBIDDEN_DOMAIN_SPECS.items():
        blob_to_check = neg_blob_for_support if domain == "support" else neg_blob
        for trig in spec["triggers"]:
            t_norm = trig.lower().replace("ё", "е")
            if t_norm in ("1с", "1c"):
                if re.search(r"(?<![0-9a-zа-я])1[сc](?![0-9a-z])", blob_to_check):
                    forbidden.add(domain)
                    break
            elif t_norm in blob_to_check:
                forbidden.add(domain)
                break
    return forbidden


_PROTECTED_ADJACENT_STOPWORDS: frozenset[str] = frozenset(
    {
        "сисадмин",
        "системный администратор",
        "поддержка",
        "техподдержка",
        "support",
        "helpdesk",
        "servicedesk",
        "service desk",
        "fastapi",
        "django",
        "flask",
        "asyncio",
        "linux",
        "windows",
        "git",
        "sql",
        "sqlite",
        "powershell",
        "selenium",
        "pandas",
        "telegram",
    }
)


def _is_protected_candidate_stopword(
    word: str,
    confirmed_skill_norms: set[str],
    neg_blob: str,
    forbidden_domains: set[str],
) -> bool:
    """Не позволяет LLM добавлять в стоп-слова реальные или смежные навыки кандидата без явного запрета."""
    norm_w = _norm_ground_text(word)
    if not norm_w:
        return False
    # Если это явно запрещённый пользователем домен (напр. 1С или явно запрещённый support) — оставляем в стоп-словах
    if _matches_forbidden_domain(norm_w, forbidden_domains):
        return False
    # Если пользователь сам буквально написал это слово в запретительной части пожеланий — уважаем запрет
    if neg_blob and re.search(rf"(?<![a-zа-я0-9]){re.escape(norm_w)}(?![a-zа-я0-9])", neg_blob):
        return False
    if norm_w in confirmed_skill_norms:
        return True
    if norm_w in _PROTECTED_ADJACENT_STOPWORDS:
        return True
    return False


def _matches_forbidden_domain(text: str, forbidden_domains: set[str]) -> bool:
    """Проверяет, относится ли запрос/маркер к одному из запрещённых доменов."""
    if not forbidden_domains:
        return False
    norm = _norm_ground_text(text)
    if not norm:
        return False
    for domain in forbidden_domains:
        spec = _FORBIDDEN_DOMAIN_SPECS.get(domain)
        if not spec:
            continue
        for pat in spec["strip_patterns"]:
            p_norm = pat.lower().replace("ё", "е")
            if p_norm in ("1с", "1c"):
                if re.search(r"(?<![0-9a-zа-я])1[сc](?![0-9a-z])", norm):
                    return True
            elif p_norm in norm:
                return True
    return False


def _token_in_corpus(token: str, corpus: str) -> bool:
    """Проверяет наличие одиночного токена (или его синонима/стема) в нормализованном корпусе."""
    tok = token.strip().lower().replace("ё", "е")
    if not tok:
        return False

    # Собираем кандидаты через алиасы
    candidates: list[str] = [tok]
    for group in _GROUNDING_ALIAS_GROUPS:
        if any(tok == g or (len(g) >= 4 and tok.startswith(g)) or (len(tok) >= 4 and g.startswith(tok)) for g in group):
            candidates.extend(group)

    seen_cands: set[str] = set()
    for cand in candidates:
        if cand in seen_cands:
            continue
        seen_cands.add(cand)
        if not cand:
            continue
        escaped = re.escape(cand)
        # Для коротких или чисто латинских токенов требуем левую границу,
        # а правую границу — строгую для латиницы (кроме мн. ч. 's') и мягкую для кириллических стемов
        is_latin = bool(re.fullmatch(r"[a-z0-9.+#_-]+", cand))
        if is_latin:
            if len(cand) <= 3:
                if re.search(rf"(?<![a-zа-я0-9]){escaped}(?![a-zа-я0-9])", corpus):
                    return True
            else:
                if re.search(rf"(?<![a-zа-я0-9]){escaped}s?(?![a-zа-я0-9])", corpus):
                    return True
        else:
            # Кириллица или смешанный токен: проверяем полное слово и аккуратный стем
            if re.search(rf"(?<![a-zа-я0-9]){escaped}[а-яa-z0-9]{{0,4}}(?![a-zа-я0-9])", corpus):
                return True
            if len(cand) >= 6 and " " not in cand:
                stem = cand[: max(5, len(cand) - 2)]
                if re.search(rf"(?<![a-zа-я0-9]){re.escape(stem)}[а-я]{{0,5}}(?![a-zа-я0-9])", corpus):
                    return True
    return False


def _is_term_grounded(term: str, grounding_corpus: str) -> bool:
    """Проверяет, что маркер буквально присутствует в резюме или позитивных custom_instructions."""
    norm_term = _norm_ground_text(term)
    if not norm_term or not grounding_corpus:
        return False

    # 1. Полное совпадение одиночного термина или фразы с границами
    if _token_in_corpus(norm_term, grounding_corpus):
        return True

    # 2. Составная фраза: разбиваем на значимые токены (сохраняя UI.Vision, C++, C#, Node.js)
    tokens = [t for t in re.split(r"[\s,/\\()\[\]:;«»\"'–—-]+", norm_term) if t]
    if len(tokens) <= 1:
        return False

    grounded_non_connector = 0
    for tok in tokens:
        has_latin_or_special = bool(re.search(r"[a-z0-9.+#]", tok))
        if tok in _CONNECTOR_WORDS and not has_latin_or_special:
            continue
        if _token_in_corpus(tok, grounding_corpus):
            grounded_non_connector += 1
        else:
            # Любой неподтверждённый технический или смысловой токен отсекает выдуманную связку
            return False

    return grounded_non_connector > 0


def _dedup_keep_order(items: list[str], limit: int | None = None) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        clean = item.strip()
        if not clean:
            continue
        key = _norm_ground_text(clean)
        if key in seen:
            continue
        seen.add(key)
        result.append(clean)
        if limit is not None and len(result) >= limit:
            break
    return result


def _has_ungrounded_tech_in_text(text: str, grounding_corpus: str) -> bool:
    """Проверяет, не пытается ли правка about дописать известные технологии, которых нет в источнике."""
    norm_val = _norm_ground_text(text)
    if not norm_val:
        return False
    for _, pattern in _HALLUCINATION_PRONE_TECHS:
        if re.search(pattern, norm_val) and not re.search(pattern, grounding_corpus):
            return True
    return False


_FORBIDDEN_DOMAIN_LABELS: dict[str, str] = {
    "1c": "1С",
    "support": "поддержка",
    "calls": "звонки",
    "sales": "продажи",
    "meetings": "созвоны/митинги",
}

# Паттерны конкретных числовых метрик (проценты, кратность, часы, деньги, количество проектов),
# которые LLM склонна выдумывать при переписывании резюме
_QUANT_METRIC_RE = re.compile(
    r"(?<!\[)(?:"
    r"(?:на|до|более|свыше|около|приблизительно|сэконом\w*|ускор\w*|сниз\w*|увелич\w*|сократ\w*)\s+"
    r"(?:~)?\d+(?:[.,]\d+)?(?:\s*[-–—]\s*\d+(?:[.,]\d+)?)?\s*"
    r"(?:%|процент\w*|раз(?:а)?|ч(?:ас\w*)?\s*/\s*(?:нед\w*|мес\w*|день|сут\w*)|час\w*\s+в\s+(?:недел\w*|месяц|день))"
    r"|"
    r"(?:~)?\d+(?:[.,]\d+)?(?:\s*[-–—]\s*\d+(?:[.,]\d+)?)?\s*%"
    r"|"
    r"в\s+\d+(?:[.,]\d+)?\s+раз(?:а)?"
    r"|"
    r"(?:~)?\d+\+?\s*(?:час\w*\s*(?:/|в)\s*(?:нед\w*|мес\w*|день)|ч/нед|ч/мес)"
    r")",
    re.IGNORECASE,
)


def _extract_numbers_in_text(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)?", text or ""))


def _sanitize_ungrounded_metrics(text: str, grounding_corpus: str) -> str:
    """Заменяет выдуманные числовые метрики (%, разы, ч/нед), которых нет в исходном резюме, на плейсхолдер."""
    if not text or not grounding_corpus:
        return text
    source_nums = _extract_numbers_in_text(grounding_corpus)

    # Не трогаем фрагменты внутри уже расставленных плейсхолдеров [...]
    parts = re.split(r"(\[[^\]]+\])", text)
    out_parts: list[str] = []
    for part in parts:
        if part.startswith("[") and part.endswith("]"):
            out_parts.append(part)
            continue

        def _replace_metric(match: re.Match[str]) -> str:
            snippet = match.group(0)
            nums = _extract_numbers_in_text(snippet)
            if nums and nums.issubset(source_nums):
                return snippet
            return "[уточнить: реальный показатель]"

        out_parts.append(_QUANT_METRIC_RE.sub(_replace_metric, part))
    return "".join(out_parts)


def _filter_suggested_edits(
    edits: list[SuggestedEdit],
    *,
    grounding_corpus: str,
    forbidden_domains: set[str],
    existing_fulltext: list[str] | None = None,
    existing_queries: list[str] | None = None,
    existing_stop_words: list[str] | None = None,
    existing_cities: list[str] | None = None,
    existing_bio: str | None = None,
    existing_custom_instructions: str | None = None,
    existing_min_score: int | None = None,
) -> list[SuggestedEdit]:
    """Прогоняет suggested_edits через анти-галлюцинационную, запретительную и дедуп-валидацию."""
    existing_ft_keys = {_norm_ground_text(x) for x in (existing_fulltext or []) if x.strip()}
    existing_q_keys = {_norm_ground_text(x) for x in (existing_queries or []) if x.strip()}
    existing_sw_keys = {_norm_ground_text(x) for x in (existing_stop_words or []) if x.strip()}
    existing_city_keys = {_norm_ground_text(x) for x in (existing_cities or []) if x.strip()}
    existing_bio_norm = _norm_ground_text(existing_bio or "") if existing_bio is not None else ""
    existing_ci_norm = (
        _norm_ground_text(existing_custom_instructions or "")
        if existing_custom_instructions is not None
        else ""
    )
    cleaned_edits: list[SuggestedEdit] = []

    for edit in edits:
        if edit.field == "fulltext_queries":
            raw_items = _coerce_str_list(edit.value)
            kept: list[str] = []
            seen_local: set[str] = set()
            for item in raw_items:
                norm_item = _norm_ground_text(item)
                if not norm_item or norm_item in seen_local:
                    continue
                if norm_item in _BROAD_FULLTEXT_STOPWORDS:
                    continue
                # Запрещаем склейки из 3–4+ слов/инструментов (вроде "FastAPI Celery Redis Docker")
                if len(norm_item.split()) > 2:
                    continue
                if _matches_forbidden_domain(item, forbidden_domains):
                    continue
                if not _is_term_grounded(item, grounding_corpus):
                    continue
                if edit.mode == "append" and norm_item in existing_ft_keys:
                    continue
                seen_local.add(norm_item)
                kept.append(item)
                if len(kept) >= _MAX_FULLTEXT_QUERIES:
                    break
            if not kept:
                continue
            if edit.mode == "replace" and existing_ft_keys and {_norm_ground_text(x) for x in kept} == existing_ft_keys:
                continue
            cleaned_edits.append(edit.model_copy(update={"value": ", ".join(kept)}))
            continue

        if edit.field == "queries":
            raw_items = _coerce_str_list(edit.value)
            filtered_q = [x for x in raw_items if not _matches_forbidden_domain(x, forbidden_domains)]
            if edit.mode == "append" and existing_q_keys:
                filtered_q = [x for x in filtered_q if _norm_ground_text(x) not in existing_q_keys]
            kept = _dedup_keep_order(filtered_q, limit=_MAX_QUERIES)
            if not kept:
                continue
            if edit.mode == "replace" and existing_q_keys and {_norm_ground_text(x) for x in kept} == existing_q_keys:
                continue
            cleaned_edits.append(edit.model_copy(update={"value": ", ".join(kept)}))
            continue

        if edit.field == "title_exclude":
            raw_items = _coerce_str_list(edit.value)
            filtered_sw = raw_items
            if edit.mode == "append" and existing_sw_keys:
                filtered_sw = [x for x in raw_items if _norm_ground_text(x) not in existing_sw_keys]
            kept = _dedup_keep_order(filtered_sw)
            if not kept:
                continue
            if edit.mode == "replace" and existing_sw_keys and {_norm_ground_text(x) for x in kept} == existing_sw_keys:
                continue
            cleaned_edits.append(edit.model_copy(update={"value": ", ".join(kept)}))
            continue

        if edit.field == "allowed_office_cities":
            raw_items = _coerce_str_list(edit.value)
            filtered_c = raw_items
            if edit.mode == "append" and existing_city_keys:
                filtered_c = [x for x in raw_items if _norm_ground_text(x) not in existing_city_keys]
            kept = _dedup_keep_order(filtered_c)
            if not kept:
                continue
            if edit.mode == "replace" and existing_city_keys and {_norm_ground_text(x) for x in kept} == existing_city_keys:
                continue
            cleaned_edits.append(edit.model_copy(update={"value": ", ".join(kept)}))
            continue

        if edit.field == "about":
            if _has_ungrounded_tech_in_text(edit.value, grounding_corpus):
                continue
            if existing_bio_norm and _norm_ground_text(edit.value) == existing_bio_norm:
                continue
            cleaned_edits.append(edit)
            continue

        if edit.field == "custom_instructions":
            val_norm = _norm_ground_text(edit.value)
            if existing_ci_norm and (val_norm == existing_ci_norm or (edit.mode == "append" and val_norm in existing_ci_norm)):
                continue
            cleaned_edits.append(edit)
            continue

        if edit.field == "min_score":
            if existing_min_score is not None and str(existing_min_score) == str(edit.value).strip():
                continue
            cleaned_edits.append(edit)
            continue

        cleaned_edits.append(edit)

    return cleaned_edits


_PYTHON_RE = re.compile(r"(?<![a-zа-я0-9])(?:python|питон)(?![a-zа-я0-9])")
_PYTHON_WEB_BACKEND_RE = re.compile(r"(?<![a-z0-9])(?:django|fastapi|flask|aiohttp|sqlalchemy)(?![a-z0-9])")
_BACKEND_BOUNDARY_RE = re.compile(
    r"(?:бэкенд|backend|django|fastapi|flask|aiohttp|sqlalchemy|веб-фреймворк)",
    re.IGNORECASE,
)
_DEFAULT_PYTHON_BACKEND_BOUNDARY = (
    "коммерческий веб-бэкенд на Python-фреймворках (Django/FastAPI/Flask/aiohttp/SQLAlchemy)"
)
_UMBRELLA_LANG_MODIFIERS: frozenset[str] = frozenset(
    {
        "python",
        "питон",
        "javascript",
        "js",
        "typescript",
        "ts",
        "java",
        "c#",
        "c++",
        "go",
        "golang",
        "php",
        "ruby",
        "sql",
        "ai",
        "ии",
        "llm",
        "web",
        "веб",
        "it",
        "ит",
    }
)
_DOMAIN_QUALIFIER_RE = re.compile(
    r"(?:бэкенд|backend|фронтенд|frontend|fullstack|фуллстек|коммерческ|продакшн|production|"
    r"enterprise|highload|веб-фреймворк|фреймворк|devops|mlops|data\s+science|разработк|"
    r"архитектур|классическ|микросервис)",
    re.IGNORECASE,
)


def _is_skill_grounded_in_resume(skill: str, resume_corpus: str) -> bool:
    """Проверяет реальное присутствие навыка/технологии в нормализованном тексте резюме."""
    if not skill or not resume_corpus:
        return False
    if _is_term_grounded(skill, resume_corpus):
        return True
    norm = _norm_ground_text(skill)
    if not norm:
        return False
    # Учитываем суффиксы версий (например Python 3 -> Python, PyQt5 <-> PyQt, SQLite3 <-> SQLite)
    base = re.sub(r"\s*[0-9]+(?:\.[0-9]+)*$", "", norm).strip()
    if base and len(base) >= 4 and base != norm and _is_term_grounded(base, resume_corpus):
        return True
    if re.fullmatch(r"[a-z]{4,}", norm):
        if re.search(rf"(?<![a-zа-я0-9]){re.escape(norm)}[0-9]+(?![a-zа-я0-9])", resume_corpus):
            return True
    return False


def _skill_mentioned_in_text(skill_norm: str, text_norm: str) -> bool:
    """Точно проверяет упоминание нормализованного навыка внутри строки текста."""
    if not skill_norm or not text_norm:
        return False
    escaped = re.escape(skill_norm)
    is_latin = bool(re.fullmatch(r"[a-z0-9.+#_-]+", skill_norm))
    if is_latin:
        if len(skill_norm) <= 3:
            return bool(re.search(rf"(?<![a-zа-я0-9]){escaped}(?![a-zа-я0-9])", text_norm))
        return bool(re.search(rf"(?<![a-zа-я0-9]){escaped}(?:[0-9]+|s)?(?![a-zа-я0-9])", text_norm))
    return bool(re.search(rf"(?<![a-zа-я0-9]){escaped}[а-яa-z0-9]{{0,3}}(?![a-zа-я0-9])", text_norm))


def _ground_candidate_facts(
    facts: CandidateFactSheet,
    resume_text: str,
    *,
    custom_instructions: str = "",
) -> CandidateFactSheet:
    """Детерминированная пост-очистка CandidateFactSheet: режет галлюцинации, пересечения и фиксирует границы."""
    _ = custom_instructions  # оставляем в сигнатуре для единообразия с _ground_and_clean_profile
    resume_corpus = _norm_ground_text(resume_text)

    # 1. confirmed_skills: оставляем только реально присутствующие в тексте резюме
    raw_skills = _dedup_keep_order(facts.confirmed_skills)
    if resume_corpus:
        confirmed_skills = [s for s in raw_skills if _is_skill_grounded_in_resume(s, resume_corpus)][:40]
    else:
        confirmed_skills = raw_skills[:40]

    # 2. confirmed_domains, experience_breakdown, projects_brief: дедуп + защита от выдуманных технологий
    raw_domains = _dedup_keep_order(facts.confirmed_domains)
    if resume_corpus:
        confirmed_domains = [d for d in raw_domains if not _has_ungrounded_tech_in_text(d, resume_corpus)][:10]
    else:
        confirmed_domains = raw_domains[:10]

    raw_exp = _dedup_keep_order(facts.experience_breakdown)
    if resume_corpus:
        experience_breakdown = [e for e in raw_exp if not _has_ungrounded_tech_in_text(e, resume_corpus)][:8]
    else:
        experience_breakdown = raw_exp[:8]

    raw_projects = _dedup_keep_order(facts.projects_brief)
    if resume_corpus:
        projects_brief = [p for p in raw_projects if not _has_ungrounded_tech_in_text(p, resume_corpus)][:6]
    else:
        projects_brief = raw_projects[:6]

    # 3. not_claimed_domains: убираем любые пересечения с confirmed_skills / confirmed_domains / резюме
    confirmed_skill_norms = {_norm_ground_text(s) for s in confirmed_skills if _norm_ground_text(s)}
    confirmed_domain_norms = {_norm_ground_text(d) for d in confirmed_domains if _norm_ground_text(d)}
    has_python_web_in_resume = bool(resume_corpus and _PYTHON_WEB_BACKEND_RE.search(resume_corpus))

    clean_not_claimed: list[str] = []
    for raw_nc in _dedup_keep_order(facts.not_claimed_domains):
        nc = raw_nc.strip()
        nc_norm = _norm_ground_text(nc)
        if not nc_norm:
            continue
        if nc_norm in confirmed_skill_norms or nc_norm in confirmed_domain_norms:
            continue
        has_qualifier = bool(_DOMAIN_QUALIFIER_RE.search(nc_norm))
        # Если весь термин буквально подтверждён в резюме и это не квалифицированный смежный домен — удаляем
        if resume_corpus and not has_qualifier and _is_skill_grounded_in_resume(nc, resume_corpus):
            continue
        # Если кандидат реально владеет веб-фреймворком Python — не запрещаем веб-бэкенд
        if has_python_web_in_resume and _BACKEND_BOUNDARY_RE.search(nc_norm):
            continue

        matched_skills = [
            s_norm
            for s_norm in confirmed_skill_norms
            if _skill_mentioned_in_text(s_norm, nc_norm)
            and not (has_qualifier and s_norm in _UMBRELLA_LANG_MODIFIERS)
        ]

        if matched_skills:
            # Если есть скобочное перечисление технологий (напр. «продакшн SQL-БД (PostgreSQL/MySQL/SQLite)»),
            # вырезаем подтверждённые технологии из скобок; если ничего не осталось — удаляем всю строку.
            paren_match = re.search(r"\(([^()]+)\)", nc)
            if paren_match:
                inner_items = [x.strip() for x in re.split(r"[/,;]+", paren_match.group(1)) if x.strip()]
                kept_inner = [
                    it
                    for it in inner_items
                    if _norm_ground_text(it) not in confirmed_skill_norms
                    and not (resume_corpus and _is_skill_grounded_in_resume(it, resume_corpus))
                ]
                if not kept_inner:
                    continue
                rebuilt = nc[: paren_match.start()] + f"({'/'.join(kept_inner)})" + nc[paren_match.end() :]
                # Убедимся, что вне скобок не остался сам подтверждённый навык
                outside_norm = _norm_ground_text(nc[: paren_match.start()] + " " + nc[paren_match.end() :])
                outside_conflict = any(
                    _skill_mentioned_in_text(s_norm, outside_norm)
                    and not (has_qualifier and s_norm in _UMBRELLA_LANG_MODIFIERS)
                    for s_norm in confirmed_skill_norms
                )
                if outside_conflict:
                    continue
                nc = re.sub(r"\s{2,}", " ", rebuilt).strip()
            elif "/" in nc:
                # Перечисление вида «Git/Kubernetes» -> оставляем только неподтверждённые сегменты
                parts = [p.strip() for p in nc.split("/") if p.strip()]
                kept_parts = [
                    p
                    for p in parts
                    if _norm_ground_text(p) not in confirmed_skill_norms
                    and not (resume_corpus and _is_skill_grounded_in_resume(p, resume_corpus))
                ]
                if not kept_parts:
                    continue
                nc = "/".join(kept_parts)
            else:
                continue

        clean_not_claimed.append(nc)

    # 4. Если в резюме есть Python, но нет Django/FastAPI/Flask/aiohttp/SQLAlchemy,
    # а граница про веб-бэкенд не указана — добавляем её автоматически.
    if (
        resume_corpus
        and _PYTHON_RE.search(resume_corpus)
        and not has_python_web_in_resume
        and not any(_BACKEND_BOUNDARY_RE.search(item) for item in clean_not_claimed)
    ):
        clean_not_claimed.append(_DEFAULT_PYTHON_BACKEND_BOUNDARY)

    return CandidateFactSheet(
        confirmed_skills=confirmed_skills,
        confirmed_domains=confirmed_domains,
        experience_breakdown=experience_breakdown,
        not_claimed_domains=_dedup_keep_order(clean_not_claimed, limit=12),
        projects_brief=projects_brief,
    )


def _ground_and_clean_profile(
    profile: ProfileConfig,
    resume_text: str,
    *,
    custom_instructions: str = "",
    suggested_edits: list[SuggestedEdit] | None = None,
) -> tuple[ProfileConfig, list[SuggestedEdit]]:
    """Детерминированная пост-валидация профиля и правок: режет галлюцинации, широкие слова и запрещённые домены."""
    combined_instructions = "\n".join(
        x.strip() for x in (custom_instructions, profile.custom_instructions) if x and x.strip()
    )
    forbidden_domains = _extract_forbidden_domains(combined_instructions)
    pos_instructions, neg_clauses = _split_instruction_clauses(combined_instructions)
    neg_blob = _norm_ground_text(" ; ".join(neg_clauses)) if neg_clauses else ""
    grounding_corpus = _norm_ground_text(f"{resume_text}\n{pos_instructions}")

    # 1. Очистка queries (вырезаем запрещённые домены и длинные предложения > 3 слов, дедуп, лимит 7)
    clean_queries = _dedup_keep_order(
        [
            q
            for q in profile.search.queries
            if not _matches_forbidden_domain(q, forbidden_domains) and 1 <= len(q.split()) <= 3
        ],
        limit=_MAX_QUERIES,
    )
    if not clean_queries:
        clean_queries = ["Python разработчик"]

    # 2. Очистка fulltext_queries (не длиннее 2 слов + без широких одиночек + запрещённые домены + grounding, лимит 7)
    raw_ft: list[str] = []
    for item in profile.search.fulltext_queries:
        norm_item = _norm_ground_text(item)
        if not norm_item:
            continue
        if norm_item in _BROAD_FULLTEXT_STOPWORDS:
            continue
        if len(norm_item.split()) > 2:
            continue
        if _matches_forbidden_domain(item, forbidden_domains):
            continue
        if not _is_term_grounded(item, grounding_corpus):
            continue
        raw_ft.append(item)
    clean_fulltext = _dedup_keep_order(raw_ft, limit=_MAX_FULLTEXT_QUERIES)

    # 3. Очистка tg_keywords от запрещённых доменов
    clean_tg_kw = _dedup_keep_order(
        [kw for kw in profile.search.tg_keywords if not _matches_forbidden_domain(kw, forbidden_domains)]
    )

    # 4. Детерминированная очистка структурированного паспорта фактов
    cleaned_facts = _ground_candidate_facts(
        profile.facts,
        resume_text,
        custom_instructions=combined_instructions,
    )
    confirmed_skill_norms = {_norm_ground_text(s) for s in cleaned_facts.confirmed_skills if _norm_ground_text(s)}

    # 5. Очищаем stop_words_title от смежных навыков кандидата и гарантируем только явно запрещённые домены
    stop_words = [
        sw
        for sw in profile.search.stop_words_title
        if not _is_protected_candidate_stopword(sw, confirmed_skill_norms, neg_blob, forbidden_domains)
    ]
    for domain in sorted(forbidden_domains):
        spec = _FORBIDDEN_DOMAIN_SPECS.get(domain)
        if spec:
            stop_words.extend(spec["stop_words"])
    clean_stop_words = _dedup_keep_order(stop_words)

    cleaned_search = profile.search.model_copy(
        update={
            "queries": clean_queries,
            "fulltext_queries": clean_fulltext,
            "tg_keywords": clean_tg_kw,
            "stop_words_title": clean_stop_words,
        }
    )
    cleaned_profile = profile.model_copy(update={"search": cleaned_search, "facts": cleaned_facts})

    cleaned_edits = _filter_suggested_edits(
        list(suggested_edits or []),
        grounding_corpus=grounding_corpus,
        forbidden_domains=forbidden_domains,
        existing_fulltext=clean_fulltext,
        existing_queries=clean_queries,
        existing_stop_words=clean_stop_words,
        existing_cities=cleaned_profile.search.allowed_office_cities,
        existing_bio=cleaned_profile.bio,
        existing_custom_instructions=cleaned_profile.custom_instructions,
        existing_min_score=cleaned_profile.scoring.min_score,
    )
    return cleaned_profile, cleaned_edits


def _coerce_str_list(v: Any) -> list[str]:
    if not v:
        return []
    if isinstance(v, str):
        return [x.strip() for x in v.replace("\n", ",").split(",") if x.strip()]
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return []


class SuggestedEdit(BaseModel):
    field: str
    label: str
    mode: Literal["replace", "append"] = "replace"
    value: str
    reason: str = ""


class ResumeRewrite(BaseModel):
    section: str
    why: str = ""
    ready_text: str
    target_form_field: Literal["", "about"] = ""


class ResumeAnalysisResult(BaseModel):
    profile: ProfileConfig
    yaml_text: str
    auto_applied: list[str] = Field(default_factory=list)
    resume_rewrites: list[ResumeRewrite] = Field(default_factory=list)
    improved_resume_md: str = ""
    resume_advice: list[str] = Field(default_factory=list)
    suggested_edits: list[SuggestedEdit] = Field(default_factory=list)


class ProfileReviewResult(BaseModel):
    auto_applied: list[str] = Field(default_factory=list)
    facts: CandidateFactSheet = Field(default_factory=CandidateFactSheet)
    resume_rewrites: list[ResumeRewrite] = Field(default_factory=list)
    improved_resume_md: str = ""
    resume_advice: list[str] = Field(default_factory=list)
    suggested_edits: list[SuggestedEdit] = Field(default_factory=list)


class RewriteLetterResponse(BaseModel):
    cover_letter: str


class InterviewPrepResponse(BaseModel):
    technical_questions: list[str] = Field(default_factory=list)
    talking_points: list[str] = Field(default_factory=list)
    questions_to_employer: list[str] = Field(default_factory=list)
    risk_mitigation: str = ""


class GeneratedProfileDraft(BaseModel):
    id: str = "imported_profile"
    name: str = "Imported Resume Profile"
    language: str = "ru"
    bio: str = ""
    email: str = ""
    portfolio_url: str = ""
    telegram_contact: str = ""
    whatsapp_contact: str = ""
    salary_expectation: str = ""
    languages: dict[str, str] = Field(default_factory=dict)
    honesty_rules: str = ""
    facts: CandidateFactSheet = Field(default_factory=CandidateFactSheet)
    must_have: list[str] = Field(default_factory=list)
    nice_to_have: list[str] = Field(default_factory=list)
    deal_breakers: list[str] = Field(default_factory=list)
    custom_instructions: str = ""
    queries: list[str] = Field(default_factory=list)
    fulltext_queries: list[str] = Field(default_factory=list)
    tg_keywords: list[str] = Field(default_factory=list)
    stop_words_title: list[str] = Field(default_factory=list)
    allowed_office_cities: list[str] = Field(default_factory=list)
    min_salary: int | None = None
    salary_currency: str = "RUB"
    remote_only: bool = True
    resume_rewrites: list[Any] = Field(default_factory=list)
    improved_resume_md: str = ""
    resume_advice: list[Any] = Field(default_factory=list)
    suggested_edits: list[Any] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if not out.get("bio") and out.get("about"):
            out["bio"] = out["about"]
        if not out.get("stop_words_title") and out.get("title_exclude"):
            out["stop_words_title"] = out["title_exclude"]
        if out.get("facts") is None or not isinstance(out.get("facts"), (dict, CandidateFactSheet)):
            out["facts"] = {}
        if out.get("custom_instructions") is None:
            out["custom_instructions"] = ""
        for opt_str_key in (
            "email",
            "portfolio_url",
            "telegram_contact",
            "whatsapp_contact",
            "salary_expectation",
            "honesty_rules",
        ):
            if out.get(opt_str_key) is None:
                out[opt_str_key] = ""
            elif not isinstance(out.get(opt_str_key), str):
                out[opt_str_key] = str(out[opt_str_key]).strip()
        out["languages"] = normalize_languages_map(out.get("languages"))
        if out.get("resume_rewrites") is None or not isinstance(out.get("resume_rewrites"), list):
            out["resume_rewrites"] = []
        if out.get("improved_resume_md") is None:
            out["improved_resume_md"] = ""
        elif not isinstance(out.get("improved_resume_md"), str):
            out["improved_resume_md"] = str(out["improved_resume_md"])
        if out.get("resume_advice") is None:
            out["resume_advice"] = []
        elif isinstance(out.get("resume_advice"), str):
            out["resume_advice"] = [out["resume_advice"]]
        if out.get("suggested_edits") is None or not isinstance(out.get("suggested_edits"), list):
            out["suggested_edits"] = []
        return out

    @field_validator(
        "must_have",
        "nice_to_have",
        "deal_breakers",
        "queries",
        "fulltext_queries",
        "tg_keywords",
        "stop_words_title",
        "allowed_office_cities",
        mode="before",
    )
    @classmethod
    def clean_lists(cls, v: Any) -> list[str]:
        return _coerce_str_list(v)


class ProfileReviewDraft(BaseModel):
    facts: CandidateFactSheet = Field(default_factory=CandidateFactSheet)
    resume_rewrites: list[Any] = Field(default_factory=list)
    improved_resume_md: str = ""
    resume_advice: list[Any] = Field(default_factory=list)
    suggested_edits: list[Any] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def normalize_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return {}
        out = dict(data)
        if out.get("facts") is None or not isinstance(out.get("facts"), (dict, CandidateFactSheet)):
            out["facts"] = {}
        if out.get("resume_rewrites") is None or not isinstance(out.get("resume_rewrites"), list):
            out["resume_rewrites"] = []
        if out.get("improved_resume_md") is None:
            out["improved_resume_md"] = ""
        elif not isinstance(out.get("improved_resume_md"), str):
            out["improved_resume_md"] = str(out["improved_resume_md"])
        if out.get("resume_advice") is None:
            out["resume_advice"] = []
        elif isinstance(out.get("resume_advice"), str):
            out["resume_advice"] = [out["resume_advice"]]
        if out.get("suggested_edits") is None or not isinstance(out.get("suggested_edits"), list):
            out["suggested_edits"] = []
        return out


def _normalize_resume_rewrites(raw: Any, grounding_corpus: str) -> list[ResumeRewrite]:
    """Нормализует готовые улучшенные блоки резюме с проверкой фактов и анти-галлюцинациями."""
    if not isinstance(raw, list):
        return []
    out: list[ResumeRewrite] = []
    seen_sections: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        section = str(item.get("section") or item.get("title") or "").strip()
        ready_raw = str(item.get("ready_text") or item.get("text") or "").strip()
        why = str(item.get("why") or item.get("reason") or "").strip()
        if not section or not ready_raw:
            continue
        # Анти-галлюцинация по стеку: не пропускаем блоки, приписывающие отсутствующие в источнике технологии
        if grounding_corpus and _has_ungrounded_tech_in_text(ready_raw, grounding_corpus):
            continue
        ready_clean = _sanitize_ungrounded_metrics(ready_raw, grounding_corpus)
        raw_target = str(item.get("target_form_field") or "").strip().lower()
        target_field: Literal["", "about"] = "about" if raw_target in ("about", "bio") else ""
        if not target_field and section.lower() in ("о себе", "about", "summary", "саммари", "профиль"):
            target_field = "about"
        sec_key = f"{section.lower()}::{ready_clean[:60].lower()}"
        if sec_key in seen_sections:
            continue
        seen_sections.add(sec_key)
        out.append(
            ResumeRewrite(
                section=section[:100],
                why=why[:240],
                ready_text=ready_clean[:2500],
                target_form_field=target_field,
            )
        )
        if len(out) >= 6:
            break
    return out


def _build_improved_resume_md(
    raw_md: str,
    *,
    profile_name: str,
    bio: str,
    rewrites: list[ResumeRewrite],
    grounding_corpus: str,
    must_have: list[str] | None = None,
    fulltext_queries: list[str] | None = None,
    remote_only: bool = True,
    allowed_office_cities: list[str] | None = None,
) -> str:
    """Валидирует Markdown-черновик от LLM или собирает аккуратный структурированный черновик по фактам."""
    cleaned_raw = normalize_resume_text(raw_md)
    if cleaned_raw and len(cleaned_raw) >= 60:
        if not grounding_corpus or not _has_ungrounded_tech_in_text(cleaned_raw, grounding_corpus):
            return _sanitize_ungrounded_metrics(cleaned_raw, grounding_corpus)

    # Фоллбэк: собираем структурированный Markdown строго из проверенных фактов и готовых блоков
    if not bio.strip() and not rewrites:
        return ""

    lines: list[str] = [f"# {profile_name or 'Резюме кандидата'}", ""]
    format_str = (
        "Удалённо"
        if remote_only
        else (
            f"Удалённо / гибрид ({', '.join(allowed_office_cities)})"
            if allowed_office_cities
            else "Удалённо / офис"
        )
    )
    lines.extend(
        [
            f"- **Формат работы:** {format_str}",
            "- **Портфолио / GitHub:** [ссылка на GitHub или портфолио]",
            "- **Контакты:** [уточнить: Telegram / Email]",
            "",
        ]
    )

    about_rewritten = False
    for rw in rewrites:
        if rw.target_form_field == "about":
            about_rewritten = True
        lines.append(f"## {rw.section}")
        lines.append(rw.ready_text.strip())
        lines.append("")

    if not about_rewritten and bio.strip():
        lines.extend(["## О себе", bio.strip(), ""])

    skills = _dedup_keep_order([*(fulltext_queries or []), *(must_have or [])])
    if skills:
        lines.extend(["## Ключевые навыки и инструменты", ", ".join(skills), ""])

    return "\n".join(lines).strip() + "\n"


def _build_auto_applied_summary(
    profile: ProfileConfig,
    *,
    forbidden_domains: set[str],
    raw_profile: ProfileConfig | None = None,
) -> list[str]:
    """Формирует краткий отчёт о настройках, которые AI уже применил автоматически."""
    items: list[str] = []
    if forbidden_domains:
        labels = [_FORBIDDEN_DOMAIN_LABELS.get(d, d) for d in sorted(forbidden_domains)]
        items.append(
            f"Исключены запрещённые темы: {', '.join(labels)} (добавлены в стоп-слова и убраны из запросов)"
        )

    q_cnt = len(profile.search.queries)
    ft_cnt = len(profile.search.fulltext_queries)
    if q_cnt or ft_cnt:
        items.append(
            f"Настроены поисковые запросы ({q_cnt} шт.) и проверенные маркеры по описанию ({ft_cnt} шт.)"
        )

    if profile.search.remote_only:
        items.append("Формат работы: только удалёнка")
    elif profile.search.allowed_office_cities:
        items.append(
            f"Формат работы: удалёнка + офис/гибрид ({', '.join(profile.search.allowed_office_cities)})"
        )

    if raw_profile is not None:
        raw_ft_cnt = len(raw_profile.search.fulltext_queries)
        if raw_ft_cnt > ft_cnt:
            items.append(
                f"Отфильтровано {raw_ft_cnt - ft_cnt} неподтверждённых или слишком широких маркеров стека"
            )
    return items


def _normalize_resume_advice(raw: Any) -> list[str]:
    """Приводит советы по резюме к чистому списку уникальных строк."""
    if not raw:
        return []
    items = [raw] if isinstance(raw, str) else (raw if isinstance(raw, list) else [])
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("advice") or item.get("tip") or "").strip()
        else:
            text = str(item).strip()
        if not text:
            continue
        low = text.lower()
        if low in seen:
            continue
        seen.add(low)
        result.append(text)
        if len(result) >= 8:
            break
    return result


def _normalize_suggested_edits(raw: Any) -> list[SuggestedEdit]:
    """Валидирует и нормализует список предлагаемых правок формы с graceful fallback."""
    if not isinstance(raw, list):
        return []
    edits: list[SuggestedEdit] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        raw_field = str(item.get("field") or "").strip().lower()
        field_key = _FIELD_ALIASES.get(raw_field, raw_field)
        if field_key not in SUPPORTED_EDIT_FIELDS:
            continue

        val_raw = item.get("value")
        if isinstance(val_raw, list):
            val_str = ", ".join(str(x).strip() for x in val_raw if str(x).strip())
        elif val_raw is None:
            val_str = ""
        else:
            val_str = str(val_raw).strip()

        if not val_str:
            continue

        if field_key == "min_score":
            digits = "".join(ch for ch in val_str if ch.isdigit())
            if not digits:
                continue
            score_num = max(0, min(100, int(digits)))
            val_str = str(score_num)

        raw_mode = str(item.get("mode") or "").strip().lower()
        if field_key == "min_score":
            mode: Literal["replace", "append"] = "replace"
        elif raw_mode in ("replace", "append"):
            mode = raw_mode  # type: ignore[assignment]
        else:
            mode = "append" if field_key in _LIST_EDIT_FIELDS else "replace"

        label = str(item.get("label") or "").strip() or SUPPORTED_EDIT_FIELDS[field_key]
        reason = str(item.get("reason") or "").strip()
        edits.append(
            SuggestedEdit(
                field=field_key,
                label=label,
                mode=mode,
                value=val_str,
                reason=reason,
            )
        )
    return edits


def extract_resume_bytes(filename: str, data: bytes) -> str:
    """Извлекает и аккуратно нормализует текст резюме из .pdf, .docx, .md или .txt."""
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        pages = [(p.extract_text() or "").strip() for p in reader.pages]
        text = "\n\n".join(p for p in pages if p)
        if not text.strip():
            raise ValueError("Не удалось извлечь текст из PDF (возможно, это скан без текстового слоя).")
        return normalize_resume_text(text)
    if ext == ".docx":
        import xml.etree.ElementTree as ET
        import zipfile

        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                xml_bytes = zf.read("word/document.xml")
        except Exception as exc:
            raise ValueError(f"Не удалось прочитать файл DOCX: {exc}") from exc
        root = ET.fromstring(xml_bytes)
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        paragraphs: list[str] = []
        for p_el in root.iter(f"{ns}p"):
            chunks = [t_el.text for t_el in p_el.iter(f"{ns}t") if t_el.text]
            line = "".join(chunks).strip()
            if line:
                paragraphs.append(line)
        text = "\n".join(paragraphs)
        if not text.strip():
            raise ValueError("Не удалось извлечь текст из DOCX (файл пуст).")
        return normalize_resume_text(text)
    if ext in (".md", ".txt", ".yaml", ".yml", ""):
        for enc in ("utf-8", "utf-8-sig", "cp1251"):
            try:
                return normalize_resume_text(data.decode(enc))
            except UnicodeDecodeError:
                continue
        raise ValueError("Не удалось декодировать текстовый файл резюме.")
    raise ValueError(f"Неподдерживаемый формат резюме '{ext}'. Поддерживаются: .pdf, .docx, .md, .txt.")


def extract_resume_file(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(f"Файл резюме не найден: {path}")
    return extract_resume_bytes(path.name, path.read_bytes())


def extract_text_from_resume(source: Path | str, data: bytes | None = None) -> str:
    """Универсальный вход извлечения и нормализации текста резюме из файла или байтов."""
    if data is not None:
        return extract_resume_bytes(str(source), data)
    return extract_resume_file(Path(source))


def rewrite_cover_letter(
    router: LLMRouter,
    profile: ProfileConfig,
    vacancy: dict[str, Any],
    style_hint: str = "короче, конкретнее и приземлённее, без пафоса, 3–4 предложения",
) -> str:
    """Генерирует честный вариант сопроводительного письма с учётом чек-листов отклика и полей профиля."""
    from job_radar.llm.auditor import generate_cover_letter_for_vacancy

    res = generate_cover_letter_for_vacancy(
        vacancy,
        profile,
        router,
        style_hint=style_hint,
    )
    return str(res.get("cover_letter") or "").strip()[:1800]


def generate_interview_prep(
    router: LLMRouter,
    profile: ProfileConfig,
    vacancy: dict[str, Any],
) -> str:
    """Генерирует структурированный пакет подготовки к собеседованию (Markdown)."""
    if not router.is_available:
        raise RuntimeError("Нет настроенного LLM-провайдера для генерации подготовки к собеседованию.")

    lang_hint = "на русском языке" if profile.language == "ru" else "in English"
    system_prompt = (
        "Ты — опытный технический интервьюер и карьерный наставник.\n"
        f"Подготовь сжатый практический план подготовки к собеседованию {lang_hint}.\n"
        "Верни СТРОГО JSON следующей структуры:\n"
        "{\n"
        '  "technical_questions": ["5-7 вероятных вопросов на стыке стека вакансии и пробелов кандидата"],\n'
        '  "talking_points": ["3-4 сильных кейса/тезиса из профиля, которые выгодно подсветить"],\n'
        '  "questions_to_employer": ["3 умных вопроса работодателю по задачам и процессам"],\n'
        '  "risk_mitigation": "как аккуратно закрыть главные пробелы из cons (2-3 предложения)"\n'
        "}"
    )
    user_prompt = (
        f"ПРОФИЛЬ КАНДИДАТА:\n{profile.bio}\n\n"
        f"ВАКАНСИЯ: {vacancy.get('title')} | {vacancy.get('company')} | {vacancy.get('salary')}\n"
        f"Плюсы: {vacancy.get('pros')}\n"
        f"Пробелы (cons): {vacancy.get('cons')}\n"
        f"Красные флаги: {vacancy.get('red_flags')}\n"
        f"Описание:\n{str(vacancy.get('description') or '')[:2500]}"
    )
    parsed, _ = router.complete_structured(system_prompt, user_prompt, InterviewPrepResponse)

    lines: list[str] = ["### Вероятные вопросы на собеседовании"]
    for i, q in enumerate(parsed.technical_questions[:7], start=1):
        lines.append(f"{i}. {q}")
    lines.append("\n### Что подсветить из твоего опыта")
    for pt in parsed.talking_points[:5]:
        lines.append(f"- {pt}")
    if parsed.risk_mitigation:
        lines.append(f"\n### Как закрыть пробелы\n{parsed.risk_mitigation}")
    lines.append("\n### Умные вопросы работодателю")
    for q in parsed.questions_to_employer[:4]:
        lines.append(f"- {q}")
    return "\n".join(lines).strip()


_RESUME_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9_%+-]|\.[A-Za-z0-9])"
)
_RESUME_TG_RE = re.compile(r"(?:telegram|телеграм|tg)\s*[:—\-]?\s*(@[A-Za-z0-9_]{4,})|(?<![A-Za-z0-9._%+-])(@[A-Za-z0-9_]{4,})", re.IGNORECASE)
_RESUME_PHONE_RE = re.compile(r"(?:\+\d{1,3}[\s\-()]*(?:\d[\s\-()]*){9,12}\d)")


def extract_contacts_from_resume(resume_text: str) -> dict[str, str]:
    """Детерминированно извлекает реальные email, Telegram и телефон/WhatsApp строго из текста резюме."""
    txt = resume_text or ""
    email = ""
    m_email = _RESUME_EMAIL_RE.search(txt)
    if m_email:
        email = m_email.group(0).strip()

    telegram = ""
    for m_tg in _RESUME_TG_RE.finditer(txt):
        cand = (m_tg.group(1) or m_tg.group(2) or "").strip()
        if cand and cand.lower().lstrip("@") not in ("gmail", "yandex", "mail", "outlook"):
            # Убеждаемся, что это не часть email-адреса
            idx = m_tg.start(2) if m_tg.group(2) else m_tg.start(1)
            if idx > 0 and txt[idx - 1].isalnum():
                continue
            telegram = cand
            break

    whatsapp = ""
    m_phone = _RESUME_PHONE_RE.search(txt)
    if m_phone:
        digits = re.sub(r"[^\d+]", "", m_phone.group(0))
        if len(digits) >= 11:
            whatsapp = digits

    return {"email": email, "telegram_contact": telegram, "whatsapp_contact": whatsapp}


def analyze_resume_with_advice(
    router: LLMRouter,
    resume_text: str,
    *,
    language: str = "ru",
    custom_instructions: str = "",
    irrelevant_examples: list[dict[str, Any]] | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
) -> ResumeAnalysisResult:
    """Анализирует текст резюме + пожелания и возвращает ProfileConfig, YAML, готовые улучшения резюме и правки."""
    if not router.is_available:
        raise RuntimeError("Нет настроенного LLM-провайдера для анализа резюме.")
    cleaned = normalize_resume_text(resume_text)
    if len(cleaned) < 50:
        raise ValueError("Текст резюме слишком короткий для построения профиля.")

    instr_clean = normalize_resume_text(custom_instructions)
    lang_hint = "на русском языке" if language == "ru" else "in English"
    system_prompt = (
        "Ты — карьерный архитектор и эксперт по поисковым системам вакансий (HH.ru, Habr, Getmatch, Telegram). "
        "По тексту резюме кандидата и его личным пожеланиям создай точный, строго фактический профиль поиска вакансий, "
        "готовые переписанные блоки резюме, цельный Markdown-черновик обновлённого резюме и опциональные правки.\n"
        f"Пиши описания {lang_hint}. Верни СТРОГО JSON:\n"
        "{\n"
        '  "id": "короткий_латинский_slug_профиля",\n'
        '  "name": "Читаемое название трека (например: Python / Автоматизация)",\n'
        '  "language": "ru или en",\n'
        '  "bio": "строго по фактам резюме (5-8 строк): ЧЁТКО разделяй общий опыт и конкретную роль, перечисляй ТОЛЬКО реальный стек и конкретные проекты из резюме, формат работы. ЗАПРЕЩЕНО дописывать «коммерческую экспертизу» или технологии, которых нет в тексте",\n'
        '  "email": "реальный email кандидата из текста резюме (СТРОГО если указан в тексте; иначе пустая строка, выдумывать запрещено!)",\n'
        '  "portfolio_url": "реальная ссылка на GitHub или портфолио из текста резюме (или пустая строка, если не указана)",\n'
        '  "telegram_contact": "реальный @username кандидата в Telegram из текста резюме (или пустая строка, если не указан)",\n'
        '  "whatsapp_contact": "реальный телефон / WhatsApp кандидата из текста резюме (или пустая строка, если не указан)",\n'
        '  "salary_expectation": "ориентир по ЗП из резюме/пожеланий (или пустая строка)",\n'
        '  "languages": {"ru": "родной", "en": "честный уровень из резюме (или пустой объект {}, если языки не указаны)"},\n'
        '  "honesty_rules": "краткие правила честности для откликов: что не приукрашивать по этому резюме (1-2 предложения)",\n'
        '  "facts": {\n'
        '    "confirmed_skills": ["ВСЕ реальные технологии, библиотеки, ОС, протоколы и инструменты, явно присутствующие в резюме без потерь (напр.: Python, Selenium, Git, Linux, Pandas, OpenPyXL, REST API, PowerShell)"],\n'
        '    "confirmed_domains": ["подтверждённые направления работы из резюме (напр.: автоматизация отчётности, веб-парсинг, внутренние десктоп-утилиты, интеграция LLM, ИТ-инфраструктура/Linux)"],\n'
        '    "experience_breakdown": ["честная раскладка стажа по ролям без склейки (напр.: ~3 года: ИТ-инфраструктура, поддержка и автоматизация отчётности; проектная практика: Python-скрипты, парсеры, локальные LLM)"],\n'
        '    "not_claimed_domains": ["смежные области и классы технологий, которых НЕТ в резюме и которые ЗАПРЕЩЕНО приписывать кандидату (напр.: классический веб-бэкенд (Django/FastAPI/Flask), продакшн SQL-БД, DevOps/Kubernetes)"],\n'
        '    "projects_brief": ["2-5 кратких однострочных фактов о реальных проектах из резюме"]\n'
        "  },\n"
        '  "must_have": ["3-4 базовых требования к роли (НЕ записывай мягкие предпочтения вроде ГПХ/самозанятости как жёсткий must-have, чтобы не резать ТК РФ!)"],\n'
        '  "nice_to_have": ["3-5 желательных плюсов (сюда относи предпочтительный тип договора ГПХ/СЗ и доп. инструменты)"],\n'
        '  "deal_breakers": ["3-5 ТОЛЬКО жёстких стоп-факторов (холодные звонки, продажи, 1С и т.п.)"],\n'
        '  "custom_instructions": "сформулированные правила скоринга с чётким разделением: 1) Жёсткие запреты (без холодных звонков и продаж); 2) Мягкие предпочтения (предпочтительно ГПХ/самозанятость, но подходят и другие варианты удалёнки с ТК РФ; обычное общение в команде допустимо)",\n'
        '  "queries": ["5-7 коротких запросов СТРОГО по 1-2 слова, как реально пишут работодатели в заголовках: Python разработчик, AI инженер, Инженер автоматизации"],\n'
        '  "fulltext_queries": ["4-7 коротких массовых связок СТРОГО по 2 слова для HH/Zarplata (напр.: Python парсинг, Python автоматизация, Python Telegram, AI автоматизация). ЗАПРЕЩЕНО склеивать 3-4 редких инструмента в одну строку!"],\n'
        '  "tg_keywords": ["10-18 коротких ключевых слов/корней в нижнем регистре для Telegram-каналов (без запрещённых тем)"],\n'
        '  "stop_words_title": ["10-15 стоп-слов ТОЛЬКО для явного мусора: продажи, холодные звонки, 1с, курьер, монтаж, нецелевые грейды senior/lead/principal, qa/тестировщик (если не QA). ЗАПРЕЩЕНО добавлять смежные навыки кандидата!"],\n'
        '  "allowed_office_cities": ["города для офиса/гибрида, если применимо, иначе []"],\n'
        '  "min_salary": число_или_null,\n'
        '  "salary_currency": "RUB | KZT | USD | EUR",\n'
        '  "remote_only": true_или_false,\n'
        '  "resume_rewrites": [\n'
        "    {\n"
        '      "section": "Название раздела резюме (например: О себе, Проект X, Опыт работы — Автоматизация)",\n'
        '      "why": "1 короткое предложение, что именно усиливает эта переработка",\n'
        '      "ready_text": "ГОТОВЫЙ переписанный текст блока, который можно сразу скопировать в резюме. СТРОГО по фактам резюме; если не хватает реальной цифры или ссылки — ставь явный плейсхолдер вида [уточнить: напр. экономия X ч/нед] или [ссылка на GitHub], НИКОГДА не выдумывай цифры!",\n'
        '      "target_form_field": "about или пустая строка"\n'
        "    }\n"
        "  ],\n"
        '  "improved_resume_md": "цельный структурированный Markdown-черновик обновлённого резюме со всеми улучшениями и честными плейсхолдерами вместо выдуманных цифр/ссылок",\n'
        '  "resume_advice": ["2-4 кратких тезиса-резюме ключевых улучшений (для обратной совместимости)"],\n'
        '  "suggested_edits": [\n'
        "    {\n"
        '      "field": "about | queries | fulltext_queries | title_exclude | custom_instructions | allowed_office_cities | min_score",\n'
        '      "label": "Русское название поля",\n'
        '      "mode": "replace | append",\n'
        '      "value": "только ОПЦИОНАЛЬНОЕ значение, которого ещё нет в основных полях профиля",\n'
        '      "reason": "кратко зачем это улучшит выдачу"\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        "ЖЁСТКИЕ ПРАВИЛА ПОИСКА И ПРОТИВ ГАЛЛЮЦИНАЦИЙ:\n"
        "1. ПОЛЕ queries (5-7 шт.): ТОЛЬКО 1–2 слова, как реально называют вакансии работодатели («Python разработчик», «AI инженер», «Инженер автоматизации», «Разработчик парсеров»).\n"
        "2. ПОЛЕ fulltext_queries (4-7 шт.): генерируй ТОЛЬКО короткие массовые связки по 2 слова («Python парсинг», «Python автоматизация», «Python Telegram», «AI автоматизация», «Python Selenium») из реального стека резюме.\n"
        "   - КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО склеивать 3–4 редких инструмента в одну строку (вроде «FastAPI Celery Redis Docker») — на HH это даёт 0 вакансий!\n"
        "   - ЗАПРЕЩЕНЫ одиночные слишком широкие слова: python, it, api, rest, rest api, sql, git, linux, windows, ai, ии, код.\n"
        "   - ЗАПРЕЩЕНО додумывать популярные фреймворки «по ассоциации» (LangChain, LlamaIndex, CrewAI, Docker, PostgreSQL, FastAPI, Django, Asyncio, Kubernetes, n8n и т.п.), если их НЕТ в резюме.\n"
        "3. ПОЛЕ stop_words_title: включай ТОЛЬКО явный мусор (продажи, sales, холодные звонки, колл-центр, 1с, выездное железо/монтажник, нецелевые грейды senior/lead/principal, qa/тестировщик, спам). КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО добавлять в стоп-слова смежные навыки самого кандидата из резюме (сисадмин, поддержка, support, helpdesk, fastapi, linux и т.п.), если только кандидат сам прямо не потребовал их исключить!\n"
        "4. МЯГКИЕ И ЖЁСТКИЕ ОГРАНИЧЕНИЯ: чётко разделяй жёсткие запреты («без холодных звонков и продаж») и мягкие предпочтения («предпочтительно ГПХ/самозанятость, но рассматриваю и другие варианты удалёнки»), чтобы скорер не занижал балл нормальным удалённым вакансиям с ТК РФ или без указания типа договора, и не штрафовал за обычное рабочее общение внутри команды.\n"
        "5. ПОЛЕ bio / about, resume_rewrites и improved_resume_md: ТОЛЬКО факты из резюме. Чётко разделяй общий стаж и конкретные роли/проекты. Не выдумывай цифры.\n"
        "6. ПОЛЕ facts (паспорт фактов кандидата): в confirmed_skills переноси ВСЕ реальные технологии из резюме без потерь; в experience_breakdown отделяй общий ИТ-стаж от стажа разработки; в not_claimed_domains фиксируй отсутствующие смежные домены."
    )
    user_parts = [f"ТЕКСТ РЕЗЮМЕ:\n{cleaned[:8000]}"]
    if instr_clean:
        user_parts.append(
            "ПОЖЕЛАНИЯ И ЖЁСТКИЕ ОГРАНИЧЕНИЯ КАНДИДАТА (ВЫСШИЙ ПРИОРИТЕТ):\n"
            f"{instr_clean}\n"
            "Запрещённые здесь темы не должны попадать в queries/fulltext_queries/tg_keywords и обязаны быть в stop_words_title."
        )
    if irrelevant_examples:
        neg_lines = _format_irrelevant_examples_lines(irrelevant_examples)
        if neg_lines:
            user_parts.append(
                "НЕДАВНИЕ ВАКАНСИИ, ПОМЕЧЕННЫЕ КАНДИДАТОМ КАК «МИМО»:\n"
                + "\n".join(neg_lines)
                + "\nУчти эти анти-примеры в stop_words_title, custom_instructions и suggested_edits."
            )
    user_prompt = "\n\n".join(user_parts)
    draft, _ = router.complete_structured(system_prompt, user_prompt, GeneratedProfileDraft)

    if progress_cb is not None:
        progress_cb(65, "Проверяю факты на галлюцинации и собираю готовые улучшенные блоки резюме.")

    lang_val = "en" if draft.language.lower().startswith("en") else "ru"
    final_custom_instructions = draft.custom_instructions.strip() or instr_clean
    extracted_contacts = extract_contacts_from_resume(cleaned)
    # Заземляем контакты: email и телефон принимаются ТОЛЬКО если реально есть в тексте резюме
    draft_email = draft.email.strip()
    grounded_email = (
        draft_email
        if (draft_email and draft_email.isascii() and draft_email.lower() in cleaned.lower())
        else extracted_contacts["email"]
    )
    draft_wa = draft.whatsapp_contact.strip()
    wa_digits = re.sub(r"\D", "", draft_wa)
    cleaned_digits = re.sub(r"\D", "", cleaned)
    grounded_wa = (
        draft_wa
        if (draft_wa and len(wa_digits) >= 10 and wa_digits in cleaned_digits)
        else extracted_contacts["whatsapp_contact"]
    )
    grounded_tg = draft.telegram_contact.strip() or extracted_contacts["telegram_contact"]

    raw_profile = ProfileConfig(
        id=draft.id or "imported_profile",
        name=draft.name or "Imported Profile",
        enabled=True,
        language=lang_val,  # type: ignore[arg-type]
        bio=draft.bio,
        email=grounded_email,
        portfolio_url=draft.portfolio_url,
        telegram_contact=grounded_tg,
        whatsapp_contact=grounded_wa,
        salary_expectation=draft.salary_expectation,
        languages=draft.languages,
        honesty_rules=draft.honesty_rules,
        facts=draft.facts,
        must_have=draft.must_have,
        nice_to_have=draft.nice_to_have,
        deal_breakers=draft.deal_breakers,
        custom_instructions=final_custom_instructions,
        search=FilterConfig(
            queries=draft.queries or ["Developer"],
            fulltext_queries=draft.fulltext_queries,
            tg_keywords=draft.tg_keywords,
            stop_words_title=draft.stop_words_title,
            allowed_office_cities=draft.allowed_office_cities,
            min_salary=draft.min_salary,
            salary_currency=(draft.salary_currency or "RUB").upper(),
            remote_only=draft.remote_only,
        ),
        scoring=ScoringConfig(),
        sources=SourcesConfig(),
    )

    combined_instructions = "\n".join(
        x.strip() for x in (instr_clean, raw_profile.custom_instructions) if x and x.strip()
    )
    forbidden_domains = _extract_forbidden_domains(combined_instructions)
    pos_instructions, _ = _split_instruction_clauses(combined_instructions)
    grounding_corpus = _norm_ground_text(f"{cleaned}\n{pos_instructions}")

    resume_advice = _normalize_resume_advice(draft.resume_advice)
    resume_rewrites = _normalize_resume_rewrites(draft.resume_rewrites, grounding_corpus)
    raw_suggested_edits = _normalize_suggested_edits(draft.suggested_edits)

    # Программная пост-валидация: вырезаем галлюцинации, широкие слова и запрещённые домены
    profile, suggested_edits = _ground_and_clean_profile(
        raw_profile,
        cleaned,
        custom_instructions=instr_clean,
        suggested_edits=raw_suggested_edits,
    )

    improved_resume_md = _build_improved_resume_md(
        draft.improved_resume_md,
        profile_name=profile.name,
        bio=profile.bio,
        rewrites=resume_rewrites,
        grounding_corpus=grounding_corpus,
        must_have=profile.must_have,
        fulltext_queries=profile.search.fulltext_queries,
        remote_only=profile.search.remote_only,
        allowed_office_cities=profile.search.allowed_office_cities,
    )

    # Автодобор советов/улучшений, если модель вернула пустой блок при первичном разборе резюме
    if (not resume_advice and not resume_rewrites) or not suggested_edits:
        fallback_form: dict[str, Any] = {
            "profile_name": profile.name,
            "language": profile.language,
            "bio": profile.bio,
            "custom_instructions": profile.custom_instructions,
            "queries": profile.search.queries,
            "fulltext_queries": profile.search.fulltext_queries,
            "stop_words_title": profile.search.stop_words_title,
            "allowed_office_cities": profile.search.allowed_office_cities,
            "min_salary": profile.search.min_salary,
            "salary_currency": profile.search.salary_currency,
            "remote_only": profile.search.remote_only,
            "min_score": profile.scoring.min_score,
        }
        try:
            review = review_profile_with_ai(
                router,
                fallback_form,
                language=lang_val,
                irrelevant_examples=irrelevant_examples,
                source_text=cleaned,
            )
            if not resume_rewrites and review.resume_rewrites:
                resume_rewrites = review.resume_rewrites
            if not resume_advice and review.resume_advice:
                resume_advice = review.resume_advice
            if not suggested_edits and review.suggested_edits:
                suggested_edits = review.suggested_edits
            if review.improved_resume_md and (not improved_resume_md or not draft.improved_resume_md.strip()):
                improved_resume_md = review.improved_resume_md
        except Exception as exc:
            logger.warning("Автодобор советов/правок после разбора резюме не удался: %s", exc)

    if not resume_advice and resume_rewrites:
        resume_advice = [
            f"{rw.section}: {rw.why}" if rw.why else f"Обновлён блок «{rw.section}»"
            for rw in resume_rewrites
        ]

    auto_applied = _build_auto_applied_summary(
        profile,
        forbidden_domains=forbidden_domains,
        raw_profile=raw_profile,
    )

    yaml_text = yaml.safe_dump(
        profile.model_dump(mode="json"),
        allow_unicode=True,
        sort_keys=False,
        width=110,
    )
    return ResumeAnalysisResult(
        profile=profile,
        yaml_text=yaml_text,
        auto_applied=auto_applied,
        resume_rewrites=resume_rewrites,
        improved_resume_md=improved_resume_md,
        resume_advice=resume_advice,
        suggested_edits=suggested_edits,
    )


def generate_profile_from_resume(
    router: LLMRouter,
    resume_text: str,
    *,
    language: str = "ru",
    custom_instructions: str = "",
) -> tuple[ProfileConfig, str]:
    """Анализирует текст резюме и возвращает валидный ProfileConfig + готовый YAML."""
    analysis = analyze_resume_with_advice(
        router,
        resume_text,
        language=language,
        custom_instructions=custom_instructions,
    )
    return analysis.profile, analysis.yaml_text


def _format_irrelevant_examples_lines(examples: list[dict[str, Any]] | None) -> list[str]:
    """Форматирует последние негативные анти-примеры («МИМО») в компактные строки для промпта."""
    if not examples:
        return []
    lines: list[str] = []
    for item in examples[:10]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        company = str(item.get("company") or "").strip()
        reason = str(item.get("feedback_reason") or item.get("user_notes") or "").strip()
        if not title and not reason:
            continue
        parts = [title or "Без названия"]
        if company:
            parts.append(company)
        if reason:
            parts.append(f"Причина: {reason}")
        lines.append("- " + " | ".join(parts))
    return lines


def review_profile_with_ai(
    router: LLMRouter,
    form_data: dict[str, Any],
    *,
    language: str = "ru",
    irrelevant_examples: list[dict[str, Any]] | None = None,
    source_text: str = "",
) -> ProfileReviewResult:
    """Анализирует текущие поля формы профиля и возвращает готовые улучшения резюме и опциональные правки."""
    if not router.is_available:
        raise RuntimeError("Нет настроенного LLM-провайдера для анализа профиля.")

    lang_val = "en" if str(form_data.get("language") or language).lower().startswith("en") else "ru"
    lang_hint = "на русском языке" if lang_val == "ru" else "in English"

    about = normalize_resume_text(str(form_data.get("bio") or form_data.get("about") or ""))
    custom_instr = normalize_resume_text(str(form_data.get("custom_instructions") or ""))
    profile_name = str(form_data.get("profile_name") or "").strip()
    queries_list = _coerce_str_list(form_data.get("queries"))
    fulltext_list = _coerce_str_list(form_data.get("fulltext_queries"))
    stop_words_list = _coerce_str_list(form_data.get("stop_words_title") or form_data.get("title_exclude"))
    cities_list = _coerce_str_list(form_data.get("allowed_office_cities"))
    queries = ", ".join(queries_list)
    fulltext_queries = ", ".join(fulltext_list)
    title_exclude = ", ".join(stop_words_list)
    allowed_cities = ", ".join(cities_list)
    min_score_str = str(form_data.get("min_score") or 60).strip()
    min_score_int = int(min_score_str) if min_score_str.isdigit() else 60
    min_salary = str(form_data.get("min_salary") or "").strip()
    salary_currency = str(form_data.get("salary_currency") or "RUB").strip().upper()
    remote_only = bool(form_data.get("remote_only", True))

    if not any([about, queries, fulltext_queries, custom_instr, profile_name]):
        raise ValueError("Заполните хотя бы описание профиля, запросы или пожелания для анализа AI.")

    system_prompt = (
        "Ты — карьерный консультант и эксперт по поисковым фильтрам вакансий.\n"
        "Проанализируй текущие настройки профиля кандидата и его пожелания, чтобы улучшить релевантность выдачи "
        "и подготовить ГОТОВЫЕ переписанные блоки резюме.\n"
        f"Пиши {lang_hint}. Верни СТРОГО JSON:\n"
        "{\n"
        '  "facts": {\n'
        '    "confirmed_skills": ["ВСЕ реальные технологии, библиотеки, ОС, протоколы и инструменты, явно присутствующие в профиле/резюме без потерь (напр.: Python, Selenium, Git, Linux, Pandas, REST API, PowerShell)"],\n'
        '    "confirmed_domains": ["подтверждённые направления работы из профиля/резюме"],\n'
        '    "experience_breakdown": ["честная раскладка стажа по ролям без склейки общего стажа с коммерческой разработкой"],\n'
        '    "not_claimed_domains": ["смежные области и классы технологий, которых НЕТ в профиле/резюме и которые запрещено приписывать кандидату (напр.: классический веб-бэкенд (Django/FastAPI/Flask), продакшн SQL-БД, DevOps/Kubernetes)"],\n'
        '    "projects_brief": ["2-5 кратких однострочных фактов о реальных проектах"]\n'
        "  },\n"
        '  "resume_rewrites": [\n'
        "    {\n"
        '      "section": "Название раздела резюме (например: О себе, Ключевые проекты)",\n'
        '      "why": "1 короткое предложение, что именно усиливает правка",\n'
        '      "ready_text": "ГОТОВЫЙ переписанный текст блока строго по фактам профиля; если не хватает цифр/ссылок — используй плейсхолдер [уточнить: напр. экономия X ч/нед] или [ссылка на GitHub]",\n'
        '      "target_form_field": "about или пустая строка"\n'
        "    }\n"
        "  ],\n"
        '  "improved_resume_md": "цельный структурированный Markdown-черновик обновлённого резюме строго по фактам с плейсхолдерами вместо выдуманных цифр",\n'
        '  "resume_advice": [\n'
        '    "2-4 кратких тезиса-резюме ключевых улучшений резюме"\n'
        "  ],\n"
        '  "suggested_edits": [\n'
        "    {\n"
        '      "field": "about | queries | fulltext_queries | title_exclude | custom_instructions | allowed_office_cities | min_score",\n'
        '      "label": "Русское название поля",\n'
        '      "mode": "replace | append",\n'
        '      "value": "предлагаемое значение или список через запятую (только новое, без дублей текущих значений)",\n'
        '      "reason": "кратко зачем это улучшит выдачу"\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        "Жёсткие правила (анти-галлюцинации):\n"
        "- Используй только допустимые ключи field: about, queries, fulltext_queries, title_exclude, custom_instructions, allowed_office_cities, min_score.\n"
        "- Для списковых полей предпочитай mode='append', не дублируя уже указанные значения.\n"
        "- СТРОГО ЗАПРЕЩЕНО приписывать технологии и фреймворки, которых нет в тексте профиля/резюме (никаких LangChain, LlamaIndex, CrewAI, Docker, PostgreSQL, FastAPI, Django, Asyncio, Kubernetes, n8n «по ассоциации»!), и НЕ выдумывай числа/проценты — ставь явные плейсхолдеры [...].\n"
        "- В fulltext_queries генерируй ТОЛЬКО короткие массовые связки по 2 слова (напр. Python парсинг, Python автоматизация, AI автоматизация), запрещены одиночные широкие слова (python, ai, api, sql, git, linux) и запрещено склеивать 3-4 редких инструмента в одну строку!\n"
        "- В queries предлагай только короткие 1-2 словные названия ролей, как пишут работодатели.\n"
        "- В title_exclude включай ТОЛЬКО явный мусор (продажи, холодные звонки, 1С, senior/lead, QA). ЗАПРЕЩЕНО добавлять смежные навыки кандидата из резюме (сисадмин, поддержка, support, helpdesk, fastapi и т.п.), если он сам их не запретил!\n"
        "- Разделяй жёсткие запреты (без холодных звонков и продаж) и мягкие предпочтения (предпочтительно ГПХ/СЗ, но подходят и другие варианты удалёнки с ТК РФ).\n"
        "- В facts.confirmed_skills переноси все реально упомянутые технологии без потерь, в experience_breakdown отделяй общий стаж от коммерческой разработки, а в not_claimed_domains явно фиксируй отсутствующие смежные роли/технологии (например, классический веб-бэкенд Django/FastAPI/Flask и продакшн SQL-БД, если их нет в профиле).\n"
        "- Если переданы вакансии, помеченные кандидатом как «МИМО», обязательно извлеки из них общие паттерны и предложи новые стоп-слова в title_exclude (mode='append') и/или правила в custom_instructions (mode='append')."
    )
    user_parts = [
        f"ТЕКУЩИЙ ПРОФИЛЬ ФОРМЫ:\n"
        f"Название трека: {profile_name or '(не указано)'}\n"
        f"О себе (about): {about or '(пусто)'}\n"
        f"Поисковые запросы (queries): {queries or '(пусто)'}\n"
        f"Маркеры по описанию (fulltext_queries): {fulltext_queries or '(пусто)'}\n"
        f"Стоп-слова в заголовке (title_exclude): {title_exclude or '(пусто)'}\n"
        f"Только удалёнка: {'да' if remote_only else 'нет'}\n"
        f"Города для офиса/гибрида (allowed_office_cities): {allowed_cities or '(пусто)'}\n"
        f"Мин. зарплата: {min_salary or 'не задана'} {salary_currency}\n"
        f"Мин. балл AI (min_score): {min_score_str}\n\n"
        f"ПОЖЕЛАНИЯ И ЖЁСТКИЕ ОГРАНИЧЕНИЯ ДЛЯ AI (custom_instructions):\n"
        f"{custom_instr or '(не заданы)'}"
    ]
    neg_lines = _format_irrelevant_examples_lines(irrelevant_examples)
    if neg_lines:
        user_parts.append(
            "НЕДАВНИЕ ВАКАНСИИ, ПОМЕЧЕННЫЕ КАНДИДАТОМ КАК «МИМО» (АНТИ-ПРИМЕРЫ):\n"
            + "\n".join(neg_lines)
            + "\nНа основе этих анти-примеров предложи конкретные новые стоп-слова для title_exclude и/или правила для custom_instructions."
        )
    user_prompt = "\n\n".join(user_parts)

    draft, _ = router.complete_structured(system_prompt, user_prompt, ProfileReviewDraft)
    raw_edits = _normalize_suggested_edits(draft.suggested_edits)

    forbidden_domains = _extract_forbidden_domains(custom_instr)
    pos_instructions, _ = _split_instruction_clauses(custom_instr)
    grounding_corpus = _norm_ground_text(
        "\n".join(x for x in (source_text, about, queries, fulltext_queries, pos_instructions) if x)
    )
    cleaned_edits = _filter_suggested_edits(
        raw_edits,
        grounding_corpus=grounding_corpus,
        forbidden_domains=forbidden_domains,
        existing_fulltext=fulltext_list,
        existing_queries=queries_list,
        existing_stop_words=stop_words_list,
        existing_cities=cities_list,
        existing_bio=about,
        existing_custom_instructions=custom_instr,
        existing_min_score=min_score_int,
    )
    rewrites = _normalize_resume_rewrites(draft.resume_rewrites, grounding_corpus)
    advice = _normalize_resume_advice(draft.resume_advice)
    if not advice and rewrites:
        advice = [
            f"{rw.section}: {rw.why}" if rw.why else f"Обновлён блок «{rw.section}»"
            for rw in rewrites
        ]
    improved_md = _build_improved_resume_md(
        draft.improved_resume_md,
        profile_name=profile_name,
        bio=about,
        rewrites=rewrites,
        grounding_corpus=grounding_corpus,
        fulltext_queries=fulltext_list,
        remote_only=remote_only,
        allowed_office_cities=cities_list,
    )
    facts_source = "\n".join(x for x in (source_text, about, fulltext_queries) if x)
    cleaned_facts = _ground_candidate_facts(
        draft.facts,
        facts_source,
        custom_instructions=custom_instr,
    )
    return ProfileReviewResult(
        facts=cleaned_facts,
        resume_rewrites=rewrites,
        improved_resume_md=improved_md,
        resume_advice=advice,
        suggested_edits=cleaned_edits,
    )
