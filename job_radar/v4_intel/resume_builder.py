"""Конструктор структурированного резюме с нуля по 5-полевой анкете (LLM + детерминированный fallback)."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

from job_radar.v4_intel.resume_tailor import (
    _extract_audit_skills_from_text,
    _extract_company_markers,
    _extract_numbers_set,
    call_router_structured,
    contains_deception_advice,
    sanitize_dashes,
    sanitize_dashes_deep,
)

_FEMALE_VERB_RE = re.compile(
    r"(?<![а-яё])(?:"
    r"работала|переводила|вела|занималась|настраивала|разрабатывала|сопровождала|"
    r"управляла|окончила|закончила|создала|создавала|проводила|писала|готовила|"
    r"участвовала|помогала|организовала|организовывала|автоматизировала|"
    r"проверяла|анализировала|контролировала|оформляла|согласовывала|отвечала|"
    r"выполняла|поддерживала|запускала|координировала|обучала|собирала|делала"
    r")(?![а-яё])",
    re.IGNORECASE,
)

_MALE_VERB_RE = re.compile(
    r"(?<![а-яё])(?:"
    r"работал|переводил|вел|вёл|занимался|настраивал|разрабатывал|сопровождал|"
    r"управлял|окончил|закончил|создал|создавал|проводил|писал|готовил|"
    r"участвовал|помогал|организовал|организовывал|автоматизировал|"
    r"проверял|анализировал|контролировал|оформлял|согласовывал|отвечал|"
    r"выполнял|поддерживал|запускал|координировал|обучал|собирал|делал"
    r")(?![а-яё])",
    re.IGNORECASE,
)


class _BuiltResumeSchema(BaseModel):
    resume_text: str = ""
    suggested_skills: list[str] = Field(default_factory=list)

    @field_validator("resume_text", mode="before")
    @classmethod
    def _coerce_text(cls, v: Any) -> str:
        return str(v or "").strip()

    @field_validator("suggested_skills", mode="before")
    @classmethod
    def _coerce_skills(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x or "").strip()]
        if isinstance(v, str):
            return [x.strip(" -•*\t") for x in re.split(r"[,;\n]+", v) if x.strip(" -•*\t")]
        return []


def _normalize_target_language(raw: str) -> str:
    low = str(raw or "ru").strip().lower()
    if low.startswith(("en", "англ")):
        return "en"
    return "ru"


def _resolve_gender_mode(gender_mode: str, *source_texts: str) -> str:
    """Нормализует режим рода (`male` | `female` | `neutral`), при `auto` определяет по тексту анкеты."""
    low = str(gender_mode or "auto").strip().lower()
    if low in ("female", "f", "woman", "жен", "женский", "ж"):
        return "female"
    if low in ("male", "m", "man", "муж", "мужской", "м"):
        return "male"
    if low in ("neutral", "n", "none", "нейтральный", "нейтр", "без рода"):
        return "neutral"

    corpus = "\n".join(t for t in source_texts if t)
    f_hits = len(_FEMALE_VERB_RE.findall(corpus))
    m_hits = len(_MALE_VERB_RE.findall(corpus))
    if f_hits > m_hits:
        return "female"
    if m_hits > f_hits:
        return "male"
    return "neutral"


def _parse_skills_list(skills_text: str, experience_notes: str = "", target_role: str = "") -> list[str]:
    """Разбирает пользовательские навыки и аккуратно извлекает канонические навыки из заметок."""
    out: list[str] = []
    seen_low: set[str] = set()

    def _add(item: str) -> None:
        clean = sanitize_dashes(item).strip(" -•*\t.;,")
        if not clean or len(clean) < 2 or len(clean) > 60:
            return
        low = clean.lower().replace("ё", "е")
        if low not in seen_low:
            seen_low.add(low)
            out.append(clean)

    for chunk in re.split(r"[,;\n/|]+", skills_text or ""):
        _add(chunk)

    # Извлекаем подтверждённые навыки, явно упомянутые в тексте опыта или целевой должности
    for sk in sorted(_extract_audit_skills_from_text(f"{target_role}\n{experience_notes}")):
        _add(sk)

    return out[:18]


def _parse_bullet_entries(raw_text: str) -> list[str]:
    """Разбивает заметки пользователя на аккуратные пункты без выдумки фактов."""
    cleaned = sanitize_dashes(raw_text)
    if not cleaned:
        return []

    raw_lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    items: list[str] = []
    if len(raw_lines) >= 2:
        for ln in raw_lines:
            item = re.sub(r"^\s*(?:[-*•]|(?:\d+[.)]))\s*", "", ln).strip()
            if item:
                items.append(item[0].upper() + item[1:] if item[0].islower() else item)
        return items

    # Один сплошной блок текста - режем по предложениям или точкам с запятой
    single = raw_lines[0]
    parts = [p.strip(" ;.") for p in re.split(r"(?<=[.!?])\s+|;\s+", single) if p.strip(" ;.")]
    for p in parts:
        item = re.sub(r"^\s*(?:[-*•]|(?:\d+[.)]))\s*", "", p).strip()
        if item:
            items.append(item[0].upper() + item[1:] if item[0].islower() else item)
    return items or [single]


def _parse_languages_lines(languages_text: str, target_lang: str) -> list[str]:
    """Форматирует блок языков из свободного текста пользователя."""
    cleaned = sanitize_dashes(languages_text)
    if not cleaned:
        return (
            ["[specify: languages and proficiency levels]"]
            if target_lang == "en"
            else ["[уточнить: языки и реальный уровень владения]"]
        )

    parts: list[str] = []
    for raw in re.split(r"[\n;]+", cleaned):
        ln = re.sub(r"^\s*[-*•]\s*", "", raw).strip(" ,.")
        if not ln:
            continue
        # Если в одной строке перечислено несколько языков через запятую с уровнями - разделяем аккуратно
        if "," in ln and ln.count(",") >= 1 and ":" not in ln and len(ln) <= 120:
            sub = [s.strip(" ,.") for s in ln.split(",") if s.strip(" ,.")]
            if all(len(s) >= 4 for s in sub):
                for s in sub:
                    parts.append(s[0].upper() + s[1:] if s[0].islower() else s)
                continue
        parts.append(ln[0].upper() + ln[1:] if ln[0].islower() else ln)
    return parts


def _build_deterministic_resume(
    *,
    target_role: str,
    experience_notes: str,
    skills_text: str,
    languages_text: str,
    education_text: str,
    resolved_gender: str,
    target_language: str,
) -> tuple[str, list[str]]:
    """Детерминированный шаблон-fallback сборки чистого резюме без LLM и без выдумки."""
    role_clean = sanitize_dashes(target_role).strip()
    if not role_clean:
        role_clean = "Target Specialist" if target_language == "en" else "Специалист (уточнить должность)"

    skills = _parse_skills_list(skills_text, experience_notes, role_clean)
    exp_bullets = _parse_bullet_entries(experience_notes)
    lang_bullets = _parse_languages_lines(languages_text, target_language)
    edu_bullets = _parse_bullet_entries(education_text)

    if target_language == "en":
        top_skills_str = ", ".join(skills[:5])
        summary_parts: list[str] = [f"Candidate targeting the {role_clean} role."]
        if top_skills_str:
            summary_parts.append(f"Core practical stack and strengths: {top_skills_str}.")
        if exp_bullets:
            summary_parts.append(f"Hands-on focus: {exp_bullets[0].rstrip('.')}.")
        summary_text = " ".join(summary_parts)

        skills_block = (
            ", ".join(skills) if skills else "[specify: key professional tools and skills]"
        )
        exp_block = (
            "\n".join(f"- {b}" for b in exp_bullets)
            if exp_bullets
            else "- [specify: key responsibilities, completed tasks, and practical outcomes]"
        )
        lang_block = "\n".join(f"- {b}" for b in lang_bullets)
        edu_block = (
            "\n".join(f"- {b}" for b in edu_bullets)
            if edu_bullets
            else "- [specify: institution, degree, and graduation year]"
        )

        sections = [
            f"Target Role\n{role_clean}",
            f"Summary\n{summary_text}",
            f"Key Skills\n{skills_block}",
            f"Experience and Achievements\n{exp_block}",
            f"Languages\n{lang_block}",
            f"Education\n{edu_block}",
        ]
        return sanitize_dashes("\n\n".join(sections)), skills[:12]

    # Русскоязычная сборка с аккуратным учётом рода и без канцелярской воды
    top_skills_str = ", ".join(skills[:5])
    if resolved_gender == "female":
        readiness = "Готова к предметным задачам с понятной зоной ответственности и прозрачным результатом."
    elif resolved_gender == "male":
        readiness = "Готов к предметным задачам с понятной зоной ответственности и прозрачным результатом."
    else:
        readiness = "Фокус на предметных задачах, аккуратной работе и понятном практическом результате."

    summary_lines: list[str] = [f"Специализация: {role_clean}."]
    if top_skills_str:
        summary_lines.append(f"Ключевые инструменты и направления: {top_skills_str}.")
    summary_lines.append(readiness)
    summary_text = " ".join(summary_lines)

    skills_block = (
        ", ".join(skills) if skills else "[уточнить: ключевые рабочие инструменты и навыки]"
    )
    exp_block = (
        "\n".join(f"- {b}" for b in exp_bullets)
        if exp_bullets
        else "- [уточнить: реальные рабочие задачи, проекты и достигнутые результаты]"
    )
    lang_block = "\n".join(f"- {b}" for b in lang_bullets)
    edu_block = (
        "\n".join(f"- {b}" for b in edu_bullets)
        if edu_bullets
        else "- [уточнить: учебное заведение, специальность и год окончания]"
    )

    sections = [
        f"Желаемая должность\n{role_clean}",
        f"Кратко о себе\n{summary_text}",
        f"Ключевые навыки\n{skills_block}",
        f"Опыт и достижения\n{exp_block}",
        f"Языки\n{lang_block}",
        f"Образование\n{edu_block}",
    ]
    return sanitize_dashes("\n\n".join(sections)), skills[:12]


def _validate_llm_built_resume(
    resume_text: str,
    *,
    source_blob: str,
    target_language: str,
) -> bool:
    """Проверяет сгенерированное LLM резюме на язык, полноту и отсутствие выдуманных цифр/компаний."""
    clean = sanitize_dashes(resume_text)
    if len(clean) < 80:
        return False
    if contains_deception_advice(clean):
        return False

    # Запрещаем выдуманные цифры/проценты/стаж, которых не было в анкете
    allowed_nums = _extract_numbers_set(source_blob)
    generated_nums = _extract_numbers_set(clean)
    if generated_nums - allowed_nums:
        return False

    # Запрещаем выдуманные компании/бренды
    allowed_companies = _extract_company_markers(source_blob)
    generated_companies = _extract_company_markers(clean)
    if generated_companies - allowed_companies:
        return False

    # Проверяем соответствие целевому языку (ru / en)
    cyr_cnt = sum(1 for ch in clean if "а" <= ch.lower() <= "я" or ch.lower() == "ё")
    lat_cnt = sum(1 for ch in clean if "a" <= ch.lower() <= "z")
    alpha_total = cyr_cnt + lat_cnt
    if alpha_total < 40:
        return False
    if target_language == "en" and (lat_cnt / alpha_total) < 0.65:
        return False
    if target_language == "ru" and (cyr_cnt / alpha_total) < 0.40:
        return False

    return True


def build_resume_from_scratch(
    target_role: str,
    experience_notes: str,
    skills_text: str,
    languages_text: str,
    education_text: str,
    gender_mode: str = "auto",
    target_language: str = "ru",
    llm_router: Any = None,
) -> dict[str, Any]:
    """Собирает структурированное, человеческое резюме с нуля по 5-полевой анкете.

    Поддерживает LLM (через существующий роутер проекта) и чистый детерминированный шаблон-fallback.
    Возвращает `{ok: True, resume_text, suggested_skills}`.
    """
    lang = _normalize_target_language(target_language)
    resolved_gender = _resolve_gender_mode(gender_mode, experience_notes, education_text, target_role)

    fallback_text, fallback_skills = _build_deterministic_resume(
        target_role=target_role,
        experience_notes=experience_notes,
        skills_text=skills_text,
        languages_text=languages_text,
        education_text=education_text,
        resolved_gender=resolved_gender,
        target_language=lang,
    )

    source_blob = "\n".join(
        [
            str(target_role or ""),
            str(experience_notes or ""),
            str(skills_text or ""),
            str(languages_text or ""),
            str(education_text or ""),
        ]
    )

    if llm_router is not None:
        if lang == "en":
            gender_hint = "Use neutral professional English resume phrasing (action verbs, no gender assumptions)."
            sections_hint = (
                "Target Role, Summary, Key Skills, Experience and Achievements, Languages, Education"
            )
            system_prompt = (
                "You are a concise, honest resume editor. Build a clean, human-sounding resume in English "
                "strictly from the 5 questionnaire fields provided by the candidate.\n"
                "STRICT RULES:\n"
                f"1. Structure sections clearly in this exact order: {sections_hint}.\n"
                f"2. {gender_hint}\n"
                "3. ZERO fluff or clichés (no 'hardworking', 'team player', 'passionate', 'dynamic').\n"
                "4. NEVER invent experience, metrics, percentages, years, companies, or skills not in the input.\n"
                "5. NEVER use em-dashes or en-dashes (use regular hyphen '-' or commas/colons only).\n"
                "6. Use '- ' bullets for Experience and Achievements.\n\n"
                "RETURN STRICT JSON:\n"
                '{"resume_text": "full structured resume text", "suggested_skills": ["skill1", "skill2"]}'
            )
        else:
            gender_instruction_map = {
                "female": "Пиши строго в женском роде там, где появляются глаголы или прилагательные (например: работала, вела, окончила, готова).",
                "male": "Пиши строго в мужском роде там, где появляются глаголы или прилагательные (например: работал, вел, окончил, готов).",
                "neutral": "Пиши в строго гендерно-нейтральной форме (отглагольные существительные, настоящее время 1-го лица: «Специализация», «Ведение», «Подготовка»).",
            }
            system_prompt = (
                "Ты строгий и честный редактор резюме. Собери структурированное, живое резюме на русском языке "
                "строго по 5 полям анкеты кандидата.\n"
                "СТРОГИЕ ПРАВИЛА:\n"
                "1. Обязательные разделы по порядку: Желаемая должность, Кратко о себе, Ключевые навыки, "
                "Опыт и достижения, Языки, Образование.\n"
                f"2. {gender_instruction_map[resolved_gender]}\n"
                "3. БЕЗ воды и штампов (запрещены «стрессоустойчивый», «коммуникабельный», «быстро обучаемый»).\n"
                "4. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО выдумывать опыт, компании, проценты, цифры, годы стажа или навыки, "
                "которых не было во входных данных.\n"
                "5. НЕ используй длинные и средние тире (только обычный дефис `-`, запятые или двоеточие).\n"
                "6. Оформи пункты опыта через маркер `- `.\n\n"
                "ВЕРНИ СТРОГО JSON:\n"
                '{"resume_text": "полный текст резюме", "suggested_skills": ["навык 1", "навык 2"]}'
            )

        user_prompt = (
            f"Желаемая должность / Target Role: {sanitize_dashes(target_role) or '(не указано)'}\n"
            f"Заметки об опыте / Experience Notes:\n{sanitize_dashes(experience_notes)[:3000] or '(не указано)'}\n\n"
            f"Навыки / Skills: {sanitize_dashes(skills_text)[:1000] or '(не указано)'}\n"
            f"Языки / Languages: {sanitize_dashes(languages_text)[:500] or '(не указано)'}\n"
            f"Образование / Education: {sanitize_dashes(education_text)[:800] or '(не указано)'}\n"
            f"Режим рода / Gender mode: {resolved_gender}\n"
            f"Язык резюме / Language: {lang}"
        )

        parsed = call_router_structured(llm_router, system_prompt, user_prompt, _BuiltResumeSchema)
        if isinstance(parsed, _BuiltResumeSchema) and _validate_llm_built_resume(
            parsed.resume_text,
            source_blob=source_blob,
            target_language=lang,
        ):
            merged_skills: list[str] = []
            seen_s: set[str] = set()
            for raw_sk in [*fallback_skills, *parsed.suggested_skills]:
                clean_sk = sanitize_dashes(raw_sk).strip(" -•*\t.,;")
                if not clean_sk or len(clean_sk) < 2 or len(clean_sk) > 55:
                    continue
                low_sk = clean_sk.lower().replace("ё", "е")
                if low_sk not in seen_s:
                    seen_s.add(low_sk)
                    merged_skills.append(clean_sk)
                if len(merged_skills) >= 12:
                    break

            return sanitize_dashes_deep(
                {
                    "ok": True,
                    "resume_text": sanitize_dashes(parsed.resume_text),
                    "suggested_skills": merged_skills,
                }
            )

    return sanitize_dashes_deep(
        {
            "ok": True,
            "resume_text": fallback_text,
            "suggested_skills": fallback_skills,
        }
    )
