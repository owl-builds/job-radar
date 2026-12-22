"""Интеллектуальное ядро Отклик v4.0: кластеризация дублей, интервью-копилот, аналитика рынка и мост Ollama."""

from __future__ import annotations

from job_radar.v4_intel.dedup_cluster import compute_duplicate_clusters
from job_radar.v4_intel.interview_copilot import generate_interview_prep
from job_radar.v4_intel.local_ollama_bridge import call_local_ollama, probe_local_ollama
from job_radar.v4_intel.resume_tailor import compute_market_insights, generate_resume_recommendations

__all__ = [
    "call_local_ollama",
    "compute_duplicate_clusters",
    "compute_market_insights",
    "generate_interview_prep",
    "generate_resume_recommendations",
    "probe_local_ollama",
]
