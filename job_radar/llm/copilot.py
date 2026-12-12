"""AI Career Copilot: перезапись писем, подготовка к собеседованию и импорт резюме в YAML-профиль."""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from job_radar.config_schema import FilterConfig, ProfileConfig, ScoringConfig, SourcesConfig
from job_radar.llm.router import LLMRouter

logger = logging.getLogger(__name__)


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
    must_have: list[str] = Field(default_factory=list)
    nice_to_have: list[str] = Field(default_factory=list)
    deal_breakers: list[str] = Field(default_factory=list)
    queries: list[str] = Field(default_factory=list)
    tg_keywords: list[str] = Field(default_factory=list)
    stop_words_title: list[str] = Field(default_factory=list)
    min_salary: int | None = None
    salary_currency: str = "RUB"
    remote_only: bool = True


def extract_resume_bytes(filename: str, data: bytes) -> str:
    """Извлекает текст резюме из .pdf, .md или .txt."""
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        pages = [(p.extract_text() or "").strip() for p in reader.pages]
        text = "\n\n".join(p for p in pages if p)
        if not text.strip():
            raise ValueError("Не удалось извлечь текст из PDF (возможно, это скан без текстового слоя).")
        return text.strip()
    if ext in (".md", ".txt", ".yaml", ".yml", ""):
        for enc in ("utf-8", "utf-8-sig", "cp1251"):
            try:
                return data.decode(enc).strip()
            except UnicodeDecodeError:
                continue
        raise ValueError("Не удалось декодировать текстовый файл резюме.")
    raise ValueError(f"Неподдерживаемый формат резюме '{ext}'. Поддерживаются: .pdf, .md, .txt.")


def extract_resume_file(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(f"Файл резюме не найден: {path}")
    return extract_resume_bytes(path.name, path.read_bytes())


def rewrite_cover_letter(
    router: LLMRouter,
    profile: ProfileConfig,
    vacancy: dict[str, Any],
    style_hint: str = "короче, конкретнее и увереннее, 3 предложения",
) -> str:
    """Генерирует альтернативный вариант сопроводительного письма под выбранный тон."""
    if not router.is_available:
        raise RuntimeError("Нет настроенного LLM-провайдера для перезаписи письма.")

    lang_hint = "на русском языке" if profile.language == "ru" else "in English"
    if "english" in style_hint.lower() or " en" in f" {style_hint.lower()}":
        lang_hint = "in English"

    system_prompt = (
        "Ты — карьерный копирайтер. Перепиши сопроводительное письмо к вакансии от первого лица.\n"
        f"Язык ответа: {lang_hint}.\n"
        f"Требуемый стиль: {style_hint}.\n"
        "Опирайся только на факты из профиля кандидата, избегай штампов и канцелярита.\n"
        'Верни СТРОГО JSON: {"cover_letter": "..."}'
    )
    user_prompt = (
        f"ПРОФИЛЬ:\n{profile.bio}\n"
        f"Плюсы профиля: {', '.join(profile.must_have)}\n\n"
        f"ВАКАНСИЯ: {vacancy.get('title')} ({vacancy.get('company')})\n"
        f"Выжимка: {vacancy.get('summary')}\n"
        f"Описание:\n{str(vacancy.get('description') or '')[:2000]}\n\n"
        f"ТЕКУЩИЙ ЧЕРНОВИК:\n{vacancy.get('cover_letter') or 'отсутствует'}"
    )
    parsed, _ = router.complete_structured(system_prompt, user_prompt, RewriteLetterResponse)
    return parsed.cover_letter.strip()[:1200]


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


def generate_profile_from_resume(
    router: LLMRouter,
    resume_text: str,
    *,
    language: str = "ru",
) -> tuple[ProfileConfig, str]:
    """Анализирует текст резюме и возвращает валидный ProfileConfig + готовый YAML."""
    if not router.is_available:
        raise RuntimeError("Нет настроенного LLM-провайдера для анализа резюме.")
    cleaned = resume_text.strip()
    if len(cleaned) < 50:
        raise ValueError("Текст резюме слишком короткий для построения профиля.")

    lang_hint = "на русском языке" if language == "ru" else "in English"
    system_prompt = (
        "Ты — карьерный архитектор. По тексту резюме кандидата создай точный профиль поиска вакансий.\n"
        f"Пиши описания {lang_hint}. Верни СТРОГО JSON:\n"
        "{\n"
        '  "id": "короткий_латинский_slug_профиля",\n'
        '  "name": "Читаемое название трека (например: Python Backend / AI)",\n'
        '  "language": "ru или en",\n'
        '  "bio": "сжатое структурированное описание опыта, стека и достижений (5-8 строк)",\n'
        '  "must_have": ["3-5 ключевых требований к целевой роли"],\n'
        '  "nice_to_have": ["3-5 желательных плюсов"],\n'
        '  "deal_breakers": ["3-5 жёстких стоп-факторов, не подходящих по стеку/грейду"],\n'
        '  "queries": ["5-10 точных поисковых запросов для сайтов вакансий"],\n'
        '  "tg_keywords": ["10-18 коротких ключевых слов/корней в нижнем регистре для Telegram-каналов"],\n'
        '  "stop_words_title": ["10-15 стоп-слов для заголовков (чужие стеки/грейды)"],\n'
        '  "min_salary": число_или_null,\n'
        '  "salary_currency": "RUB | KZT | USD | EUR",\n'
        '  "remote_only": true_или_false\n'
        "}"
    )
    user_prompt = f"ТЕКСТ РЕЗЮМЕ:\n{cleaned[:8000]}"
    draft, _ = router.complete_structured(system_prompt, user_prompt, GeneratedProfileDraft)

    lang_val = "en" if draft.language.lower().startswith("en") else "ru"
    profile = ProfileConfig(
        id=draft.id or "imported_profile",
        name=draft.name or "Imported Profile",
        enabled=True,
        language=lang_val,  # type: ignore[arg-type]
        bio=draft.bio,
        must_have=draft.must_have,
        nice_to_have=draft.nice_to_have,
        deal_breakers=draft.deal_breakers,
        search=FilterConfig(
            queries=draft.queries or ["Developer"],
            tg_keywords=draft.tg_keywords,
            stop_words_title=draft.stop_words_title,
            min_salary=draft.min_salary,
            salary_currency=(draft.salary_currency or "RUB").upper(),
            remote_only=draft.remote_only,
        ),
        scoring=ScoringConfig(),
        sources=SourcesConfig(),
    )
    yaml_text = yaml.safe_dump(
        profile.model_dump(mode="json"),
        allow_unicode=True,
        sort_keys=False,
        width=110,
    )
    return profile, yaml_text
