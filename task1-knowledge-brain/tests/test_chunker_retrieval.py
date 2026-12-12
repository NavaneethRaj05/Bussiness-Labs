from pathlib import Path

from app.db import KnowledgeDB
from retrieval.chunker import build_article_chunks
from retrieval.store import RetrievalStore


def test_chunker_keeps_table_headers_and_image_descriptions():
    rows = "\n".join(f"| Row {i} | Value {i} description text here |" for i in range(40))
    body = f"## Table Section\n\n| ColA | ColB |\n| --- | --- |\n{rows}\n\n[Image: https://example.com/ui.png | alt=UI]"
    chunks = build_article_chunks(
        article_id="art-1",
        title="Settings Table",
        url="https://example.com/settings",
        body_markdown=body,
        image_descriptions={"https://example.com/ui.png": "Toggle named Auto Renew is Off"},
        max_words=60,
    )
    table_chunks = [c for c in chunks if "| Row " in c["content"]]
    assert len(table_chunks) >= 2
    assert all("| ColA | ColB |" in c["content"] for c in table_chunks)
    assert any("Auto Renew is Off" in c["content"] for c in chunks)


def test_update_idempotency_and_deactivation(tmp_path: Path):
    db = KnowledgeDB(tmp_path / "kb.db")
    chunks = build_article_chunks(
        article_id="a1",
        title="Refund Policy",
        url="https://example.com/refunds",
        body_markdown="## Rules\n\nStripe supports refunds for 365 days.",
    )
    action1 = db.upsert_article_with_chunks(
        article_id="a1",
        url="https://example.com/refunds",
        title="Refund Policy",
        category="Finance",
        folder="Billing",
        lastmod="2026-01-01",
        content_hash="hash-v1",
        body_markdown="## Rules\n\nStripe supports refunds for 365 days.",
        chunks=chunks,
        images=[],
    )
    action2 = db.upsert_article_with_chunks(
        article_id="a1",
        url="https://example.com/refunds",
        title="Refund Policy",
        category="Finance",
        folder="Billing",
        lastmod="2026-01-01",
        content_hash="hash-v1",
        body_markdown="## Rules\n\nStripe supports refunds for 365 days.",
        chunks=chunks,
        images=[],
    )
    assert action1 == "added"
    assert action2 == "unchanged"

    store = RetrievalStore(db)
    hits = store.search("Stripe refunds 365 days", top_k=3)
    assert len(hits) >= 1

    # Deactivating article must hide its chunks from search.
    assert db.deactivate_article("https://example.com/refunds") is True
    hits_after = store.search("Stripe refunds 365 days", top_k=3)
    assert hits_after == []


def test_rollback_article_restores_prior_version(tmp_path: Path):
    db = KnowledgeDB(tmp_path / "kb.db")
    c1 = build_article_chunks(
        article_id="a1",
        title="Logo Guide",
        url="https://example.com/logo",
        body_markdown="Use 300x75 PNG.",
    )
    db.upsert_article_with_chunks(
        article_id="a1",
        url="https://example.com/logo",
        title="Logo Guide",
        category="Design",
        folder="Logos",
        lastmod="2026-01-01",
        content_hash="h1",
        body_markdown="Use 300x75 PNG.",
        chunks=c1,
        images=[],
    )
    c2 = build_article_chunks(
        article_id="a1",
        title="Corrupted Title",
        url="https://example.com/logo",
        body_markdown="Broken text",
    )
    db.upsert_article_with_chunks(
        article_id="a1",
        url="https://example.com/logo",
        title="Corrupted Title",
        category="Design",
        folder="Logos",
        lastmod="2026-01-02",
        content_hash="h2",
        body_markdown="Broken text",
        chunks=c2,
        images=[],
    )
    assert db.rollback_article("a1") is True
    with db.connection() as conn:
        row = conn.execute("SELECT title, content_hash FROM articles WHERE id = 'a1'").fetchone()
    assert row["title"] == "Logo Guide"
    assert row["content_hash"] == "h1"
