"""Hybrid vector + SQLite FTS5 retrieval store with RRF fusion and expert-answer lookup."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from app.db import KnowledgeDB
from retrieval.embeddings import cosine_similarity, embed_text

FTS_SAFE_RE = re.compile(r"[a-zA-Z0-9]+")


@dataclass
class RetrievedChunk:
    chunk_id: str
    article_id: str
    title: str
    url: str
    section: str
    content: str
    image_refs: list[str]
    score: float
    source_type: str = "article"


def _sanitize_fts_query(query: str) -> str:
    tokens = FTS_SAFE_RE.findall(query.lower())
    # Drop ultra-short filler words so OR query focuses on meaningful terms
    keywords = [t for t in tokens if len(t) >= 2]
    if not keywords:
        return ""
    return " OR ".join(keywords[:14])


class RetrievalStore:
    """Queries article chunks and approved expert answers without duplicating logic."""

    def __init__(self, db: KnowledgeDB) -> None:
        self.db = db

    def search(
        self,
        query: str,
        *,
        top_k: int = 6,
        mode: str = "hybrid",
    ) -> list[RetrievedChunk]:
        query_vec = embed_text(query)
        vector_hits = self._vector_search(query_vec, limit=max(top_k * 3, 15))
        keyword_hits = self._fts_search(query, limit=max(top_k * 3, 15))

        if mode == "vector":
            ranked = vector_hits[:top_k]
        elif mode == "keyword":
            ranked = keyword_hits[:top_k]
        else:
            ranked = self._reciprocal_rank_fusion(vector_hits, keyword_hits, query)[:top_k]

        expert_hits = self._search_expert_knowledge(query, query_vec)
        merged = expert_hits + ranked
        merged.sort(key=lambda item: item.score, reverse=True)
        return merged[:top_k]

    def _vector_search(self, query_vec: list[float], limit: int) -> list[RetrievedChunk]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT c.id, c.article_id, c.section_heading, c.content, c.image_refs_json, c.embedding_json,
                       a.title, a.url
                FROM chunks c
                JOIN articles a ON a.id = c.article_id
                WHERE a.status = 'active'
                """
            ).fetchall()

        scored: list[RetrievedChunk] = []
        for row in rows:
            emb = json.loads(row["embedding_json"])
            sim = cosine_similarity(query_vec, emb)
            if sim <= 0.05:
                continue
            scored.append(
                RetrievedChunk(
                    chunk_id=row["id"],
                    article_id=row["article_id"],
                    title=row["title"],
                    url=row["url"],
                    section=row["section_heading"],
                    content=row["content"],
                    image_refs=json.loads(row["image_refs_json"]),
                    score=round(sim, 4),
                )
            )
        scored.sort(key=lambda c: c.score, reverse=True)
        return scored[:limit]

    def _fts_search(self, query: str, limit: int) -> list[RetrievedChunk]:
        fts_query = _sanitize_fts_query(query)
        if not fts_query:
            return []

        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT f.chunk_id, f.article_id, f.title, f.section_heading, f.content,
                       c.image_refs_json, a.url, bm25(chunks_fts) AS rank
                FROM chunks_fts f
                JOIN chunks c ON c.id = f.chunk_id
                JOIN articles a ON a.id = f.article_id
                WHERE chunks_fts MATCH ? AND a.status = 'active'
                ORDER BY rank ASC
                LIMIT ?
                """,
                (fts_query, limit),
            ).fetchall()

        out: list[RetrievedChunk] = []
        for idx, row in enumerate(rows):
            # Convert negative BM25 rank to a bounded positive score in (0, 1].
            norm_score = round(1.0 / (1.0 + idx * 0.25), 4)
            out.append(
                RetrievedChunk(
                    chunk_id=row["chunk_id"],
                    article_id=row["article_id"],
                    title=row["title"],
                    url=row["url"],
                    section=row["section_heading"],
                    content=row["content"],
                    image_refs=json.loads(row["image_refs_json"]),
                    score=norm_score,
                )
            )
        return out

    def _reciprocal_rank_fusion(
        self,
        vector_hits: list[RetrievedChunk],
        keyword_hits: list[RetrievedChunk],
        query: str,
        k: int = 60,
    ) -> list[RetrievedChunk]:
        scores: dict[str, float] = {}
        items: dict[str, RetrievedChunk] = {}

        for rank, item in enumerate(vector_hits, start=1):
            items[item.chunk_id] = item
            scores[item.chunk_id] = scores.get(item.chunk_id, 0.0) + 1.0 / (k + rank)

        for rank, item in enumerate(keyword_hits, start=1):
            items[item.chunk_id] = item
            scores[item.chunk_id] = scores.get(item.chunk_id, 0.0) + 1.0 / (k + rank)

        # Normalize fused RRF plus lexical exact-term boost into [0, 1].
        q_terms = {t for t in FTS_SAFE_RE.findall(query.lower()) if len(t) >= 3}
        vec_map = {item.chunk_id: item.score for item in vector_hits}
        max_rrf = 2.0 / (k + 1)

        fused: list[RetrievedChunk] = []
        for cid, rrf in scores.items():
            item = items[cid]
            text_lower = item.content.lower()
            overlap = (
                sum(1 for t in q_terms if t in text_lower) / max(len(q_terms), 1)
                if q_terms
                else 0.0
            )
            vec_score = vec_map.get(cid, 0.0)
            combined = 0.45 * (rrf / max_rrf) + 0.35 * vec_score + 0.20 * overlap
            fused.append(
                RetrievedChunk(
                    chunk_id=item.chunk_id,
                    article_id=item.article_id,
                    title=item.title,
                    url=item.url,
                    section=item.section,
                    content=item.content,
                    image_refs=item.image_refs,
                    score=round(min(combined, 0.99), 4),
                    source_type=item.source_type,
                )
            )
        fused.sort(key=lambda c: c.score, reverse=True)
        return fused

    def _search_expert_knowledge(
        self, query: str, query_vec: list[float]
    ) -> list[RetrievedChunk]:
        now = datetime.now(timezone.utc).isoformat()
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM expert_knowledge
                WHERE active = 1 AND (expires_at = '' OR expires_at > ?)
                """,
                (now,),
            ).fetchall()

        hits: list[RetrievedChunk] = []
        q_terms = {t for t in FTS_SAFE_RE.findall(query.lower()) if len(t) >= 3}
        for row in rows:
            emb = json.loads(row["embedding_json"])
            sim = cosine_similarity(query_vec, emb)
            q_lower = row["question_text"].lower()
            overlap = (
                sum(1 for t in q_terms if t in q_lower) / max(len(q_terms), 1)
                if q_terms
                else 0.0
            )
            score = round(0.65 * sim + 0.35 * overlap, 4)
            if score >= 0.35:
                hits.append(
                    RetrievedChunk(
                        chunk_id=f"expert-{row['id']}",
                        article_id=f"expert-{row['escalation_id']}",
                        title=f"Expert Answer (v{row['version']})",
                        url=row["supporting_url"] or "internal://expert-knowledge",
                        section=row["scope_note"] or "Human Escalation Resolution",
                        content=(
                            f"Question: {row['question_text']}\n"
                            f"Approved Expert Answer: {row['answer']}\n"
                            f"Scope Note: {row['scope_note']}"
                        ),
                        image_refs=[],
                        score=min(score + 0.12, 0.99),
                        source_type="expert",
                    )
                )
        return hits
