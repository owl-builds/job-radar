"""Локальный Web Dashboard (FastAPI + Kanban CRM + аналитика + импорт резюме)."""

from job_radar.web.app import create_app, run_web_server

__all__ = ["create_app", "run_web_server"]
