"""Мульти-LLM слой: провайдеры, роутер с fallback, промпты, 2-фазный скорер и AI Career Copilot."""

from job_radar.llm.auditor import DeepAuditResponse, PrecheckEnrichResponse, audit_vacancy
from job_radar.llm.copilot import (
    ProfileReviewResult,
    ResumeAnalysisResult,
    SuggestedEdit,
    analyze_resume_with_advice,
    extract_resume_bytes,
    extract_resume_file,
    extract_text_from_resume,
    generate_interview_prep,
    generate_profile_from_resume,
    normalize_resume_text,
    review_profile_with_ai,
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
    is_outcome_match,
)

__all__ = [
    "BaseLLMProvider",
    "BatchScoreItem",
    "BatchScoreResponse",
    "DeepAuditResponse",
    "EnrichResponse",
    "LLMCallResult",
    "LLMRouter",
    "PrecheckEnrichResponse",
    "ProfileReviewResult",
    "PromptBuilder",
    "ResumeAnalysisResult",
    "RouterUsageStats",
    "SuggestedEdit",
    "TwoPhaseScorer",
    "VacancyScoreOutcome",
    "analyze_resume_with_advice",
    "audit_vacancy",
    "create_provider",
    "extract_json_text",
    "extract_resume_bytes",
    "extract_resume_file",
    "extract_text_from_resume",
    "generate_interview_prep",
    "generate_profile_from_resume",
    "is_outcome_match",
    "normalize_resume_text",
    "review_profile_with_ai",
    "rewrite_cover_letter",
]
