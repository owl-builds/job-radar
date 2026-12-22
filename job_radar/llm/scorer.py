"""2-фазный батч-скорер вакансий: Фаза 1 (батч-оценка), Фаза 2 (авто-предпроверка + рубрикатор + письмо + ATS)."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field, field_validator

from job_radar.config_schema import ProfileConfig
from job_radar.db import passes_precheck
from job_radar.llm.auditor import (
    SCORE_BREAKDOWN_KEYS,
    PrecheckEnrichResponse,
    build_compat_ats_gaps,
    build_deep_audit_dict,
    clean_ats_gaps,
    clean_gap_list,
    normalize_cover_letter_text,
)
from job_radar.llm.letter_guard import refine_cover_letter_with_editor
from job_radar.llm.prompts import PromptBuilder
from job_radar.llm.router import LLMRouter
from job_radar.normalization import (
    detect_empty_or_spam_vacancy,
    detect_fake_remote,
    detect_freelance_and_salary_clickbait,
    sanitize_user_scoring_text,
)
from job_radar.sources.base import Vacancy

logger = logging.getLogger(__name__)

__all__ = [
    "BatchScoreItem",
    "BatchScoreResponse",
    "EnrichResponse",
    "TwoPhaseScorer",
    "VacancyScoreOutcome",
    "build_compat_ats_gaps",
    "clean_ats_gaps",
    "clean_gap_list",
    "compute_calibrated_score",
    "is_outcome_match",
]


class BatchScoreItem(BaseModel):
    item_id: str
    score: int = Field(ge=0, le=100)
    summary: str = ""
    pros: str = ""
    cons: str = ""
    red_flags: str = ""


class BatchScoreResponse(BaseModel):
    items: list[BatchScoreItem] = Field(default_factory=list)


class EnrichResponse(BaseModel):
    grounded_facts_used: list[str] = Field(default_factory=list)
    cover_letter: str = ""
    ats_gaps: str = ""

    @field_validator("grounded_facts_used", mode="before")
    @classmethod
    def normalize_grounded_facts(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, str):
            return [x.strip() for x in v.splitlines() if x.strip()]
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return []


_STRICT_EN_HIGH_RE = re.compile(
    r"(?:"
    r"(?:английск\w*|english)[^.\n]{0,55}?(?:свободн\w*\s+(?:устн\w*|разговорн\w*|владени\w*|общен\w*|чтени\w*)?|fluent|advanced|proficiency|native|\bc1\b|\bc2\b|без\s+переводчик\w*)"
    r"|(?:свободн\w*\s+(?:устн\w*|разговорн\w*|чтени\w*|чита\w*|владени\w*|понима\w*|общен\w*)|бегл\w*\s+(?:чтени\w*|английск\w*|разговорн\w*)|fluent|advanced|\bc1\b|\bc2\b)[^.\n]{0,55}?(?:английск\w*|english|техническ\w*\s+документац\w*|без\s+переводчик\w*)"
    r"|(?:встреч\w*|созвон\w*|переговор\w*|общен\w*|коммуникац\w*)[^.\n]{0,45}?(?:зарубежн\w*|иностранн\w*|на\s+английском|in\s+english)"
    r"|разговорн\w*\s+английск\w*"
    r")",
    re.IGNORECASE,
)

_STRICT_EN_B2_RE = re.compile(
    r"(?:"
    r"(?:английск\w*|english)[^.\n]{0,40}?(?:\bb2\b|upper[\s-]?intermediate)"
    r"|(?:\bb2\b|upper[\s-]?intermediate)[^.\n]{0,40}?(?:английск\w*|english)"
    r")",
    re.IGNORECASE,
)

_OTHER_MANDATORY_LANG_RE = re.compile(
    r"(?:обязательн\w*|требует\w*|необходим\w*|свободн\w*|fluent|\bb2\b|\bc1\b)[^.\n]{0,35}?(?:немецк\w*|французск\w*|испанск\w*|китайск\w*|german|french|spanish|chinese)"
    r"|(?:немецк\w*|французск\w*|испанск\w*|китайск\w*|german|french|spanish|chinese)[^.\n]{0,35}?(?:не\s+ниже\s+b2|свободн\w*|обязательн\w*|fluent|\bb2\b|\bc1\b)",
    re.IGNORECASE,
)

_NON_FLUENT_PROFILE_MARKERS = (
    "переводчик",
    "словар",
    "базов",
    "не свободн",
    "не c1",
    "не fluent",
    "с ии",
    "a1",
    "a2",
)


def _profile_english_level(profile: ProfileConfig) -> tuple[int, bool]:
    """Возвращает (уровень 0..6 по CEFR, non_fluent_flag) из profile.languages."""
    en_val = ""
    for k, v in (profile.languages or {}).items():
        if str(k).strip().lower() in ("en", "eng", "english", "английский"):
            en_val = str(v or "").strip().lower()
            break
    if not en_val:
        return 0, False

    has_non_fluent = any(tok in en_val for tok in _NON_FLUENT_PROFILE_MARKERS)
    if re.search(r"\bc2\b|native|родн", en_val) and not has_non_fluent:
        return 6, False
    if re.search(r"\bc1\b|fluent|свободн", en_val) and not has_non_fluent:
        return 5, False
    if re.search(r"\bb2\b|upper[\s-]?intermediate", en_val) and not has_non_fluent:
        return 4, False
    if re.search(r"\bb1\b|intermediate", en_val) or has_non_fluent:
        return 3, True
    if re.search(r"\ba2\b", en_val):
        return 2, True
    if re.search(r"\ba1\b", en_val):
        return 1, True
    return 3, has_non_fluent


def detect_language_gap_penalty(
    profile: ProfileConfig,
    vacancy_description: str,
    must_have_gaps: list[str] | None = None,
    model_penalty: int = 0,
) -> tuple[int, str]:
    """Умный языковой фильтр без ложных срабатываний на голый тег «Английский язык».

    Штрафует (-15..-20) ТОЛЬКО при наличии явных жёстких языковых требований в тексте вакансии
    (B2, C1, свободный устный, встречи с зарубежными клиентами, беглое чтение без переводчика),
    реально превышающих уровень из profile.languages.
    """
    desc = (vacancy_description or "").strip()
    prof_en_lvl, prof_non_fluent = _profile_english_level(profile)
    has_prof_langs = bool(profile.languages)

    has_strict_high_en = bool(desc and _STRICT_EN_HIGH_RE.search(desc))
    has_strict_b2_en = bool(desc and _STRICT_EN_B2_RE.search(desc))
    has_other_lang = bool(desc and _OTHER_MANDATORY_LANG_RE.search(desc))

    # Проверяем, есть ли в описании вообще какое-то строгое языковое требование (а не просто голый тег «Английский язык»)
    has_any_strict_req_in_desc = has_strict_high_en or has_strict_b2_en or has_other_lang
    if not has_any_strict_req_in_desc:
        # Голый тег/навык «Английский язык» без уровня НЕ штрафуем, даже если модель поставила model_penalty
        return 0, ""

    # Если требуемый уровень английского — высокий (C1/свободный/устный/встречи с клиентами/без переводчика)
    if has_strict_high_en:
        if has_prof_langs and prof_en_lvl >= 5 and not prof_non_fluent:
            return 0, ""
        if has_prof_langs or model_penalty > 0:
            eff = max(15, min(20, int(model_penalty or 18)))
            return eff, "Обязательное требование свободного/разговорного английского выше уровня профиля"

    # Если в тексте явно указан обязательный уровень B2 / Upper-Intermediate
    if has_strict_b2_en:
        if has_prof_langs and prof_en_lvl >= 4 and not prof_non_fluent:
            return 0, ""
        if has_prof_langs and (prof_en_lvl < 4 or prof_non_fluent):
            eff = max(15, min(20, int(model_penalty or 15)))
            return eff, "Обязательный английский B2+ выше уровня, указанного в профиле"
        if model_penalty > 0:
            return max(15, min(20, int(model_penalty))), "Обязательное языковое требование выше уровня профиля"

    # Другой обязательный иностранный язык (немецкий/французский/испанский/китайский)
    if has_other_lang:
        prof_langs_low = " ".join(f"{k} {v}" for k, v in (profile.languages or {}).items()).lower()
        for lang_tok in ("немецк", "german", "французск", "french", "испанск", "spanish", "китайск", "chinese"):
            if lang_tok in desc.lower() and lang_tok not in prof_langs_low:
                eff = max(15, min(20, int(model_penalty or 15)))
                return eff, "Обязательное требование иностранного языка, не указанного в профиле"

    return 0, ""


def _profile_seeks_permanent_job(profile: ProfileConfig) -> bool:
    """Возвращает True, если профиль ищет постоянную работу (не разовые заказы/фриланс)."""
    blob = " ".join([profile.name or "", profile.bio or "", profile.custom_instructions or "", *profile.must_have]).lower()
    if any(tok in blob for tok in ("только фриланс", "разовые заказы", "разовые подработки", "ищу фриланс-заказы")):
        return False
    return True


def apply_universal_core_guards(
    outcome: VacancyScoreOutcome,
    profile: ProfileConfig,
    audit_dict: dict[str, Any] | None = None,
) -> tuple[bool, bool]:
    """Применяет детерминированные универсальные правила v12 к результату оценки/аудита.

    Возвращает кортеж (hard_rejected_empty_or_spam, fake_remote_triggered).
    """
    vac = outcome.vacancy
    hard_empty_spam = False
    fake_remote_hit = False

    def _push_flag(msg: str) -> None:
        outcome.red_flags = _append_note(outcome.red_flags, msg, max_len=320)
        outcome.cons = _append_note(outcome.cons, msg, max_len=320)
        if audit_dict is not None:
            rfs = list(audit_dict.get("red_flags") or [])
            if not any(msg.lower()[:40] in str(x).lower() for x in rfs):
                rfs.append(msg)
                audit_dict["red_flags"] = rfs

    # 1. Пустышки, архивы и спам-воронки -> балл строго < 20, вердикт Подозрительная (никогда не Надёжная)
    empty_spam_reason = detect_empty_or_spam_vacancy(
        vac.title,
        vac.description,
        salary=vac.salary,
        salary_min_norm=vac.salary_min_norm,
        salary_max_norm=vac.salary_max_norm,
        hydrated=bool(vac.hydrated),
    )
    if empty_spam_reason:
        hard_empty_spam = True
        outcome.score = min(outcome.score, 15)
        if outcome.audit_verdict != "high_risk":
            outcome.audit_verdict = "suspicious"
        _push_flag(empty_spam_reason)
        if audit_dict is not None and audit_dict.get("verdict") != "high_risk":
            audit_dict["verdict"] = "suspicious"
            audit_dict["verdict_label"] = "Подозрительная"

    # 2. Детектор фейковой удалёнки (Anti-Bait-and-Switch) при remote_only=True -> балл < 30 + Фейковая удалёнка
    fake_remote_reason = detect_fake_remote(
        vac.location,
        vac.title,
        vac.description,
        remote_only=bool(profile.search.remote_only),
    )
    if fake_remote_reason:
        fake_remote_hit = True
        outcome.score = min(outcome.score, 25)
        if outcome.audit_verdict != "high_risk":
            outcome.audit_verdict = "suspicious"
        _push_flag(fake_remote_reason)
        if audit_dict is not None and audit_dict.get("verdict") != "high_risk":
            audit_dict["verdict"] = "suspicious"
            audit_dict["verdict_label"] = "Подозрительная"

    # 3. Детектор фриланса без оклада и зарплатного кликбейта
    fl_flags = detect_freelance_and_salary_clickbait(
        vac.title,
        vac.company,
        vac.salary,
        vac.description,
        salary_min_norm=vac.salary_min_norm,
        salary_max_norm=vac.salary_max_norm,
        seeks_permanent=_profile_seeks_permanent_job(profile),
    )
    for flag in fl_flags:
        _push_flag(flag)
        low_f = flag.lower()
        if "постоплат" in low_f or "после демонстрац" in low_f or "0 отзывов" in low_f:
            outcome.score = min(outcome.score, 40)
            if outcome.audit_verdict != "high_risk":
                outcome.audit_verdict = "suspicious"
            if audit_dict is not None and audit_dict.get("verdict") != "high_risk":
                audit_dict["verdict"] = "suspicious"
                audit_dict["verdict_label"] = "Есть сомнения"
        elif "фриланс" in low_f or "разовая услуга" in low_f:
            outcome.score = min(outcome.score, 52)
        elif "зарплатный кликбейт" in low_f:
            outcome.score = min(outcome.score, 55)
            if outcome.audit_verdict == "clean":
                outcome.audit_verdict = "suspicious"
            if audit_dict is not None and audit_dict.get("verdict") == "clean":
                audit_dict["verdict"] = "suspicious"
                audit_dict["verdict_label"] = "Есть сомнения"

    return hard_empty_spam, fake_remote_hit


def compute_calibrated_score(
    phase1_score: int,
    score_breakdown: dict[str, int] | None,
    must_have_gaps: list[str] | None = None,
    *,
    language_gap_penalty: int = 0,
    non_target_role_penalty: int = 0,
) -> int:
    """Детерминированно пересчитывает базовый балл из 4 осей score_breakdown, применяет потолок по must_have_gaps и штрафы."""
    bd = score_breakdown or {}
    if all(k in bd for k in SCORE_BREAKDOWN_KEYS):
        base = sum(max(0, min(25, int(bd[k]))) for k in SCORE_BREAKDOWN_KEYS)
    else:
        base = max(0, min(100, int(phase1_score)))

    gap_count = len(must_have_gaps or [])
    if gap_count >= 3:
        base = min(base, 78)
    elif gap_count >= 1:
        base = min(base, 88)

    if language_gap_penalty > 0:
        base -= max(0, min(25, int(language_gap_penalty)))
    if non_target_role_penalty > 0:
        base -= max(0, min(30, int(non_target_role_penalty)))
        base = min(base, 74)
    return max(0, min(100, base))


@dataclass
class VacancyScoreOutcome:
    vacancy: Vacancy
    status: str  # "scored" | "ai_error"
    score: int = 0
    summary: str = ""
    pros: str = ""
    cons: str = ""
    red_flags: str = ""
    ats_gaps: str = ""
    cover_letter: str = ""
    original_cover_letter: str = ""
    cover_letter_model: str = ""
    deep_audit_json: str = ""
    audit_verdict: str = ""
    has_apply_checklist: bool = False
    apply_checklist: list[str] | None = None
    letter_warnings: list[str] | None = None
    llm_model: str = ""
    error_msg: str = ""


def is_outcome_match(
    outcome: VacancyScoreOutcome,
    *,
    min_score: int,
    strict_precheck: bool = True,
) -> bool:
    """Проверяет, проходит ли оценённая вакансия порог min_score и вердикт авто-предпроверки."""
    if outcome.status != "scored":
        return False
    if outcome.score < min_score:
        return False
    return passes_precheck(outcome.audit_verdict, strict_precheck=strict_precheck)


def _append_note(existing: str, addition: str, *, max_len: int) -> str:
    add = sanitize_user_scoring_text(addition)
    if not add:
        return existing
    cur = sanitize_user_scoring_text(existing)
    if not cur or cur in ("—", "–", "-"):
        return add[:max_len]
    if add.lower() in cur.lower():
        return cur[:max_len]
    return f"{cur}; {add}"[:max_len]


_HARD_RISK_TOKENS = (
    "холодн",
    "обзвон",
    "телемаркет",
    "колл-центр",
    "call-центр",
    "call center",
    "продаж",
    "sales",
    "голосов",
    "телефонн",
    "внешних заказчик",
    "внешними клиент",
    "клиентск",
    "агентств",
    "веб-студ",
    "аутсорс",
    "арбитраж",
    "крипт",
    "казино",
    "скам",
    "серый",
    "серого",
    "без фикса",
    "до 300",
    "бесплатн",
    "фейковая удаленк",
    "пустышк",
    "архив",
    "спам",
    "кликбейт",
    "постоплат",
    "микроменеджмент",
    "трекер экрана",
    "презентации на камеру",
    "обучение заказчик",
)

_BENIGN_TEAM_COMM_TOKENS = (
    "команд",
    "руководит",
    "тимлид",
    "team lead",
    "внутренн",
    "дейлик",
    "стендап",
    "митинг",
    "планерк",
    "созвон с команд",
    "общение с команд",
    "тк рф",
    "трудовому кодексу",
)


def _is_false_positive_comm_suspicion(parsed: PrecheckEnrichResponse) -> bool:
    """Снимает ложный статус 'suspicious', если единственная претензия — обычное общение внутри команды или ТК РФ."""
    if parsed.verdict != "suspicious":
        return False
    blob = " ".join([*parsed.red_flags, parsed.reality_check]).lower().replace("ё", "е")
    if not blob.strip():
        return False
    if any(tok in blob for tok in _HARD_RISK_TOKENS):
        return False
    return any(tok in blob for tok in _BENIGN_TEAM_COMM_TOKENS)
def _extract_precheck_reason(parsed: PrecheckEnrichResponse) -> str:
    if parsed.red_flags:
        return "; ".join(parsed.red_flags[:2])[:180]
    rc = parsed.reality_check.strip()
    if rc:
        first_sent = re.split(r"(?<=[.!?])\s+", rc, maxsplit=1)[0].strip()
        return (first_sent or rc)[:180]
    return "Выявлены риски при авто-предпроверке"


class TwoPhaseScorer:
    """Экономный 2-фазный AI-аналитик: Фаза 1 (батч-оценка), Фаза 2 (авто-предпроверка + письмо + ATS)."""

    def __init__(
        self,
        router: LLMRouter | None,
        profile: ProfileConfig,
        feedback_examples: dict[str, list[dict[str, Any]]] | None = None,
        learning_rules: list[dict[str, Any]] | None = None,
        decided_vacancies: list[dict[str, Any]] | None = None,
        letter_examples: list[dict[str, Any]] | None = None,
    ) -> None:
        self.router = router
        self.profile = profile
        self.learning_rules = learning_rules
        self.prompts = PromptBuilder(
            profile,
            feedback_examples=feedback_examples,
            learning_rules=learning_rules,
            decided_vacancies=decided_vacancies,
            letter_examples=letter_examples,
        )
        self.last_stats: dict[str, int] = {
            "checked": 0,
            "matched": 0,
            "clean": 0,
            "suspicious": 0,
            "high_risk": 0,
            "rejected_suspicious": 0,
            "rejected_high_risk": 0,
            "phase2_errors": 0,
        }

    def score_vacancies(
        self,
        vacancies: list[Vacancy],
        *,
        target_matches: int | None = None,
    ) -> list[VacancyScoreOutcome]:
        self.last_stats = {
            "checked": 0,
            "matched": 0,
            "clean": 0,
            "suspicious": 0,
            "high_risk": 0,
            "rejected_suspicious": 0,
            "rejected_high_risk": 0,
            "phase2_errors": 0,
        }
        if not vacancies:
            return []

        goal = target_matches if (target_matches is not None and target_matches > 0) else None
        min_score = self.profile.scoring.min_score
        strict_precheck = bool(self.profile.scoring.strict_precheck)

        if self.router is None or not self.router.is_available:
            items = vacancies[:goal] if goal is not None else vacancies
            res = [
                VacancyScoreOutcome(
                    vacancy=vac,
                    status="scored",
                    score=50,
                    summary="AI отключён (режим --no-ai или не задан API-ключ LLM).",
                    pros="-",
                    cons="Для оценки укажите ключ провайдера в .env.",
                )
                for vac in items
            ]
            self.last_stats["checked"] = len(res)
            self.last_stats["matched"] = sum(
                1 for o in res if is_outcome_match(o, min_score=min_score, strict_precheck=strict_precheck)
            )
            return res

        # Последовательно по батчам: Фаза 1 -> сразу авто-предпроверка + обогащение (Фаза 2)
        # В режиме target_matches в цель засчитываются только вакансии, пережившие предпроверку.
        batch_size = max(1, self.profile.scoring.batch_size)
        sys_score_prompt = self.prompts.build_batch_scoring_system_prompt()
        sys_precheck_prompt = self.prompts.build_enrich_system_prompt(include_cover_letter=True)
        sys_precheck_no_letter_prompt = self.prompts.build_enrich_system_prompt(include_cover_letter=False)
        outcomes: list[VacancyScoreOutcome] = []
        matched_count = 0
        reached_goal = False

        for offset in range(0, len(vacancies), batch_size):
            chunk = vacancies[offset : offset + batch_size]
            logger.info(
                "[Профиль %s] Фаза 1 (батч %d..%d из %d): скоринг %d вакансий...",
                self.profile.id,
                offset + 1,
                offset + len(chunk),
                len(vacancies),
                len(chunk),
            )
            chunk_outcomes = self._score_chunk(chunk, sys_score_prompt)

            for item in chunk_outcomes:
                outcomes.append(item)
                if item.status == "scored" and item.score >= min_score:
                    use_letter = bool(self.profile.scoring.generate_cover_letter) and not bool(item.vacancy.has_test)
                    self._precheck_and_enrich_single(
                        item,
                        sys_precheck_prompt if use_letter else sys_precheck_no_letter_prompt,
                    )
                    verdict = item.audit_verdict
                    if verdict in ("clean", "suspicious", "high_risk"):
                        self.last_stats[verdict] += 1

                    passed = is_outcome_match(
                        item,
                        min_score=min_score,
                        strict_precheck=strict_precheck,
                    )
                    if passed:
                        matched_count += 1
                    elif verdict == "high_risk":
                        self.last_stats["rejected_high_risk"] += 1
                    elif verdict == "suspicious":
                        self.last_stats["rejected_suspicious"] += 1

                    if goal is not None and matched_count >= goal:
                        reached_goal = True
                        logger.info(
                            "[Профиль %s] Достигнута цель target_matches: подходящих %d/%d "
                            "(проверено AI: %d, отсеяно предпроверкой: %d сомнительных, %d риск)",
                            self.profile.id,
                            matched_count,
                            goal,
                            len(outcomes),
                            self.last_stats["rejected_suspicious"],
                            self.last_stats["rejected_high_risk"],
                        )
                        break

            if reached_goal:
                break

        self.last_stats["checked"] = len(outcomes)
        self.last_stats["matched"] = matched_count
        return outcomes

    def _score_chunk(self, chunk: list[Vacancy], system_prompt: str) -> list[VacancyScoreOutcome]:
        assert self.router is not None
        indexed = [(str(i), vac) for i, vac in enumerate(chunk)]
        user_prompt = self.prompts.build_batch_scoring_user_prompt(indexed)

        by_id: dict[str, tuple[BatchScoreItem, str]] = {}
        batch_error = ""
        try:
            parsed, meta = self.router.complete_structured(system_prompt, user_prompt, BatchScoreResponse)
            for it in parsed.items:
                by_id[str(it.item_id).strip()] = (it, f"{meta.provider}:{meta.model}")
        except Exception as exc:
            batch_error = str(exc)
            logger.warning("Батч-скоринг (%d шт.) не удался: %s", len(chunk), exc)

        # Если батч > 1 и часть элементов пропала/упала — аккуратно добираем поштучно
        missing = [(item_id, vac) for item_id, vac in indexed if item_id not in by_id]
        if missing and len(chunk) > 1:
            logger.info("Добор %d пропущенных вакансий из батча поштучно...", len(missing))
            for item_id, vac in missing:
                single_prompt = self.prompts.build_batch_scoring_user_prompt([(item_id, vac)])
                try:
                    parsed, meta = self.router.complete_structured(
                        system_prompt, single_prompt, BatchScoreResponse
                    )
                    if parsed.items:
                        by_id[item_id] = (parsed.items[0], f"{meta.provider}:{meta.model}")
                except Exception as exc:
                    batch_error = str(exc)
                    logger.warning("Поштучный скоринг '%s' не удался: %s", vac.title[:50], exc)

        results: list[VacancyScoreOutcome] = []
        for item_id, vac in indexed:
            if item_id in by_id:
                scored, model_tag = by_id[item_id]
                item_out = VacancyScoreOutcome(
                    vacancy=vac,
                    status="scored",
                    score=max(0, min(100, int(scored.score))),
                    summary=sanitize_user_scoring_text(scored.summary)[:400],
                    pros=sanitize_user_scoring_text(scored.pros)[:250],
                    cons=sanitize_user_scoring_text(scored.cons)[:250],
                    red_flags=sanitize_user_scoring_text(scored.red_flags)[:220],
                    llm_model=model_tag,
                )
                apply_universal_core_guards(item_out, self.profile, audit_dict=None)
                results.append(item_out)
            else:
                results.append(
                    VacancyScoreOutcome(
                        vacancy=vac,
                        status="ai_error",
                        score=0,
                        summary="",
                        error_msg=batch_error or "LLM не вернула элемент для вакансии",
                    )
                )
        return results

    def _precheck_and_enrich_single(self, outcome: VacancyScoreOutcome, system_prompt: str) -> None:
        """Объединённая Фаза 2: авто-предпроверка (риск-аудит) + рубрикатор + пробелы + честное письмо за 1 LLM-вызов."""
        assert self.router is not None
        p2_router = self.router.for_phase2() if hasattr(self.router, "for_phase2") else self.router
        strict_precheck = bool(self.profile.scoring.strict_precheck)
        confirmed_skills = self.profile.facts.confirmed_skills
        generate_letter = bool(self.profile.scoring.generate_cover_letter) and not bool(outcome.vacancy.has_test)
        user_prompt = self.prompts.build_enrich_user_prompt(
            outcome.vacancy,
            outcome.summary,
            outcome.pros,
            outcome.cons,
            red_flags=outcome.red_flags,
            include_cover_letter=generate_letter,
        )
        try:
            try:
                parsed, meta = p2_router.complete_structured(
                    system_prompt,
                    user_prompt,
                    PrecheckEnrichResponse,
                )
            except Exception as first_exc:
                logger.warning(
                    "Повтор Фазы 2 для '%s' после сбоя (%s)...",
                    outcome.vacancy.title[:50],
                    first_exc,
                )
                parsed, meta = p2_router.complete_structured(
                    system_prompt,
                    user_prompt,
                    PrecheckEnrichResponse,
                )
            if _is_false_positive_comm_suspicion(parsed):
                parsed.verdict = "clean"
                parsed.verdict_label = "Надёжная"
                parsed.red_flags = []

            verdict = parsed.verdict
            model_tag = f"{meta.provider}:{meta.model}"

            letter_model_tag = model_tag
            letter_warnings: list[str] = []
            if generate_letter and parsed.cover_letter:
                guard_res = refine_cover_letter_with_editor(
                    parsed.cover_letter,
                    vacancy_title=outcome.vacancy.title,
                    vacancy_company=outcome.vacancy.company,
                    vacancy_description=outcome.vacancy.description,
                    profile=self.profile,
                    router=p2_router,
                    initial_model=model_tag,
                    max_passes=2,
                    apply_checklist=list(parsed.application_requirements),
                    learning_rules=self.learning_rules,
                )
                parsed.cover_letter = guard_res.cover_letter
                letter_model_tag = guard_res.llm_model or model_tag
                letter_warnings = list(guard_res.letter_warnings)
            elif not generate_letter:
                parsed.cover_letter = ""
                if outcome.vacancy.has_test:
                    logger.info(
                        "[Профиль %s] Вакансия с анкетой при отклике (has_test=True): выполнен базовый аудит без авто-генерации письма (%s)",
                        self.profile.id,
                        outcome.vacancy.title[:50],
                    )

            audit_dict = build_deep_audit_dict(
                parsed,
                model_tag=letter_model_tag,
                hydrated=outcome.vacancy.hydrated,
                confirmed_skills=confirmed_skills,
                manual_recheck=False,
                description_text=outcome.vacancy.description,
                profile=self.profile,
                letter_warnings=letter_warnings,
                vacancy_title=outcome.vacancy.title,
                vacancy_company=outcome.vacancy.company,
                vacancy_location=outcome.vacancy.location,
                vacancy_salary=outcome.vacancy.salary,
            )
            must_clean = list(audit_dict["must_have_gaps"])
            nice_clean = list(audit_dict["nice_to_have_gaps"])

            lang_pen, lang_reason = detect_language_gap_penalty(
                self.profile,
                outcome.vacancy.description,
                must_clean,
                model_penalty=int(parsed.language_gap_penalty or 0),
            )
            role_pen = int(parsed.non_target_role_penalty or 0)
            if lang_pen > 0 and lang_reason:
                clean_lang_reason = sanitize_user_scoring_text(lang_reason)
                lang_note = f"{clean_lang_reason} (процент совпадения снижен)"
                if not any("язык" in rf.lower() or "английск" in rf.lower() or "english" in rf.lower() for rf in audit_dict["red_flags"]):
                    audit_dict["red_flags"].append(lang_note)
                outcome.red_flags = _append_note(outcome.red_flags, lang_note, max_len=320)
                outcome.cons = _append_note(outcome.cons, clean_lang_reason, max_len=320)
            if role_pen > 0:
                role_note = "Смежная роль: вакансия заметно отличается от вашего основного профиля, поэтому процент совпадения снижен"
                if not any(
                    "нецелев" in rf.lower()
                    or "смежная роль" in rf.lower()
                    or "аналитик" in rf.lower()
                    or "qa" in rf.lower()
                    for rf in audit_dict["red_flags"]
                ):
                    audit_dict["red_flags"].append(role_note)
                outcome.red_flags = _append_note(outcome.red_flags, role_note, max_len=320)
            audit_dict["language_gap_penalty"] = lang_pen
            audit_dict["non_target_role_penalty"] = role_pen
            if not generate_letter:
                audit_dict["honest_cover_letter"] = ""

            outcome.audit_verdict = verdict
            outcome.has_apply_checklist = bool(audit_dict.get("has_apply_checklist"))
            outcome.apply_checklist = list(audit_dict.get("application_requirements") or [])
            outcome.letter_warnings = letter_warnings
            outcome.deep_audit_json = json.dumps(audit_dict, ensure_ascii=False)
            outcome.ats_gaps = build_compat_ats_gaps(
                must_clean,
                nice_clean,
                fallback_ats_gaps=parsed.ats_gaps,
                confirmed_skills=confirmed_skills,
            )
            if generate_letter:
                outcome.cover_letter = normalize_cover_letter_text(parsed.cover_letter)[:3500]
                outcome.original_cover_letter = outcome.cover_letter
                outcome.cover_letter_model = letter_model_tag if outcome.cover_letter else ""
            else:
                outcome.cover_letter = ""
                outcome.original_cover_letter = ""
                outcome.cover_letter_model = ""

            # Детерминированная калибровка балла по 4-осевому score_breakdown, must_have_gaps и штрафам за язык/роль
            outcome.score = compute_calibrated_score(
                outcome.score,
                audit_dict["score_breakdown"],
                must_clean,
                language_gap_penalty=lang_pen,
                non_target_role_penalty=role_pen,
            )

            # Универсальные детерминированные правила v12 (фейковая удалёнка, пустышки/архив, фриланс без оклада, кликбейт)
            apply_universal_core_guards(outcome, self.profile, audit_dict=audit_dict)
            verdict = outcome.audit_verdict or verdict
            outcome.deep_audit_json = json.dumps(audit_dict, ensure_ascii=False)

            # Корректировка балла ТОЛЬКО для реальных жёстких нарушений (high_risk);
            # искусственный штраф -20 за suspicious убран во избежание паранойи предпроверки.
            if verdict == "high_risk":
                prev_score = outcome.score
                outcome.score = min(outcome.score, 35)
                reason = _extract_precheck_reason(parsed)
                outcome.red_flags = _append_note(outcome.red_flags, f"[Высокий риск] {reason}", max_len=320)
                outcome.cons = _append_note(outcome.cons, f"Предпроверка (риск): {reason}", max_len=320)
                logger.info(
                    "[Профиль %s] Авто-предпроверка ОТСЕЯЛА (high_risk, %d -> %d): %s | %s",
                    self.profile.id,
                    prev_score,
                    outcome.score,
                    outcome.vacancy.title[:48],
                    reason[:90],
                )
            elif verdict == "suspicious":
                reason = _extract_precheck_reason(parsed)
                outcome.red_flags = _append_note(outcome.red_flags, f"[Есть сомнения] {reason}", max_len=320)
                outcome.cons = _append_note(outcome.cons, f"Предпроверка (сомнения): {reason}", max_len=320)
                logger.info(
                    "[Профиль %s] Авто-предпроверка (%s, score=%d): %s | %s",
                    self.profile.id,
                    "скрыта strict_precheck" if strict_precheck else "помечена suspicious без штрафа",
                    outcome.score,
                    outcome.vacancy.title[:48],
                    reason[:90],
                )
        except Exception as exc:
            # Вакансия остаётся scored, чтобы не потерять совпадение при разовом сбое Фазы 2
            self.last_stats["phase2_errors"] += 1
            logger.warning(
                "Не удалось выполнить авто-предпроверку/обогащение для '%s': %s",
                outcome.vacancy.title[:50],
                exc,
            )
