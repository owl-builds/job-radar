"""2-фазный батч-скорер вакансий: Фаза 1 (батч-оценка), Фаза 2 (письмо + ATS только для совпадений)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from job_radar.config_schema import ProfileConfig
from job_radar.llm.prompts import PromptBuilder
from job_radar.llm.router import LLMRouter
from job_radar.sources.base import Vacancy

logger = logging.getLogger(__name__)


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
    cover_letter: str = ""
    ats_gaps: str = ""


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
    llm_model: str = ""
    error_msg: str = ""


class TwoPhaseScorer:
    """Экономный 2-фазный AI-аналитик: сначала батч-оценка, затем письмо только для score >= min_score."""

    def __init__(
        self,
        router: LLMRouter | None,
        profile: ProfileConfig,
        feedback_examples: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        self.router = router
        self.profile = profile
        self.prompts = PromptBuilder(profile, feedback_examples=feedback_examples)

    def score_vacancies(self, vacancies: list[Vacancy]) -> list[VacancyScoreOutcome]:
        if not vacancies:
            return []

        if self.router is None or not self.router.is_available:
            return [
                VacancyScoreOutcome(
                    vacancy=vac,
                    status="scored",
                    score=50,
                    summary="AI отключён (режим --no-ai или не задан API-ключ LLM).",
                    pros="—",
                    cons="Для оценки укажите ключ провайдера в .env.",
                )
                for vac in vacancies
            ]

        # Фаза 1: батч-скоринг
        batch_size = max(1, self.profile.scoring.batch_size)
        sys_score_prompt = self.prompts.build_batch_scoring_system_prompt()
        outcomes: list[VacancyScoreOutcome] = []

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
            outcomes.extend(chunk_outcomes)

        # Фаза 2: генерация сопроводительного письма и ATS-подсказок только для подходящих
        if self.profile.scoring.generate_cover_letter:
            min_score = self.profile.scoring.min_score
            to_enrich = [o for o in outcomes if o.status == "scored" and o.score >= min_score]
            if to_enrich:
                logger.info(
                    "[Профиль %s] Фаза 2: генерация писем и ATS-подсказок для %d вакансий (>= %d)...",
                    self.profile.id,
                    len(to_enrich),
                    min_score,
                )
                sys_enrich_prompt = self.prompts.build_enrich_system_prompt()
                for item in to_enrich:
                    self._enrich_single(item, sys_enrich_prompt)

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
                results.append(
                    VacancyScoreOutcome(
                        vacancy=vac,
                        status="scored",
                        score=max(0, min(100, int(scored.score))),
                        summary=scored.summary.strip()[:400],
                        pros=scored.pros.strip()[:250],
                        cons=scored.cons.strip()[:250],
                        red_flags=scored.red_flags.strip()[:220],
                        llm_model=model_tag,
                    )
                )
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

    def _enrich_single(self, outcome: VacancyScoreOutcome, system_prompt: str) -> None:
        assert self.router is not None
        user_prompt = self.prompts.build_enrich_user_prompt(
            outcome.vacancy, outcome.summary, outcome.pros, outcome.cons
        )
        try:
            enriched, _ = self.router.complete_structured(system_prompt, user_prompt, EnrichResponse)
            outcome.cover_letter = enriched.cover_letter.strip()[:1200]
            outcome.ats_gaps = enriched.ats_gaps.strip()[:350]
        except Exception as exc:
            # Вакансия остаётся scored, чтобы пользователь не потерял совпадение из-за сбоя генерации письма
            logger.warning(
                "Не удалось сгенерировать письмо для '%s': %s",
                outcome.vacancy.title[:50],
                exc,
            )
