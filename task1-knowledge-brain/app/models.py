"""Pydantic contracts for the Knowledge Brain HTTP API."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=2000)
    context: str | None = Field(default=None, max_length=2000)
    top_k: int = Field(default=6, ge=1, le=20)
    retrieval_mode: Literal["hybrid", "vector", "keyword"] = "hybrid"
    model: str | None = None
    auto_escalate: bool = True


class SourceCitation(BaseModel):
    article_id: str
    title: str
    url: str
    section: str
    relevance: float
    excerpt: str


class ImageReference(BaseModel):
    image_id: str
    article_url: str
    image_url: str
    description: str
    uncertainty: str | None = None


class QueryResponse(BaseModel):
    request_id: str
    answer: str
    status: Literal["answered", "insufficient_evidence", "llm_unavailable"]
    sources: list[SourceCitation] = Field(default_factory=list)
    images: list[ImageReference] = Field(default_factory=list)
    confidence: float = Field(..., ge=0.0, le=1.0)
    needs_human: bool
    escalation_id: str | None = None
    model_used: str | None = None
    latency_ms: int
    cost_usd: float = 0.0
    notes: str | None = None


class IngestionRunRequest(BaseModel):
    mode: Literal["full", "incremental", "seed"] = "incremental"
    max_pages: int | None = Field(default=None, ge=1, le=5000)
    process_images: bool = True


class IngestionStatusResponse(BaseModel):
    active_job_id: str | None = None
    last_job: dict | None = None
    manifest_counts: dict[str, int] = Field(default_factory=dict)
    active_articles: int = 0
    removed_articles: int = 0
    total_chunks: int = 0
    total_images: int = 0


class EscalationCreateRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=2000)
    context: str | None = None
    reason: str = Field(default="Insufficient documentation evidence", max_length=500)


class EscalationResolveRequest(BaseModel):
    expert_name: str = Field(..., min_length=2, max_length=120)
    expert_answer: str = Field(..., min_length=5, max_length=4000)
    supporting_url: str | None = None
    scope_note: str | None = Field(
        default="Verified for general product behavior", max_length=500
    )
    expires_days: int | None = Field(default=None, ge=1, le=730)


class EscalationRecord(BaseModel):
    id: str
    question: str
    context: str | None
    retrieved_summary: str | None
    reason: str
    status: Literal["open", "resolved"]
    created_at: str
    resolved_at: str | None = None
    expert_name: str | None = None
    expert_answer: str | None = None
    supporting_url: str | None = None
    expires_at: str | None = None
