"""Глубокий аудит подозрительных вакансий: гидратация, разбор подвохов, честная сверка и письмо по фактам."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from job_radar.config_schema import HttpConfig, ProfileConfig, RuntimeSettings
from job_radar.http_client import HttpClient
from job_radar.llm.letter_guard import (
    refine_cover_letter_with_editor,
    sanitize_ai_style_markers,
    sanitize_honest_fit,
    vacancy_requires_human_answer,
    validate_and_fix_cover_letter,
)
from job_radar.llm.prompts import PromptBuilder, format_description_for_phase2
from job_radar.llm.router import LLMRouter
from job_radar.normalization import (
    clean_html,
    detect_empty_or_spam_vacancy,
    detect_fake_remote,
    detect_freelance_and_salary_clickbait,
    sanitize_user_scoring_text,
)
from job_radar.sources.base import SourceContext, Vacancy
from job_radar.sources.registry import ensure_builtin_sources_loaded, get_source

logger = logging.getLogger(__name__)

VERDICT_DEFAULT_LABELS: dict[str, str] = {
    "clean": "Надёжная",
    "suspicious": "Есть сомнения",
    "high_risk": "Высокий риск",
}

SCORE_BREAKDOWN_KEYS: tuple[str, ...] = (
    "stack_tasks",
    "experience_level",
    "conditions_fit",
    "company_clarity",
)

_HYDRATE_MIN_DESC_LEN = 600

_ATS_SKILL_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("python", "python 3", "python3", "питон"),
    ("selenium", "selenium webdriver", "селениум"),
    ("beautifulsoup", "beautifulsoup4", "bs4"),
    ("git", "гит"),
    ("linux", "линукс"),
    ("powershell", "power shell", "ps1"),
    ("rest api", "restful api", "restful", "rest"),
    ("postgresql", "postgres", "постгрес"),
    ("docker", "докер"),
    ("kubernetes", "k8s", "кубернетес"),
    ("sqlite", "sqlite3"),
    ("pandas", "пандас"),
    ("openpyxl", "open pyxl"),
    ("telegram", "телеграм", "tg"),
    ("telegram bot api", "telegram bots", "телеграм-боты", "telegram-боты"),
    ("llm", "large language models", "языковые модели"),
    ("pyqt", "pyqt5", "pyqt6"),
    ("pyside", "pyside6"),
    ("pyinstaller", "py installer"),
    ("javascript", "js"),
    ("typescript", "ts"),
    ("html", "html5"),
    ("css", "css3"),
    ("ms excel", "excel"),
    ("ms office", "office"),
    ("bash", "shell"),
    ("ci/cd", "cicd"),
    ("ui.vision", "uivision", "ui vision"),
    ("fastapi", "fast api"),
    ("pydantic", "pydantic v2", "pydantic2"),
    ("react", "react 19", "reactjs", "react.js"),
    ("node.js", "nodejs", "node"),
    ("playwright", "playwright e2e"),
    ("vitest",),
    ("pytest",),
    ("ffmpeg",),
    ("faster-whisper", "whisper", "groq whisper"),
    ("cursor", "cursor ide", "cursor ai"),
    ("claude code", "claude", "anthropic claude"),
    ("codex", "openai codex"),
    ("antigravity",),
    ("vibe coding", "ai-native workflow", "ai native workflow", "vibe-coding"),
)

_ATS_NOISE_WRAPPER_RE = re.compile(
    r"\b(?:"
    r"добав(?:ить|ьте|ь)|указ(?:ать|жите)|подсвет(?:ить|ите)|упомян(?:уть|ите)|"
    r"включ(?:ить|ите)|пропис(?:ать|шите)|отмет(?:ить|ьте)|подготов(?:ить|ьте)|уточн(?:ить|ите)|"
    r"в\s+резюме|в\s+профил[ье]|в\s+навык(?:и|ах)|в\s+стек(?:е)?|к\s+собес(?:у|едованию)?|"
    r"опыт\s+работы\s+с|опыт\s+с|опыт\s+в|работу\s+с|работа\s+с|знание|владение|навыки|навык|"
    r"инструмент(?:ы)?|технологи[юи]|библиотек[уи]|язык|систем[уы]|контрол[ья]\s+версий|"
    r"add|highlight|include|mention|resume|cv|experience\s+with|knowledge\s+of"
    r")\b",
    re.IGNORECASE,
)

_ATS_LEADING_ACTION_RE = re.compile(
    r"^(?P<prefix>(?:(?:\d+[.)]|[-•*])\s*)?"
    r"(?:(?:добав\w*|указ\w*|подсвет\w*|упомян\w*|включ\w*|пропис\w*|отмет\w*|"
    r"подготов\w*|уточн\w*|не\s+хватает|отсутству\w*|нет\s+в\s+(?:резюме|профиле)|"
    r"add|highlight|include|missing)\b[^,:;]{0,60}?"
    r"(?:\b(?:в\s+резюме|в\s+профиль|в\s+навыки|опыт\s+работы\s+с|опыт\s+с|опыт\s+в|"
    r"работу\s+с|знание|владение|навыки|к\s+собесу|к\s+собеседованию)\b)?)\s+)(?P<rest>.+)$",
    re.IGNORECASE,
)


def _norm_ats_text(text: str) -> str:
    low = (text or "").strip().lower().replace("ё", "е")
    return re.sub(r"\s+", " ", low).strip()


def _expand_confirmed_skills(confirmed_skills: list[str]) -> set[str]:
    expanded: set[str] = set()
    for raw in confirmed_skills:
        norm = _norm_ats_text(raw)
        if not norm:
            continue
        expanded.add(norm)
        # Если навык записан со скобками вида "Python (Pandas, OpenPyXL)", индексируем и части
        for part in re.split(r"[,;/()]+", norm):
            p = part.strip()
            if p:
                expanded.add(p)
        for group in _ATS_SKILL_ALIAS_GROUPS:
            if any(norm == g for g in group):
                expanded.update(group)
    # Второй проход: раскрываем алиасы для подчастей, извлечённых из скобок/перечислений
    extra: set[str] = set()
    for item in expanded:
        for group in _ATS_SKILL_ALIAS_GROUPS:
            if item in group:
                extra.update(group)
    expanded.update(extra)
    return expanded


def _strip_ats_item_core(item: str) -> str:
    """Снимает вводные глаголы/предлоги и необязательные пояснения, оставляя смысловое ядро пункта."""
    s = _norm_ats_text(item)
    # Убираем пояснения в скобках, если в скобках нет латинских техтерминов
    s = re.sub(r"\(([^()]*)\)", lambda m: "" if not re.search(r"[a-z]{2,}", m.group(1)) else f" {m.group(1)} ", s)
    s = _ATS_NOISE_WRAPPER_RE.sub(" ", s)
    s = re.sub(r"^[\d.)•*\-:;\s]+", "", s)
    s = re.sub(r"[\s.,;:!?«»\"'()]+$", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _is_ats_item_confirmed(item: str, confirmed_set: set[str]) -> bool:
    """Возвращает True, если элемент списка пробелов целиком соответствует уже подтверждённому навыку."""
    raw_norm = _norm_ats_text(item).strip(" .,:;!?«»\"'()")
    if not raw_norm:
        return True
    if raw_norm in confirmed_set:
        return True

    core = _strip_ats_item_core(item)
    if not core:
        return False
    if core in confirmed_set:
        return True

    # Составной элемент из нескольких подтверждённых навыков через "/" (напр. "Git / Linux")
    slash_parts = [p.strip() for p in re.split(r"\s*/\s*", core) if p.strip()]
    if len(slash_parts) > 1 and all(p in confirmed_set for p in slash_parts):
        return True

    # Проверяем случай "selenium webdriver" / "git (контроль версий)" -> если базовый навык с версией совпадает
    base = re.sub(r"\s*[0-9]+(?:\.[0-9]+)*$", "", core).strip()
    if base and len(base) >= 4 and base in confirmed_set:
        return True
    return False


def _split_ats_items(body: str) -> list[str]:
    """Разбивает перечисление навыков в ats_gaps по запятым, буллетам и союзу 'и'/'and'."""
    chunks = re.split(r"\s*(?:,|•|·|\band\b|\bи\b)\s*", body, flags=re.IGNORECASE)
    return [c.strip(" .;-–—") for c in chunks if c and c.strip(" .;-–—")]


def clean_ats_gaps(ats_gaps: str, confirmed_skills: list[str]) -> str:
    """Детерминированно удаляет из ats_gaps ложные советы добавить навыки, уже присутствующие в confirmed_skills."""
    raw = (ats_gaps or "").strip()
    if not raw:
        return ""
    confirmed_set = _expand_confirmed_skills(confirmed_skills)
    if not confirmed_set:
        return raw

    # Делим на сегменты по строкам, точке с запятой или границе предложений (не ломая Node.js / UI.Vision)
    segments = [
        seg.strip()
        for seg in re.split(r"(?:\n+|;\s*|(?<=[.!?])\s+(?=(?:\d+[.)]\s*|[А-ЯЁA-Z•\-])))", raw)
        if seg and seg.strip()
    ]

    cleaned_segments: list[str] = []
    removed_any = False

    for seg in segments:
        # Вариант 1: сегмент с двоеточием «Префикс: навык1, навык2, навык3»
        if ":" in seg:
            prefix, body = seg.split(":", 1)
            body_clean = body.strip()
            if not body_clean:
                continue
            items = _split_ats_items(body_clean)
            if not items:
                continue
            kept: list[str] = []
            seg_removed = False
            for it in items:
                if _is_ats_item_confirmed(it, confirmed_set):
                    seg_removed = True
                    removed_any = True
                else:
                    kept.append(it)
            if kept:
                cleaned_segments.append(f"{prefix.strip()}: {', '.join(kept)}" if seg_removed else seg)
            continue

        # Вариант 2: сегмент без двоеточия (напр. «Добавить в резюме Selenium, Git и asyncio»)
        items = _split_ats_items(seg)
        if not items:
            continue

        # Выделяем возможный глагольный префикс из первого элемента
        lead_prefix = ""
        first_item = items[0]
        lead_match = _ATS_LEADING_ACTION_RE.match(first_item)
        if lead_match:
            cand_prefix = lead_match.group("prefix").strip()
            cand_rest = lead_match.group("rest").strip()
            if cand_rest:
                lead_prefix = cand_prefix
                items[0] = cand_rest

        kept_items: list[str] = []
        seg_removed = False
        for it in items:
            if _is_ats_item_confirmed(it, confirmed_set):
                seg_removed = True
                removed_any = True
            else:
                kept_items.append(it)

        if not seg_removed:
            cleaned_segments.append(seg)
        elif kept_items:
            if lead_prefix:
                cleaned_segments.append(f"{lead_prefix} {', '.join(kept_items)}")
            else:
                cleaned_segments.append(", ".join(kept_items))

    if not cleaned_segments:
        return "" if removed_any else raw

    result = "; ".join(cleaned_segments).strip()
    return re.sub(r"\s{2,}", " ", result)


def clean_gap_list(gaps: list[str], confirmed_skills: list[str]) -> list[str]:
    """Очищает список пробелов (must_have_gaps / nice_to_have_gaps) от уже подтверждённых навыков кандидата."""
    if not gaps:
        return []
    confirmed_set = _expand_confirmed_skills(confirmed_skills)
    out: list[str] = []
    seen: set[str] = set()
    for raw_item in gaps:
        item = str(raw_item or "").strip(" •-*–—.;")
        if not item:
            continue
        if confirmed_set:
            if _is_ats_item_confirmed(item, confirmed_set):
                continue
            if "," in item or ";" in item:
                parts = [p for p in _split_ats_items(item) if not _is_ats_item_confirmed(p, confirmed_set)]
                if not parts:
                    continue
                item = ", ".join(parts)
            elif "/" in item and "ci/cd" not in _norm_ats_text(item):
                slash_parts = [p.strip() for p in re.split(r"\s*/\s*", item) if p.strip()]
                if len(slash_parts) > 1:
                    kept_slash = [p for p in slash_parts if not _is_ats_item_confirmed(p, confirmed_set)]
                    if not kept_slash:
                        continue
                    if len(kept_slash) < len(slash_parts):
                        item = " / ".join(kept_slash)
            else:
                cleaned_single = clean_ats_gaps(item, confirmed_skills)
                if not cleaned_single:
                    continue
        low = _norm_ats_text(item)
        if not low or low in seen:
            continue
        seen.add(low)
        out.append(item[:180])
    return out


def build_compat_ats_gaps(
    must_have_gaps: list[str],
    nice_to_have_gaps: list[str],
    fallback_ats_gaps: str = "",
    confirmed_skills: list[str] | None = None,
) -> str:
    """Собирает обратно совместимую компактную строку ats_gaps из очищенных списков пробелов."""
    skills = confirmed_skills or []
    must_clean = clean_gap_list(must_have_gaps, skills)
    must_seen = {_norm_ats_text(x) for x in must_clean}
    nice_clean = [x for x in clean_gap_list(nice_to_have_gaps, skills) if _norm_ats_text(x) not in must_seen]
    parts: list[str] = []
    if must_clean:
        parts.append(f"Обязательно: {', '.join(must_clean)}")
    if nice_clean:
        parts.append(f"Плюсом: {', '.join(nice_clean)}")
    if parts:
        return " | ".join(parts)[:350]
    return clean_ats_gaps(fallback_ats_gaps, skills)[:350]


def _clean_list(raw: Any, max_items: int = 6) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        items = [line.strip(" -•*\t") for line in raw.splitlines() if line.strip(" -•*\t")]
    elif isinstance(raw, list):
        items = [str(x).strip() for x in raw if str(x).strip()]
    else:
        items = []
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        low = it.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(it[:360])
        if len(out) >= max_items:
            break
    return out


def _clean_score_breakdown(raw: Any) -> dict[str, int]:
    """Нормализует 4-осевой рубрикатор score_breakdown (0..25 на каждую ось)."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for key in SCORE_BREAKDOWN_KEYS:
        if key not in raw or raw[key] is None:
            continue
        val = raw[key]
        try:
            num = int(round(float(val)))
        except (TypeError, ValueError):
            continue
        out[key] = max(0, min(25, num))
    return out


_EXPLICIT_CHECKLIST_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?:начн(?:и|ите)\s+(?:свой\s+)?(?:отклик|сопроводительное(?:\s+письмо)?|письмо)\s+(?:со\s+)?(?:слов[аом]?|фраз[ыой])\s*[«\"']?([^\n.;!]{2,60})[»\"']?)",
            re.IGNORECASE,
        ),
        "Начать отклик со слова/фразы: {0}",
    ),
    (
        re.compile(
            r"(?:кодов(?:ое|ым)\s+слов(?:о|ом)|проверочн(?:ое|ым)\s+слов(?:о|ом))\s*[:—\-]?\s*[«\"']?([^\n.;!]{2,50})[»\"']?",
            re.IGNORECASE,
        ),
        "Указать кодовое слово: {0}",
    ),
    (
        re.compile(
            r"(?:в\s+(?:сопроводительном(?:\s+письме)?|отклике)\s+(?:обязательно\s+)?(?:укаж(?:и|ите)|напиш(?:и|ите)|пришл(?:и|ите)|ответь(?:те)?)\s+([^\n]{6,160}))",
            re.IGNORECASE,
        ),
        "В отклике: {0}",
    ),
    (
        re.compile(
            r"(?:обязательно\s+(?:укаж(?:и|ите)|напиш(?:и|ите)|пришл(?:и|ите))\s+([^\n]{8,180}))",
            re.IGNORECASE,
        ),
        "Обязательно в отклике: {0}",
    ),
    (
        re.compile(
            r"(?:напиш(?:и|ите)[,\s]+почему\s+(?:тебя|вас|вам|тебе)?\s*заинтересовал[аои]?\s+([^\n.!?]{4,120}))",
            re.IGNORECASE,
        ),
        "Написать, почему заинтересовала {0}",
    ),
    (
        re.compile(
            r"(?:что\s+(?:прислать|указать|написать)\s+в\s+отклике\s*[:—\-]?\s*([^\n]{5,160}))",
            re.IGNORECASE,
        ),
        "Что прислать в отклике: {0}",
    ),
)


def normalize_cover_letter_text(raw: Any) -> str:
    """Нормализует текст письма, гарантированно сохраняя разбивку на абзацы (\\n\\n) и списки."""
    if raw is None:
        return ""
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")
    # Если модель вернула двойное экранирование \\n вместо реальных переводов строк внутри JSON-строки
    if "\\n" in text and "\n" not in text:
        text = text.replace("\\n", "\n")
    lines = [re.sub(r"[ \t]+$", "", ln) for ln in text.split("\n")]
    cleaned = "\n".join(lines).strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = re.sub(r"\bAntigraded\b", "Antigravity", cleaned, flags=re.IGNORECASE)
    return cleaned


def detect_explicit_apply_checklist(description: str) -> list[str]:
    """Страховочный детерминированный детектор кодовых слов и условий отклика в тексте вакансии."""
    if not description:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for pat, fmt in _EXPLICIT_CHECKLIST_PATTERNS:
        for m in pat.finditer(description):
            snippet = re.sub(r"\s+", " ", (m.group(1) or "").strip(" :;,.«»\"'"))
            if len(snippet) < 2:
                continue
            item = fmt.format(snippet[:120])
            key = item.lower()
            if key not in seen:
                seen.add(key)
                found.append(item)
                if len(found) >= 5:
                    return found
    return found


class StandaloneLetterResponse(BaseModel):
    has_apply_checklist: bool = False
    application_requirements: list[str] = Field(default_factory=list)
    grounded_facts_used: list[str] = Field(default_factory=list)
    cover_letter: str = ""

    @field_validator("application_requirements", "grounded_facts_used", mode="before")
    @classmethod
    def normalize_lists(cls, v: Any) -> list[str]:
        return _clean_list(v, max_items=8)

    @field_validator("cover_letter", mode="before")
    @classmethod
    def normalize_letter(cls, v: Any) -> str:
        return normalize_cover_letter_text(v)

    @model_validator(mode="after")
    def sync_checklist_flag(self) -> StandaloneLetterResponse:
        if self.application_requirements:
            self.has_apply_checklist = True
        return self


class PrecheckEnrichResponse(BaseModel):
    """Единая схема объединённой Фазы 2: авто-предпроверка (риск-аудит) + рубрикатор + пробелы + честное письмо."""

    verdict: Literal["clean", "suspicious", "high_risk"] = "suspicious"
    verdict_label: str = ""
    tldr: str = ""
    has_apply_checklist: bool = False
    application_requirements: list[str] = Field(default_factory=list)
    must_have_gaps: list[str] = Field(default_factory=list)
    nice_to_have_gaps: list[str] = Field(default_factory=list)
    score_breakdown: dict[str, int] = Field(default_factory=dict)
    language_gap_penalty: int = 0
    non_target_role_penalty: int = 0
    employer_summary: str = ""
    employer_positives: list[str] = Field(default_factory=list)
    reality_check: str = ""
    red_flags: list[str] = Field(default_factory=list)
    honest_fit: list[str] = Field(default_factory=list)
    questions_for_hr: list[str] = Field(default_factory=list)
    ats_gaps: str = ""
    grounded_facts_used: list[str] = Field(default_factory=list)
    cover_letter: str = ""

    @model_validator(mode="before")
    @classmethod
    def accept_honest_cover_letter_alias(cls, data: Any) -> Any:
        if isinstance(data, dict):
            d = dict(data)
            if not d.get("cover_letter") and d.get("honest_cover_letter"):
                d["cover_letter"] = d.get("honest_cover_letter")
            return d
        return data

    @field_validator("verdict", mode="before")
    @classmethod
    def normalize_verdict(cls, v: Any) -> str:
        low = str(v or "").strip().lower().replace("-", "_").replace(" ", "_")
        if low in ("clean", "ok", "safe", "good"):
            return "clean"
        if low in ("high_risk", "danger", "scam", "risk", "high"):
            return "high_risk"
        return "suspicious"

    @field_validator("verdict_label", "tldr", "employer_summary", "reality_check", "ats_gaps", mode="before")
    @classmethod
    def normalize_strings(cls, v: Any) -> str:
        if v is None:
            return ""
        return str(v).strip()

    @field_validator("cover_letter", mode="before")
    @classmethod
    def normalize_cover_letter_field(cls, v: Any) -> str:
        return normalize_cover_letter_text(v)

    @field_validator(
        "application_requirements",
        "must_have_gaps",
        "nice_to_have_gaps",
        "employer_positives",
        "red_flags",
        "honest_fit",
        "questions_for_hr",
        "grounded_facts_used",
        mode="before",
    )
    @classmethod
    def normalize_lists(cls, v: Any) -> list[str]:
        return _clean_list(v, max_items=8)

    @field_validator("score_breakdown", mode="before")
    @classmethod
    def normalize_breakdown(cls, v: Any) -> dict[str, int]:
        return _clean_score_breakdown(v)

    @field_validator("language_gap_penalty", "non_target_role_penalty", mode="before")
    @classmethod
    def normalize_penalties(cls, v: Any) -> int:
        if v is None or v == "":
            return 0
        try:
            num = int(round(abs(float(v))))
        except (TypeError, ValueError):
            return 0
        return max(0, min(30, num))

    @model_validator(mode="after")
    def sync_checklist_flag(self) -> PrecheckEnrichResponse:
        if self.application_requirements:
            self.has_apply_checklist = True
        return self


class DeepAuditResponse(BaseModel):
    verdict: Literal["clean", "suspicious", "high_risk"] = "suspicious"
    verdict_label: str = ""
    tldr: str = ""
    has_apply_checklist: bool = False
    application_requirements: list[str] = Field(default_factory=list)
    must_have_gaps: list[str] = Field(default_factory=list)
    nice_to_have_gaps: list[str] = Field(default_factory=list)
    score_breakdown: dict[str, int] = Field(default_factory=dict)
    language_gap_penalty: int = 0
    non_target_role_penalty: int = 0
    employer_summary: str = ""
    employer_positives: list[str] = Field(default_factory=list)
    reality_check: str = ""
    red_flags: list[str] = Field(default_factory=list)
    honest_fit: list[str] = Field(default_factory=list)
    questions_for_hr: list[str] = Field(default_factory=list)
    grounded_facts_used: list[str] = Field(default_factory=list)
    honest_cover_letter: str = ""

    @model_validator(mode="before")
    @classmethod
    def accept_cover_letter_alias(cls, data: Any) -> Any:
        if isinstance(data, dict):
            d = dict(data)
            if not d.get("honest_cover_letter") and d.get("cover_letter"):
                d["honest_cover_letter"] = d.get("cover_letter")
            return d
        return data

    @field_validator("verdict", mode="before")
    @classmethod
    def normalize_verdict(cls, v: Any) -> str:
        low = str(v or "").strip().lower().replace("-", "_").replace(" ", "_")
        if low in ("clean", "ok", "safe", "good"):
            return "clean"
        if low in ("high_risk", "danger", "scam", "risk", "high"):
            return "high_risk"
        return "suspicious"

    @field_validator("verdict_label", "tldr", "employer_summary", "reality_check", mode="before")
    @classmethod
    def normalize_strings(cls, v: Any) -> str:
        if v is None:
            return ""
        return str(v).strip()

    @field_validator("honest_cover_letter", mode="before")
    @classmethod
    def normalize_honest_letter_field(cls, v: Any) -> str:
        return normalize_cover_letter_text(v)

    @field_validator(
        "application_requirements",
        "must_have_gaps",
        "nice_to_have_gaps",
        "employer_positives",
        "red_flags",
        "honest_fit",
        "questions_for_hr",
        "grounded_facts_used",
        mode="before",
    )
    @classmethod
    def normalize_lists(cls, v: Any) -> list[str]:
        return _clean_list(v, max_items=8)

    @field_validator("score_breakdown", mode="before")
    @classmethod
    def normalize_breakdown(cls, v: Any) -> dict[str, int]:
        return _clean_score_breakdown(v)

    @field_validator("language_gap_penalty", "non_target_role_penalty", mode="before")
    @classmethod
    def normalize_penalties(cls, v: Any) -> int:
        if v is None or v == "":
            return 0
        try:
            num = int(round(abs(float(v))))
        except (TypeError, ValueError):
            return 0
        return max(0, min(30, num))

    @model_validator(mode="after")
    def sync_checklist_flag(self) -> DeepAuditResponse:
        if self.application_requirements:
            self.has_apply_checklist = True
        return self


def _ensure_human_note_in_checklist(checklist: list[str], description_text: str) -> list[str]:
    """Гарантированно добавляет напоминание в чек-лист, если вакансия требует ответ «без ИИ» / от руки."""
    items = list(checklist or [])
    human_req = vacancy_requires_human_answer(description_text)
    if not human_req:
        return items
    low_blob = " ".join(items).lower()
    if "без ии" in low_blob or "от руки" in low_blob:
        return items
    items.append(f"Дописать от руки (требование «без ИИ»): {human_req}")
    return items


def build_deep_audit_dict(
    parsed: PrecheckEnrichResponse | DeepAuditResponse,
    *,
    model_tag: str = "",
    hydrated: bool = False,
    confirmed_skills: list[str] | None = None,
    manual_recheck: bool = False,
    description_text: str = "",
    employer_info: dict[str, Any] | None = None,
    profile: ProfileConfig | None = None,
    letter_warnings: list[str] | None = None,
    vacancy_title: str = "",
    vacancy_company: str = "",
    vacancy_location: str = "",
    vacancy_salary: str = "",
) -> dict[str, Any]:
    """Формирует единый JSON-словарь глубокого аудита для UI, БД, Telegram и экспорта брифа Gemini."""
    verdict = parsed.verdict
    verdict_label = parsed.verdict_label.strip() or VERDICT_DEFAULT_LABELS.get(verdict, "Есть сомнения")
    red_flags = list(parsed.red_flags)

    # Универсальные детерминированные предохранители v12 для аудита
    if description_text or vacancy_title:
        empty_spam = detect_empty_or_spam_vacancy(
            vacancy_title,
            description_text,
            salary=vacancy_salary,
            hydrated=bool(hydrated),
        )
        if empty_spam:
            if verdict != "high_risk":
                verdict = "suspicious"
                verdict_label = "Подозрительная"
            if not any(empty_spam.lower()[:35] in rf.lower() for rf in red_flags):
                red_flags.append(empty_spam)

        if profile is not None and bool(profile.search.remote_only):
            fake_rem = detect_fake_remote(
                vacancy_location,
                vacancy_title,
                description_text,
                remote_only=True,
            )
            if fake_rem:
                if verdict != "high_risk":
                    verdict = "suspicious"
                    verdict_label = "Подозрительная"
                if not any("фейковая удален" in rf.lower().replace("ё", "е") for rf in red_flags):
                    red_flags.append(fake_rem)

        fl_flags = detect_freelance_and_salary_clickbait(
            vacancy_title,
            vacancy_company,
            vacancy_salary,
            description_text,
            seeks_permanent=True,
        )
        for fl in fl_flags:
            if not any(fl.lower()[:35] in rf.lower() for rf in red_flags):
                red_flags.append(fl)
            if ("постоплат" in fl.lower() or "кликбейт" in fl.lower()) and verdict == "clean":
                verdict = "suspicious"
                verdict_label = "Есть сомнения"

    letter = sanitize_ai_style_markers(
        normalize_cover_letter_text(parsed.cover_letter)
        if isinstance(parsed, PrecheckEnrichResponse)
        else normalize_cover_letter_text(parsed.honest_cover_letter)
    )
    skills = confirmed_skills or (profile.facts.confirmed_skills if profile is not None else [])
    must_clean = clean_gap_list(list(parsed.must_have_gaps), skills)
    must_seen = {_norm_ats_text(x) for x in must_clean}
    nice_clean = [
        x for x in clean_gap_list(list(parsed.nice_to_have_gaps), skills) if _norm_ats_text(x) not in must_seen
    ]
    app_reqs = list(parsed.application_requirements)
    if not app_reqs and description_text:
        app_reqs = detect_explicit_apply_checklist(description_text)
    app_reqs = _ensure_human_note_in_checklist(app_reqs, description_text)
    has_cl = bool(parsed.has_apply_checklist) or bool(app_reqs)
    honest_fit_clean = [sanitize_user_scoring_text(x) for x in sanitize_honest_fit(list(parsed.honest_fit), profile) if x]
    red_flags_clean = [sanitize_user_scoring_text(rf) for rf in red_flags if str(rf or "").strip()]
    emp_pos_clean = [sanitize_user_scoring_text(ep) for ep in parsed.employer_positives if str(ep or "").strip()]
    out: dict[str, Any] = {
        "verdict": verdict,
        "verdict_label": verdict_label,
        "tldr": sanitize_user_scoring_text(parsed.tldr)[:220],
        "has_apply_checklist": has_cl,
        "application_requirements": app_reqs,
        "must_have_gaps": must_clean,
        "nice_to_have_gaps": nice_clean,
        "score_breakdown": dict(parsed.score_breakdown),
        "language_gap_penalty": int(getattr(parsed, "language_gap_penalty", 0) or 0),
        "non_target_role_penalty": int(getattr(parsed, "non_target_role_penalty", 0) or 0),
        "employer_summary": sanitize_user_scoring_text(parsed.employer_summary)[:1000],
        "employer_positives": emp_pos_clean,
        "reality_check": sanitize_user_scoring_text(parsed.reality_check)[:1200],
        "red_flags": red_flags_clean,
        "honest_fit": honest_fit_clean,
        "questions_for_hr": list(parsed.questions_for_hr),
        "grounded_facts_used": list(parsed.grounded_facts_used),
        "honest_cover_letter": letter[:3500],
        "letter_warnings": [str(w).strip()[:300] for w in (letter_warnings or []) if str(w or "").strip()],
        "hydrated": bool(hydrated),
        "manual_recheck": bool(manual_recheck),
        "llm_model": model_tag,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if employer_info:
        out["employer_info"] = employer_info
    return out


def _looks_legacy_truncated_description(desc: str) -> bool:
    """Определяет описания, обрезанные старым лимитом гидратации (~2800..3550 символов на полуслове)."""
    n = len(desc)
    if n < _HYDRATE_MIN_DESC_LEN:
        return True
    if 2750 <= n <= 3550 and desc[-1].isalnum():
        return True
    return False


def _maybe_hydrate_description(
    vacancy: dict[str, Any],
    profile: ProfileConfig,
    settings: RuntimeSettings | None = None,
    *,
    force_rehydrate: bool = False,
) -> tuple[str, bool]:
    """Догружает полный текст вакансии, если он короткий, был обрезан старым лимитом или запрошен принудительно."""
    current_desc = str(vacancy.get("description") or "").strip()
    url = str(vacancy.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return current_desc, False
    if not force_rehydrate and not _looks_legacy_truncated_description(current_desc):
        return current_desc, False

    raw_src = str(vacancy.get("source") or "").strip()
    src_key = raw_src.split(":", 1)[0] if raw_src else ""
    if not src_key:
        return current_desc, False

    ensure_builtin_sources_loaded()
    src = get_source(src_key)
    if src is None:
        return current_desc, False

    http_cfg = settings.config.http if settings is not None else HttpConfig()
    client = HttpClient(http_cfg)
    try:
        ctx = SourceContext(
            profile=profile,
            client=client,
            hh_access_token=settings.hh_access_token if settings is not None else "",
            currency_rates=settings.config.currency_rates if settings is not None else {},
        )
        vac_obj = Vacancy(
            source=raw_src,
            external_id=str(vacancy.get("external_id") or ""),
            title=str(vacancy.get("title") or ""),
            company=str(vacancy.get("company") or "Не указана"),
            url=url,
            salary=str(vacancy.get("salary") or "Не указана"),
            location=str(vacancy.get("location") or "Не указан"),
            published_at=str(vacancy.get("published_at") or ""),
            description=current_desc,
            contacts=str(vacancy.get("contacts") or ""),
            hydrated=False,
        )
        updated = src.hydrate(vac_obj, ctx)
        new_desc = str(updated.description or "").strip()
        if len(new_desc) > len(current_desc):
            return new_desc, True
    except Exception as exc:
        logger.debug("Deep-audit hydrate fallback для %s: %s", url, exc)
    finally:
        client.close()

    return current_desc, False


def _collect_employer_dossier(
    vacancy: dict[str, Any],
    description: str,
    settings: RuntimeSettings | None = None,
    *,
    allow_network: bool = True,
) -> dict[str, Any]:
    """Собирает проверенные факты о компании-работодателе (HH API employers, домены, ИТ-аккредитация)."""
    company = str(vacancy.get("company") or "").strip()
    url = str(vacancy.get("url") or "").strip()
    raw_src = str(vacancy.get("source") or "").strip().lower()
    dossier: dict[str, Any] = {}
    if company and company.lower() not in ("не указана", "не указано"):
        dossier["name"] = company

    # Извлекаем внешние корпоративные ссылки из описания (кроме агрегаторов вакансий)
    ext_domains: list[str] = []
    for m in re.finditer(r"https?://([a-zA-Z0-9.-]+\.[a-zA-Z]{2,10})", description or ""):
        dom = m.group(1).lower().removeprefix("www.")
        if any(
            skip in dom
            for skip in ("hh.ru", "hh.kz", "zarplata.ru", "habr.com", "t.me", "telegram.", "geekjob.ru", "getmatch.ru", "docs.google.com", "forms.")
        ):
            continue
        if dom not in ext_domains:
            ext_domains.append(dom)
    if ext_domains:
        dossier["mentioned_domains"] = ext_domains[:4]

    if not allow_network:
        return dossier

    # Публичный пробив карточки работодателя на HeadHunter / Zarplata / hh.kz
    hh_vid = ""
    ext_id = str(vacancy.get("external_id") or "").strip()
    if raw_src in ("hh", "hh_kz", "zarplata") and ext_id.isdigit():
        hh_vid = ext_id
    else:
        m_hh = re.search(r"(?:hh\.ru|hh\.kz|zarplata\.ru)/vacancy/(\d+)", url, re.IGNORECASE)
        if m_hh:
            hh_vid = m_hh.group(1)

    if hh_vid:
        host = "hh.kz" if ("hh.kz" in url.lower() or raw_src == "hh_kz") else ("zarplata.ru" if "zarplata.ru" in url.lower() or raw_src == "zarplata" else "hh.ru")
        http_cfg = HttpConfig(timeout_sec=6, max_workers=2, per_host_delay_sec=0.05)
        if settings is not None and settings.config.http.proxy:
            http_cfg.proxy = settings.config.http.proxy
        client = HttpClient(http_cfg)
        try:
            headers = {"Authorization": f"Bearer {settings.hh_access_token}"} if (settings and settings.hh_access_token) else {}
            v_resp = client.get(f"https://api.hh.ru/vacancies/{hh_vid}", params={"host": host}, headers=headers)
            if v_resp.ok:
                v_data = v_resp.json()
                emp = v_data.get("employer") or {}
                if isinstance(emp, dict):
                    if emp.get("name"):
                        dossier["name"] = str(emp["name"]).strip()
                    if isinstance(emp.get("trusted"), bool):
                        dossier["trusted"] = emp["trusted"]
                    if isinstance(emp.get("accredited_it_employer"), bool):
                        dossier["accredited_it"] = emp["accredited_it_employer"]
                    if emp.get("alternate_url"):
                        dossier["employer_url"] = str(emp["alternate_url"]).strip()
                    emp_id = str(emp.get("id") or "").strip()
                    if emp_id.isdigit():
                        e_resp = client.get(f"https://api.hh.ru/employers/{emp_id}", params={"host": host}, headers=headers)
                        if e_resp.ok:
                            e_data = e_resp.json()
                            if e_data.get("site_url"):
                                dossier["site_url"] = str(e_data["site_url"]).strip()
                            if isinstance(e_data.get("open_vacancies"), int):
                                dossier["open_vacancies"] = e_data["open_vacancies"]
                            if isinstance(e_data.get("trusted"), bool):
                                dossier["trusted"] = e_data["trusted"]
                            if isinstance(e_data.get("accredited_it_employer"), bool):
                                dossier["accredited_it"] = e_data["accredited_it_employer"]
                            area_name = (e_data.get("area") or {}).get("name")
                            if area_name:
                                dossier["area"] = str(area_name).strip()
                            inds = [str(x.get("name")).strip() for x in (e_data.get("industries") or []) if isinstance(x, dict) and x.get("name")]
                            if inds:
                                dossier["industries"] = inds[:4]
                            emp_desc = clean_html(str(e_data.get("description") or ""), max_len=1000)
                            if emp_desc:
                                dossier["company_description"] = emp_desc
        except Exception as exc:
            logger.debug("Не удалось получить досье работодателя HH (%s): %s", hh_vid, exc)
        finally:
            client.close()

    return dossier


def _format_employer_dossier_for_prompt(dossier: dict[str, Any]) -> str:
    if not dossier:
        return "ДОСЬЕ РАБОТОДАТЕЛЯ: внешних карточек не найдено — оцени прозрачность работодателя по названию, площадке, контактам и тексту вакансии."
    lines = ["ДОСЬЕ РАБОТОДАТЕЛЯ (проверенные данные площадки и карточки компании):"]
    if dossier.get("name"):
        lines.append(f"- Название: {dossier['name']}")
    if "trusted" in dossier:
        lines.append(f"- Верификация на площадке (trusted): {'Да (проверенный работодатель)' if dossier['trusted'] else 'Нет отметки проверки'}")
    if "accredited_it" in dossier:
        lines.append(f"- ИТ-аккредитация: {'Да' if dossier['accredited_it'] else 'Нет отметки'}")
    if dossier.get("site_url"):
        lines.append(f"- Официальный сайт компании: {dossier['site_url']}")
    if dossier.get("employer_url"):
        lines.append(f"- Профиль на площадке: {dossier['employer_url']}")
    if "open_vacancies" in dossier:
        lines.append(f"- Активных открытых вакансий: {dossier['open_vacancies']}")
    if dossier.get("area"):
        lines.append(f"- Локация компании: {dossier['area']}")
    if dossier.get("industries"):
        lines.append(f"- Сфера деятельности: {', '.join(dossier['industries'])}")
    if dossier.get("mentioned_domains"):
        lines.append(f"- Домены из текста вакансии: {', '.join(dossier['mentioned_domains'])}")
    if dossier.get("company_description"):
        lines.append(f"- Описание самой компании:\n{dossier['company_description']}")
    return "\n".join(lines)


def audit_vacancy(
    vacancy: dict[str, Any],
    profile: ProfileConfig,
    router: LLMRouter,
    *,
    settings: RuntimeSettings | None = None,
    learning_rules: list[dict[str, Any]] | None = None,
    letter_examples: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Выполняет глубокую проверку работодателя и вакансии и возвращает структурированный словарь результата."""
    if not router.is_available:
        raise RuntimeError("Нет настроенного LLM-провайдера для глубокой проверки работодателя и вакансии.")

    allow_net = bool(getattr(router, "_allow_create_sibling", False) and settings is not None)
    full_description, was_hydrated = _maybe_hydrate_description(
        vacancy,
        profile,
        settings=settings,
    )
    employer_dossier = _collect_employer_dossier(
        vacancy,
        full_description,
        settings=settings,
        allow_network=allow_net,
    )

    pb = PromptBuilder(
        profile,
        learning_rules=learning_rules,
        letter_examples=letter_examples,
    )
    base_sys = pb.build_precheck_enrich_system_prompt(
        cover_letter_key="honest_cover_letter",
        include_ats_gaps=True,
    )
    deep_employer_addon = (
        "\n\nДОПОЛНИТЕЛЬНО ДЛЯ ГЛУБОКОЙ ПРОВЕРКИ РАБОТОДАТЕЛЯ И ВАКАНСИИ:\n"
        "Помимо базовых ключей JSON, обязательно заполни ещё два поля в корне JSON-объекта:\n"
        '  "employer_summary": "2-3 конкретных предложения о САМОМ РАБОТОДАТЕЛЕ: чем реально занимается компания (продукт, внутренний ИТ-отдел, студия, аутсорс или кадровое агентство), насколько прозрачен бизнес, сайт/верификация и репутационные маркеры",\n'
        '  "employer_positives": ["2-4 реальных плюса компании, продукта и условий вакансии (или [] если плюсов нет)"]\n'
        "Будь объективен: не придумывай отзывы, которых не знаешь достоверно; опирайся на досье работодателя, прозрачность описания, условия найма и здравый смысл."
    )
    system_prompt = base_sys + deep_employer_addon

    user_parts = [
        pb._format_profile_block(for_phase2_letter=True),
    ]
    golden_block = pb.format_golden_letters_block(vacancy, top_k=2)
    if golden_block:
        user_parts.append(golden_block)
    user_parts.extend([
        _format_employer_dossier_for_prompt(employer_dossier),
        "КАРТОЧКА ВАКАНСИИ:\n"
        f"Название: {vacancy.get('title') or 'Без названия'}\n"
        f"Компания: {vacancy.get('company') or 'Не указана'}\n"
        f"Зарплата: {vacancy.get('salary') or 'Не указана'}\n"
        f"Формат / локация: {vacancy.get('location') or 'Не указан'}\n"
        f"Площадка: {vacancy.get('source') or '—'}\n"
        f"URL: {vacancy.get('url') or '—'}\n"
        f"Первичная AI-выжимка: {vacancy.get('summary') or '—'}\n"
        f"Первичные красные флаги: {vacancy.get('red_flags') or 'нет'}\n\n"
        "ПОЛНОЕ ОПИСАНИЕ ВАКАНСИИ (обязательно проверь требования к отклику до самого конца текста!):\n"
        f"{format_description_for_phase2(full_description)}",
    ])
    user_prompt = "\n\n".join(user_parts)

    phase2_router = router.for_phase2() if hasattr(router, "for_phase2") else router
    parsed, meta = phase2_router.complete_structured(system_prompt, user_prompt, PrecheckEnrichResponse)
    model_tag = f"{meta.provider}:{meta.model}"

    # Пост-валидация и при необходимости проход «Редактор-чистильщик» для письма в аудите
    guard_res = refine_cover_letter_with_editor(
        parsed.cover_letter,
        vacancy_title=str(vacancy.get("title") or ""),
        vacancy_company=str(vacancy.get("company") or ""),
        vacancy_description=full_description,
        profile=profile,
        router=phase2_router,
        initial_model=model_tag,
        max_passes=2,
        apply_checklist=list(parsed.application_requirements),
        learning_rules=learning_rules,
    )
    parsed.cover_letter = guard_res.cover_letter

    public_emp_info = {
        k: v
        for k, v in employer_dossier.items()
        if k in ("name", "trusted", "accredited_it", "site_url", "employer_url", "open_vacancies", "area", "industries", "mentioned_domains")
    }
    result = build_deep_audit_dict(
        parsed,
        model_tag=guard_res.llm_model or model_tag,
        hydrated=was_hydrated,
        confirmed_skills=profile.facts.confirmed_skills,
        manual_recheck=True,
        description_text=full_description,
        employer_info=public_emp_info or None,
        profile=profile,
        letter_warnings=list(guard_res.letter_warnings),
        vacancy_title=str(vacancy.get("title") or ""),
        vacancy_company=str(vacancy.get("company") or ""),
        vacancy_location=str(vacancy.get("location") or ""),
        vacancy_salary=str(vacancy.get("salary") or ""),
    )
    result["cover_letter_model"] = guard_res.llm_model or model_tag
    result["editor_passes"] = guard_res.editor_passes
    result["violations_caught"] = len(guard_res.initial_violations)
    result["remaining_violations"] = list(guard_res.remaining_violations)
    result["letter_warnings"] = list(guard_res.letter_warnings)
    if was_hydrated:
        result["_hydrated_description"] = full_description
    return result


def generate_cover_letter_for_vacancy(
    vacancy: dict[str, Any],
    profile: ProfileConfig,
    router: LLMRouter,
    *,
    settings: RuntimeSettings | None = None,
    style_hint: str = "",
    learning_rules: list[dict[str, Any]] | None = None,
    letter_examples: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Генерирует или перегенерирует честное письмо с проверкой чек-листа, стоп-фильтром, пост-валидатором и проходом редактора."""
    if not router.is_available:
        raise RuntimeError("Нет настроенного LLM-провайдера для генерации сопроводительного письма.")

    full_description, was_hydrated = _maybe_hydrate_description(vacancy, profile, settings=settings)
    pb = PromptBuilder(
        profile,
        learning_rules=learning_rules,
        letter_examples=letter_examples,
    )
    system_prompt = pb.build_standalone_letter_system_prompt(style_hint=style_hint)
    user_prompt = pb.build_standalone_letter_user_prompt(vacancy, full_description)

    phase2_router = router.for_phase2() if hasattr(router, "for_phase2") else router
    parsed, meta = phase2_router.complete_structured(
        system_prompt,
        user_prompt,
        StandaloneLetterResponse,
    )
    initial_model = f"{meta.provider}:{meta.model}"

    checklist = list(parsed.application_requirements)
    if not checklist and full_description:
        checklist = detect_explicit_apply_checklist(full_description)
    checklist = _ensure_human_note_in_checklist(checklist, full_description)

    guard_res = refine_cover_letter_with_editor(
        parsed.cover_letter,
        vacancy_title=str(vacancy.get("title") or ""),
        vacancy_company=str(vacancy.get("company") or ""),
        vacancy_description=full_description,
        profile=profile,
        router=phase2_router,
        initial_model=initial_model,
        max_passes=2,
        apply_checklist=checklist,
        learning_rules=learning_rules,
    )

    has_cl = bool(parsed.has_apply_checklist) or bool(checklist)
    return {
        "cover_letter": normalize_cover_letter_text(guard_res.cover_letter)[:3500],
        "has_apply_checklist": has_cl,
        "apply_checklist": checklist,
        "letter_warnings": list(guard_res.letter_warnings),
        "llm_model": guard_res.llm_model or initial_model,
        "initial_model": initial_model,
        "editor_passes": guard_res.editor_passes,
        "violations_caught": len(guard_res.initial_violations),
        "initial_violations": list(guard_res.initial_violations),
        "remaining_violations": list(guard_res.remaining_violations),
        "hydrated_description": full_description if was_hydrated else None,
    }


class FollowupResponse(BaseModel):
    followup_text: str = ""

    @model_validator(mode="before")
    @classmethod
    def accept_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            d = dict(data)
            if not d.get("followup_text"):
                d["followup_text"] = d.get("followup") or d.get("message") or d.get("text") or ""
            return d
        return data

    @field_validator("followup_text", mode="before")
    @classmethod
    def clean_followup(cls, v: Any) -> str:
        return normalize_cover_letter_text(v)


def generate_followup_for_vacancy(
    vacancy: dict[str, Any],
    profile: ProfileConfig,
    router: LLMRouter,
) -> dict[str, Any]:
    """Генерирует короткое вежливое напоминание HR (2-3 предложения) без длинных тире с прогоном через letter_guard."""
    if not router.is_available:
        raise RuntimeError("Нет настроенного LLM-провайдера для генерации напоминания HR.")

    pb = PromptBuilder(profile)
    system_prompt, user_prompt = pb.build_followup_prompts(vacancy)
    phase2_router = router.for_phase2() if hasattr(router, "for_phase2") else router
    parsed, meta = phase2_router.complete_structured(system_prompt, user_prompt, FollowupResponse)
    model_tag = f"{meta.provider}:{meta.model}"

    raw_text = normalize_cover_letter_text(parsed.followup_text)
    if not raw_text:
        raise RuntimeError("Модель вернула пустой текст напоминания.")

    validated_text, warnings = validate_and_fix_cover_letter(
        raw_text,
        profile=profile,
        vacancy_description=str(vacancy.get("description") or ""),
        apply_checklist=[],
    )
    clean_text = sanitize_ai_style_markers(validated_text)[:1200]
    return {
        "followup_text": clean_text,
        "llm_model": model_tag,
        "warnings": warnings,
    }
