"""FastAPI entrypoint for the Meeting to Scope of Work service."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.config import Settings, get_settings
from app.db import ScopeDB, utc_now
from app.knowledge_client import KnowledgeBrainClient
from app.llm import GeminiAgentClient
from app.models import ApprovalRequest, FollowUpRequest, ProjectCreateRequest
from app.pipeline import run_followup_meeting_pipeline, run_initial_meeting_pipeline


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    settings = custom_settings or get_settings()
    db = ScopeDB(settings.db_path)
    kb_client = KnowledgeBrainClient(
        settings.knowledge_brain_url, settings.knowledge_api_key
    )
    llm = GeminiAgentClient(settings)

    app = FastAPI(
        title="AI Tech Consultant — Meeting to Scope API",
        version="1.0.0",
        description="Multi-agent transcript analysis, Task 1 feasibility checks, estimation, proposal, and follow-up diffing.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    async def health() -> dict:
        kb_health = await kb_client.check_health()
        with db.connection() as conn:
            proj_count = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        return {
            "status": "ok",
            "service": "meeting-to-scope",
            "gemini_configured": llm.is_live_configured,
            "llm_mode": settings.llm_mode,
            "knowledge_brain": kb_health,
            "projects_count": proj_count,
        }

    @app.get("/api/sample-transcripts")
    async def list_sample_transcripts() -> list[dict]:
        tdir = Path(__file__).resolve().parents[1] / "transcripts"
        if not tdir.is_dir():
            return []
        files = sorted(tdir.glob("*.txt"))
        return [
            {"filename": f.name, "content": f.read_text(encoding="utf-8")}
            for f in files
        ]

    @app.get("/api/projects")
    async def list_projects() -> list[dict]:
        with db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM projects ORDER BY updated_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    @app.get("/api/projects/{project_id}")
    async def get_project(project_id: str) -> dict:
        with db.connection() as conn:
            proj = conn.execute(
                "SELECT * FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
            if not proj:
                raise HTTPException(status_code=404, detail="Project not found")
            versions = conn.execute(
                "SELECT * FROM project_versions WHERE project_id = ? ORDER BY version_number ASC",
                (project_id,),
            ).fetchall()
            audits = conn.execute(
                "SELECT * FROM audit_logs WHERE project_id = ? ORDER BY id DESC LIMIT 30",
                (project_id,),
            ).fetchall()

        parsed_versions = []
        for v in versions:
            parsed_versions.append(
                {
                    "version_number": v["version_number"],
                    "approval_status": v["approval_status"],
                    "reviewer_name": v["reviewer_name"],
                    "approval_notes": v["approval_notes"],
                    "approved_at": v["approved_at"],
                    "sent_at": v["sent_at"],
                    "model_used": v["model_used"],
                    "latency_ms": v["latency_ms"],
                    "cost_usd": v["cost_usd"],
                    "created_at": v["created_at"],
                    "extraction": json.loads(v["extraction_json"]),
                    "scope": json.loads(v["scope_json"]),
                    "estimate": json.loads(v["estimate_json"]),
                    "proposal": json.loads(v["proposal_json"]),
                    "change_report": (
                        json.loads(v["change_report_json"])
                        if v["change_report_json"]
                        else None
                    ),
                }
            )
        return {
            "project": dict(proj),
            "versions": parsed_versions,
            "audit_logs": [dict(a) for a in audits],
        }

    @app.post("/api/projects", status_code=201)
    async def create_project(body: ProjectCreateRequest) -> dict:
        if not llm.is_live_configured and settings.llm_mode != "mock":
            raise HTTPException(
                status_code=503,
                detail="GEMINI_API_KEY not configured in .env — cannot run live Gemini scope pipeline.",
            )
        return await run_initial_meeting_pipeline(
            db=db,
            settings=settings,
            kb_client=kb_client,
            llm=llm,
            project_name=body.name,
            client_name=body.client_name,
            transcript_text=body.transcript_text,
            meeting_label=body.meeting_label,
            meeting_date=body.meeting_date,
            model=body.model,
        )

    @app.post("/api/projects/{project_id}/followup")
    async def process_followup(project_id: str, body: FollowUpRequest) -> dict:
        if not llm.is_live_configured and settings.llm_mode != "mock":
            raise HTTPException(
                status_code=503,
                detail="GEMINI_API_KEY not configured in .env — cannot run follow-up diff.",
            )
        try:
            return await run_followup_meeting_pipeline(
                db=db,
                settings=settings,
                kb_client=kb_client,
                llm=llm,
                project_id=project_id,
                transcript_text=body.transcript_text,
                meeting_label=body.meeting_label,
                meeting_date=body.meeting_date,
                model=body.model,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Project not found")

    @app.post("/api/projects/{project_id}/versions/{version_number}/approve")
    async def review_version(
        project_id: str, version_number: int, body: ApprovalRequest
    ) -> dict:
        now = utc_now()
        with db.connection() as conn:
            ver = conn.execute(
                "SELECT * FROM project_versions WHERE project_id = ? AND version_number = ?",
                (project_id, version_number),
            ).fetchone()
            if not ver:
                raise HTTPException(status_code=404, detail="Project version not found")

            conn.execute(
                """
                UPDATE project_versions
                SET approval_status = ?, reviewer_name = ?, approval_notes = ?, approved_at = ?
                WHERE project_id = ? AND version_number = ?
                """,
                (
                    body.decision,
                    body.reviewer_name,
                    body.notes,
                    now,
                    project_id,
                    version_number,
                ),
            )
            if body.decision == "approved":
                conn.execute(
                    "UPDATE projects SET approved_version = ?, updated_at = ? WHERE id = ?",
                    (version_number, now, project_id),
                )

        db.log_audit(
            project_id,
            version_number,
            f"version_{body.decision}",
            body.reviewer_name,
            body.notes or body.decision,
        )
        return {
            "project_id": project_id,
            "version_number": version_number,
            "approval_status": body.decision,
            "reviewer_name": body.reviewer_name,
            "approved_at": now,
        }

    @app.post("/api/projects/{project_id}/versions/{version_number}/send")
    async def send_proposal(project_id: str, version_number: int) -> dict:
        with db.connection() as conn:
            ver = conn.execute(
                "SELECT * FROM project_versions WHERE project_id = ? AND version_number = ?",
                (project_id, version_number),
            ).fetchone()
            if not ver:
                raise HTTPException(status_code=404, detail="Project version not found")
            if ver["approval_status"] != "approved":
                raise HTTPException(
                    status_code=409,
                    detail="Human approval is required before a proposal can be sent to the client.",
                )
            now = utc_now()
            conn.execute(
                "UPDATE project_versions SET sent_at = ? WHERE project_id = ? AND version_number = ?",
                (now, project_id, version_number),
            )

        db.log_audit(
            project_id, version_number, "proposal_sent", "system", "Dispatched approved proposal"
        )
        return {
            "project_id": project_id,
            "version_number": version_number,
            "sent_at": now,
            "delivery": "simulated",
        }

    static_index = Path(__file__).resolve().parent / "static" / "index.html"

    @app.get("/", include_in_schema=False)
    @app.get("/ui", include_in_schema=False)
    async def serve_ui():
        if static_index.is_file():
            return FileResponse(static_index)
        return JSONResponse({"message": "Meeting to Scope API running. See /docs."})

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    cfg = get_settings()
    uvicorn.run("app.main:app", host="127.0.0.1", port=cfg.port, reload=False)
