"""Мульти-LLM слой: провайдеры, роутер с fallback, промпты, 2-фазный скорер и AI Career Copilot."""

from job_radar.llm.copilot import (
    extract_resume_bytes,
    extract_resume_file,
    generate_interview_prep,
    generate_profile_from_resume,
    rewrite_cover_letter,
)
from job_radar.llm.prompts import PromptBuilder
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult, create_provider, extract_json_text
from job_radar.llm.router import LLMRouter, RouterUsageStats
from job_radar.llm.scorer import (
    BatchScoreItem,
    BatchScoreResponse,
    EnrichResponse,
    TwoPhaseScorer,
    VacancyScoreOutcome,
)

__all__ = [
    "BaseLLMProvider",
    "BatchScoreItem",
    "BatchScoreResponse",
    "EnrichResponse",
    "LLMCallResult",
    "LLMRouter",
    "PromptBuilder",
    "RouterUsageStats",
    "TwoPhaseScorer",
    "VacancyScoreOutcome",
    "create_provider",
    "extract_json_text",
    "extract_resume_bytes",
    "extract_resume_file",
    "generate_interview_prep",
    "generate_profile_from_resume",
    "rewrite_cover_letter",
]
