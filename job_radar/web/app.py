"""FastAPI REST API и локальный Web Dashboard для Universal AI Job Radar v2."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from job_radar.config_schema import ProfileConfig, RuntimeSettings
from job_radar.db import VALID_USER_STAGES, VacancyDB
from job_radar.llm.copilot import (
    extract_resume_bytes,
    generate_interview_prep,
    generate_profile_from_resume,
    rewrite_cover_letter,
)
from job_radar.llm.router import LLMRouter
from job_radar.pipeline import run_pipeline

logger = logging.getLogger("web_dashboard")

STATIC_DIR = Path(__file__).resolve().parent / "static"


class VacancyPatchRequest(BaseModel):
    user_stage: str | None = None
    user_notes: str | None = None
    follow_up_at: str | None = None
    user_feedback: int | None = Field(default=None, ge=-1, le=1)


class RewriteRequest(BaseModel):
    style_hint: str = "короче, конкретнее и живее, 3-4 предложения"


class PipelineRunRequest(BaseModel):
    profile: str | None = None
    dry_run: bool = False
    no_ai: bool = False
    limit: int | None = Field(default=None, ge=1, le=200)


def create_app(
    settings: RuntimeSettings,
    *,
    db: VacancyDB | None = None,
    router: LLMRouter | None = None,
) -> FastAPI:
    app = FastAPI(title="Universal AI Job Radar v2", version="2.0.0")
    vacancy_db = db or VacancyDB(settings.db_path, settings.config.tz_offset_hours)
    llm_router = router if router is not None else LLMRouter.from_config(settings.config.llm)

    run_lock = threading.Lock()
    run_state: dict[str, Any] = {
        "running": False,
        "last_report": None,
        "last_error": "",
    }

    def _get_profile(profile_id: str) -> ProfileConfig:
        for p in settings.config.profiles:
            if p.id == profile_id:
                return p
        return settings.config.profiles[0]

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html_path = STATIC_DIR / "index.html"
        return HTMLResponse(html_path.read_text(encoding="utf-8"))

    @app.get("/api/meta")
    def get_meta() -> dict[str, Any]:
        return {
            "version": "2.0.0",
            "llm_available": llm_router.is_available,
            "llm_primary": f"{settings.config.llm.primary.provider}:{settings.config.llm.primary.model}",
            "stages": list(VALID_USER_STAGES),
            "profiles": [
                {
                    "id": p.id,
                    "name": p.name,
                    "enabled": p.enabled,
                    "min_score": p.scoring.min_score,
                    "language": p.language,
                }
                for p in settings.config.profiles
            ],
            "pipeline": run_state,
        }

    @app.get("/api/vacancies")
    def list_vacancies(
        profile_id: str | None = None,
        q: str = "",
        stage: str | None = None,
        source: str | None = None,
        min_score: int = Query(default=0, ge=0, le=100),
        include_hidden: bool = False,
        limit: int = Query(default=120, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        items = vacancy_db.search_vacancies(
            profile_id=profile_id or None,
            query=q,
            stage=stage or None,
            source=source or None,
            min_score=min_score,
            include_hidden=include_hidden,
            limit=limit,
            offset=offset,
        )
        return {"items": items, "count": len(items)}

    @app.get("/api/vacancies/{vacancy_id}")
    def get_vacancy(vacancy_id: int) -> dict[str, Any]:
        vac = vacancy_db.get_vacancy_by_id(vacancy_id)
        if not vac:
            raise HTTPException(status_code=404, detail="Вакансия не найдена")
        return vac

    @app.patch("/api/vacancies/{vacancy_id}")
    def patch_vacancy(vacancy_id: int, body: VacancyPatchRequest) -> dict[str, Any]:
        vac = vacancy_db.get_vacancy_by_id(vacancy_id)
        if not vac:
            raise HTTPException(status_code=404, detail="Вакансия не найдена")

        target_stage = body.user_stage or str(vac["user_stage"])
        try:
            vacancy_db.update_user_stage(
                vacancy_id,
                target_stage,
                notes=body.user_notes,
                follow_up_at=body.follow_up_at,
                auto_feedback=body.user_feedback is None and body.user_stage is not None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if body.user_feedback is not None:
            vacancy_db.set_user_feedback(vacancy_id, body.user_feedback)

        updated = vacancy_db.get_vacancy_by_id(vacancy_id)
        assert updated is not None
        return updated

    @app.post("/api/vacancies/{vacancy_id}/rewrite")
    def api_rewrite_letter(vacancy_id: int, body: RewriteRequest) -> dict[str, Any]:
        vac = vacancy_db.get_vacancy_by_id(vacancy_id)
        if not vac:
            raise HTTPException(status_code=404, detail="Вакансия не найдена")
        if not llm_router.is_available:
            raise HTTPException(status_code=503, detail="LLM-провайдер не настроен (проверьте API-ключ в .env)")
        try:
            profile = _get_profile(str(vac["profile_id"]))
            new_letter = rewrite_cover_letter(llm_router, profile, vac, style_hint=body.style_hint)
            vacancy_db.update_cover_letter(vacancy_id, new_letter)
            return {"id": vacancy_id, "cover_letter": new_letter}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/vacancies/{vacancy_id}/prep")
    def api_interview_prep(vacancy_id: int, force: bool = False) -> dict[str, Any]:
        vac = vacancy_db.get_vacancy_by_id(vacancy_id)
        if not vac:
            raise HTTPException(status_code=404, detail="Вакансия не найдена")
        existing = str(vac.get("interview_prep") or "").strip()
        if existing and not force:
            return {"id": vacancy_id, "interview_prep": existing, "cached": True}
        if not llm_router.is_available:
            raise HTTPException(status_code=503, detail="LLM-провайдер не настроен (проверьте API-ключ в .env)")
        try:
            profile = _get_profile(str(vac["profile_id"]))
            prep = generate_interview_prep(llm_router, profile, vac)
            vacancy_db.update_interview_prep(vacancy_id, prep)
            return {"id": vacancy_id, "interview_prep": prep, "cached": False}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/vacancies/{vacancy_id}/block-company")
    def api_block_company(vacancy_id: int) -> dict[str, Any]:
        vac = vacancy_db.get_vacancy_by_id(vacancy_id)
        if not vac:
            raise HTTPException(status_code=404, detail="Вакансия не найдена")
        ok = vacancy_db.block_company(str(vac["profile_id"]), str(vac["company"]))
        if not ok:
            raise HTTPException(status_code=400, detail="У вакансии не указано реальное название компании")
        return {"blocked": True, "company": vac["company"], "profile_id": vac["profile_id"]}

    @app.get("/api/analytics")
    def api_analytics(profile_id: str | None = None) -> dict[str, Any]:
        return vacancy_db.get_analytics(profile_id=profile_id or None)

    @app.get("/api/blacklist")
    def api_blacklist(profile_id: str | None = None) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        pids = [profile_id] if profile_id else [p.id for p in settings.config.profiles]
        for pid in pids:
            for item in vacancy_db.get_blocked_companies(pid):
                rows.append({"profile_id": pid, **item})
        return {"items": rows}

    @app.delete("/api/blacklist/{profile_id}/{company_norm}")
    def api_unblock(profile_id: str, company_norm: str) -> dict[str, Any]:
        removed = vacancy_db.unblock_company(profile_id, company_norm)
        return {"removed": removed}

    @app.post("/api/profiles/import-resume")
    async def api_import_resume(
        file: Annotated[UploadFile | None, File()] = None,
        raw_text: Annotated[str, Form()] = "",
        language: Annotated[str, Form()] = "ru",
        save_local: Annotated[bool, Form()] = False,
    ) -> dict[str, Any]:
        if not llm_router.is_available:
            raise HTTPException(status_code=503, detail="LLM-провайдер не настроен (проверьте API-ключ в .env)")
        text = raw_text.strip()
        if file is not None and file.filename:
            data = await file.read()
            try:
                text = extract_resume_bytes(file.filename, data)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        if len(text) < 50:
            raise HTTPException(status_code=400, detail="Загрузите файл резюме (.pdf/.md/.txt) или вставьте текст (>= 50 символов)")

        try:
            profile, yaml_text = generate_profile_from_resume(llm_router, text, language=language)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        saved_path = ""
        if save_local:
            out_dir = settings.base_dir / "profiles"
            out_dir.mkdir(parents=True, exist_ok=True)
            target = out_dir / f"{profile.id}.local.yaml"
            target.write_text(yaml_text, encoding="utf-8")
            saved_path = str(target.relative_to(settings.base_dir)).replace("\\", "/")

        return {
            "profile_id": profile.id,
            "profile_name": profile.name,
            "yaml": yaml_text,
            "saved_path": saved_path,
        }

    @app.get("/api/pipeline/status")
    def api_pipeline_status() -> dict[str, Any]:
        return dict(run_state)

    @app.post("/api/pipeline/run")
    def api_pipeline_run(body: PipelineRunRequest) -> dict[str, Any]:
        with run_lock:
            if run_state["running"]:
                return {"started": False, "message": "Пайплайн уже выполняется."}
            run_state["running"] = True
            run_state["last_error"] = ""

        def _worker() -> None:
            try:
                rep = run_pipeline(
                    settings,
                    profile_filter=body.profile or None,
                    dry_run=body.dry_run,
                    no_ai=body.no_ai,
                    limit=body.limit,
                )
                with run_lock:
                    run_state["last_report"] = rep
            except Exception as exc:
                logger.error("Ошибка фонового прогона из Web UI: %s", exc)
                with run_lock:
                    run_state["last_error"] = str(exc)
            finally:
                with run_lock:
                    run_state["running"] = False

        threading.Thread(target=_worker, daemon=True).start()
        return {"started": True, "message": "Сбор и скоринг запущены в фоне."}

    return app


def run_web_server(settings: RuntimeSettings, host: str = "127.0.0.1", port: int = 8080) -> None:
    import uvicorn

    app = create_app(settings)
    logger.info("Web Dashboard запущен: http://%s:%d", host, port)
    uvicorn.run(app, host=host, port=port, log_level="info")
