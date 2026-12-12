"""SQLite storage layer for articles, chunks, FTS5 index, manifest, images, and escalations."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS articles (
    id TEXT PRIMARY KEY,
    url TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    category TEXT DEFAULT '',
    folder TEXT DEFAULT '',
    lastmod TEXT DEFAULT '',
    content_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    body_markdown TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS article_revisions (
    revision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    title TEXT NOT NULL,
    body_markdown TEXT NOT NULL,
    saved_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    section_heading TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    content TEXT NOT NULL,
    image_refs_json TEXT NOT NULL DEFAULT '[]',
    embedding_json TEXT NOT NULL,
    token_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED,
    article_id UNINDEXED,
    title,
    section_heading,
    content
);

CREATE TABLE IF NOT EXISTS images (
    id TEXT PRIMARY KEY,
    article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    image_url TEXT NOT NULL,
    local_path TEXT DEFAULT '',
    alt_text TEXT DEFAULT '',
    surrounding_text TEXT DEFAULT '',
    vision_description TEXT DEFAULT '',
    uncertainty_note TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingestion_manifest (
    url TEXT PRIMARY KEY,
    lastmod TEXT DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'sitemap',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT DEFAULT '',
    content_hash TEXT DEFAULT '',
    last_crawled_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS crawl_jobs (
    id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL,
    added_count INTEGER NOT NULL DEFAULT 0,
    updated_count INTEGER NOT NULL DEFAULT 0,
    removed_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    skipped_count INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    finished_at TEXT DEFAULT '',
    notes TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS escalations (
    id TEXT PRIMARY KEY,
    question TEXT NOT NULL,
    context TEXT DEFAULT '',
    retrieved_summary TEXT DEFAULT '',
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    resolved_at TEXT DEFAULT '',
    expert_name TEXT DEFAULT '',
    expert_answer TEXT DEFAULT '',
    supporting_url TEXT DEFAULT '',
    expires_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS expert_knowledge (
    id TEXT PRIMARY KEY,
    escalation_id TEXT NOT NULL REFERENCES escalations(id),
    question_text TEXT NOT NULL,
    answer TEXT NOT NULL,
    supporting_url TEXT DEFAULT '',
    scope_note TEXT DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT DEFAULT '',
    embedding_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS query_logs (
    id TEXT PRIMARY KEY,
    question TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL,
    confidence REAL NOT NULL,
    latency_ms INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL
);
"""


class KnowledgeDB:
    """Thin wrapper around SQLite connections and schema initialization."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def upsert_article_with_chunks(
        self,
        *,
        article_id: str,
        url: str,
        title: str,
        category: str,
        folder: str,
        lastmod: str,
        content_hash: str,
        body_markdown: str,
        chunks: list[dict],
        images: list[dict],
    ) -> str:
        """Insert or update an article, snapshots previous revision, replaces chunks atomically."""
        now = utc_now()
        with self.connection() as conn:
            existing = conn.execute(
                "SELECT id, content_hash, title, body_markdown, status FROM articles WHERE url = ?",
                (url,),
            ).fetchone()

            action = "added"
            if existing:
                if existing["content_hash"] == content_hash and existing["status"] == "active":
                    return "unchanged"
                conn.execute(
                    """
                    INSERT INTO article_revisions (article_id, content_hash, title, body_markdown, saved_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        existing["id"],
                        existing["content_hash"],
                        existing["title"],
                        existing["body_markdown"],
                        now,
                    ),
                )
                article_id = existing["id"]
                action = "updated"

            conn.execute(
                """
                INSERT INTO articles (id, url, title, category, folder, lastmod, content_hash, status, body_markdown, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    title = excluded.title,
                    category = excluded.category,
                    folder = excluded.folder,
                    lastmod = excluded.lastmod,
                    content_hash = excluded.content_hash,
                    status = 'active',
                    body_markdown = excluded.body_markdown,
                    updated_at = excluded.updated_at
                """,
                (article_id, url, title, category, folder, lastmod, content_hash, body_markdown, now),
            )

            # Remove stale chunks & FTS rows before re-inserting so edits never duplicate chunks.
            conn.execute("DELETE FROM chunks_fts WHERE article_id = ?", (article_id,))
            conn.execute("DELETE FROM chunks WHERE article_id = ?", (article_id,))
            conn.execute("DELETE FROM images WHERE article_id = ?", (article_id,))

            for chunk in chunks:
                conn.execute(
                    """
                    INSERT INTO chunks (id, article_id, section_heading, chunk_index, content, image_refs_json, embedding_json, token_count, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chunk["id"],
                        article_id,
                        chunk["section_heading"],
                        chunk["chunk_index"],
                        chunk["content"],
                        json.dumps(chunk.get("image_refs", [])),
                        json.dumps(chunk["embedding"]),
                        chunk.get("token_count", len(chunk["content"].split())),
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO chunks_fts (chunk_id, article_id, title, section_heading, content)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        chunk["id"],
                        article_id,
                        title,
                        chunk["section_heading"],
                        chunk["content"],
                    ),
                )

            for img in images:
                conn.execute(
                    """
                    INSERT INTO images (id, article_id, image_url, local_path, alt_text, surrounding_text, vision_description, uncertainty_note, status, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        img["id"],
                        article_id,
                        img["image_url"],
                        img.get("local_path", ""),
                        img.get("alt_text", ""),
                        img.get("surrounding_text", ""),
                        img.get("vision_description", ""),
                        img.get("uncertainty_note", ""),
                        img.get("status", "ready"),
                        now,
                    ),
                )

            return action

    def deactivate_article(self, url: str) -> bool:
        """Mark removed article inactive and drop its searchable chunks."""
        now = utc_now()
        with self.connection() as conn:
            row = conn.execute("SELECT id, status FROM articles WHERE url = ?", (url,)).fetchone()
            if not row or row["status"] == "removed":
                return False
            article_id = row["id"]
            conn.execute(
                "UPDATE articles SET status = 'removed', updated_at = ? WHERE id = ?",
                (now, article_id),
            )
            conn.execute("DELETE FROM chunks_fts WHERE article_id = ?", (article_id,))
            conn.execute("DELETE FROM chunks WHERE article_id = ?", (article_id,))
            conn.execute(
                "UPDATE ingestion_manifest SET status = 'removed', last_crawled_at = ? WHERE url = ?",
                (now, url),
            )
            return True

    def rollback_article(self, article_id: str) -> bool:
        """Restore the most recent prior revision of an article if ingestion corrupted content."""
        with self.connection() as conn:
            rev = conn.execute(
                """
                SELECT * FROM article_revisions
                WHERE article_id = ?
                ORDER BY revision_id DESC
                LIMIT 1
                """,
                (article_id,),
            ).fetchone()
            if not rev:
                return False
            conn.execute(
                """
                UPDATE articles
                SET content_hash = ?, title = ?, body_markdown = ?, status = 'active', updated_at = ?
                WHERE id = ?
                """,
                (rev["content_hash"], rev["title"], rev["body_markdown"], utc_now(), article_id),
            )
            return True
