"""FastAPI entrypoint for the shared Knowledge Brain service."""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.config import Settings, get_settings
from app.db import KnowledgeDB, utc_now
from app.llm import GeminiClient
from app.models import (
    EscalationCreateRequest,
    EscalationRecord,
    EscalationResolveRequest,
    IngestionRunRequest,
    IngestionStatusResponse,
    QueryRequest,
    QueryResponse,
)
from app.rag import KnowledgeRAG
from ingestion.crawler import IngestionRunner
from ingestion.scheduler import daily_sync_loop
from retrieval.embeddings import embed_text
from retrieval.store import RetrievalStore


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    settings = custom_settings or get_settings()
    db = KnowledgeDB(settings.db_path)
    llm = GeminiClient(settings)
    store = RetrievalStore(db)
    rag = KnowledgeRAG(db, store, llm, settings)
    runner = IngestionRunner(db, settings, llm)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Load seed articles only if DB is completely empty so fresh clone works immediately.
        with db.connection() as conn:
            count = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
        if count == 0:
            runner.ingest_seed_articles()

        sync_task = asyncio.create_task(
            daily_sync_loop(runner, settings.daily_sync_hours)
        )
        try:
            yield
        finally:
            sync_task.cancel()

    app = FastAPI(
        title="AI Tech Consultant — Knowledge Brain API",
        version="1.0.0",
        description="Shared multimodal RAG, daily sitemap sync, and human escalation API.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _verify_api_key(x_api_key: str | None) -> None:
        if settings.api_key and x_api_key and x_api_key != settings.api_key:
            raise HTTPException(status_code=401, detail="Invalid X-API-Key")

    @app.get("/health")
    async def health() -> dict:
        with db.connection() as conn:
            articles = conn.execute(
                "SELECT COUNT(*) FROM articles WHERE status = 'active'"
            ).fetchone()[0]
            chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            open_esc = conn.execute(
                "SELECT COUNT(*) FROM escalations WHERE status = 'open'"
            ).fetchone()[0]
        return {
            "status": "ok",
            "service": "knowledge-brain",
            "gemini_configured": llm.is_live_configured,
            "llm_mode": settings.llm_mode,
            "active_articles": articles,
            "total_chunks": chunks,
            "open_escalations": open_esc,
        }

    @app.post("/query", response_model=QueryResponse)
    async def query_knowledge(
        body: QueryRequest, x_api_key: str | None = Header(default=None)
    ) -> QueryResponse:
        _verify_api_key(x_api_key)
        return await rag.answer(body)

    @app.post("/ingestion/run")
    async def run_ingestion(
        body: IngestionRunRequest, x_api_key: str | None = Header(default=None)
    ) -> dict:
        _verify_api_key(x_api_key)
        if runner.active_job_id:
            raise HTTPException(
                status_code=409,
                detail=f"Ingestion job {runner.active_job_id} is already running",
            )
        return await runner.run_job(
            mode=body.mode,
            max_pages=body.max_pages,
            process_images=body.process_images,
        )

    @app.get("/ingestion/status", response_model=IngestionStatusResponse)
    async def ingestion_status() -> IngestionStatusResponse:
        with db.connection() as conn:
            last_row = conn.execute(
                "SELECT * FROM crawl_jobs ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
            manifest_rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM ingestion_manifest GROUP BY status"
            ).fetchall()
            active_articles = conn.execute(
                "SELECT COUNT(*) FROM articles WHERE status = 'active'"
            ).fetchone()[0]
            removed_articles = conn.execute(
                "SELECT COUNT(*) FROM articles WHERE status = 'removed'"
            ).fetchone()[0]
            total_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            total_images = conn.execute("SELECT COUNT(*) FROM images").fetchone()[0]

        return IngestionStatusResponse(
            active_job_id=runner.active_job_id,
            last_job=dict(last_row) if last_row else None,
            manifest_counts={r["status"]: r["cnt"] for r in manifest_rows},
            active_articles=active_articles,
            removed_articles=removed_articles,
            total_chunks=total_chunks,
            total_images=total_images,
        )

    @app.get("/articles")
    async def list_articles(
        status: str = Query(default="active"), limit: int = Query(default=50, le=200)
    ) -> list[dict]:
        with db.connection() as conn:
            rows = conn.execute(
                """
                SELECT id, url, title, category, folder, status, updated_at
                FROM articles
                WHERE status = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (status, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    @app.get("/escalations", response_model=list[EscalationRecord])
    async def list_escalations(status: str | None = None) -> list[EscalationRecord]:
        with db.connection() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM escalations WHERE status = ? ORDER BY created_at DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM escalations ORDER BY created_at DESC"
                ).fetchall()
        return [EscalationRecord(**dict(r)) for r in rows]

    @app.post("/escalations", response_model=EscalationRecord, status_code=201)
    async def create_escalation(
        body: EscalationCreateRequest, x_api_key: str | None = Header(default=None)
    ) -> EscalationRecord:
        _verify_api_key(x_api_key)
        esc_id = f"esc-{uuid.uuid4().hex[:8]}"
        now = utc_now()
        with db.connection() as conn:
            conn.execute(
                """
                INSERT INTO escalations (id, question, context, retrieved_summary, reason, status, created_at)
                VALUES (?, ?, ?, '', ?, 'open', ?)
                """,
                (esc_id, body.question, body.context or "", body.reason, now),
            )
            row = conn.execute(
                "SELECT * FROM escalations WHERE id = ?", (esc_id,)
            ).fetchone()
        return EscalationRecord(**dict(row))

    @app.post("/escalations/{escalation_id}/resolve", response_model=EscalationRecord)
    async def resolve_escalation(
        escalation_id: str,
        body: EscalationResolveRequest,
        x_api_key: str | None = Header(default=None),
    ) -> EscalationRecord:
        _verify_api_key(x_api_key)
        now = utc_now()
        expires_at = ""
        if body.expires_days:
            expires_at = (
                datetime.now(timezone.utc) + timedelta(days=body.expires_days)
            ).isoformat()

        with db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM escalations WHERE id = ?", (escalation_id,)
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Escalation not found")

            conn.execute(
                """
                UPDATE escalations
                SET status = 'resolved', resolved_at = ?, expert_name = ?,
                    expert_answer = ?, supporting_url = ?, expires_at = ?
                WHERE id = ?
                """,
                (
                    now,
                    body.expert_name,
                    body.expert_answer,
                    body.supporting_url or "",
                    expires_at,
                    escalation_id,
                ),
            )

            # Deactivate older expert versions for the same escalation before storing the new one.
            prev_ver = conn.execute(
                "SELECT COALESCE(MAX(version), 0) FROM expert_knowledge WHERE escalation_id = ?",
                (escalation_id,),
            ).fetchone()[0]
            conn.execute(
                "UPDATE expert_knowledge SET active = 0 WHERE escalation_id = ?",
                (escalation_id,),
            )
            emb = embed_text(f"{row['question']}\n{body.expert_answer}")
            conn.execute(
                """
                INSERT INTO expert_knowledge
                (id, escalation_id, question_text, answer, supporting_url, scope_note, version, active, expires_at, embedding_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                """,
                (
                    f"ek-{uuid.uuid4().hex[:8]}",
                    escalation_id,
                    row["question"],
                    body.expert_answer,
                    body.supporting_url or "",
                    body.scope_note or "",
                    int(prev_ver) + 1,
                    expires_at,
                    json.dumps(emb),
                    now,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM escalations WHERE id = ?", (escalation_id,)
            ).fetchone()
        return EscalationRecord(**dict(updated))

    @app.get("/metrics")
    async def metrics() -> dict:
        with db.connection() as conn:
            rows = conn.execute(
                """
                SELECT model, status, COUNT(*) AS count,
                       ROUND(AVG(latency_ms), 1) AS avg_latency_ms,
                       ROUND(SUM(cost_usd), 6) AS total_cost_usd
                FROM query_logs
                GROUP BY model, status
                """
            ).fetchall()
        return {"query_summary": [dict(r) for r in rows]}

    static_index = Path(__file__).resolve().parent / "static" / "index.html"

    @app.get("/", include_in_schema=False)
    @app.get("/ui", include_in_schema=False)
    async def serve_ui():
        if static_index.is_file():
            return FileResponse(static_index)
        return JSONResponse({"message": "Knowledge Brain API is running. See /docs."})

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    cfg = get_settings()
    uvicorn.run("app.main:app", host="127.0.0.1", port=cfg.port, reload=False)
