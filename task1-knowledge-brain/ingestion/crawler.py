"""Polite, checkpointed async crawler with retries, rate limiting, and seed loader."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

import httpx

from app.config import Settings
from app.db import KnowledgeDB, utc_now
from app.llm import GeminiClient
from ingestion.parser import parse_article_html
from ingestion.sitemap import (
    SitemapEntry,
    diff_sitemap_against_manifest,
    fetch_sitemap_entries,
)
from multimodal.vision import process_article_images
from retrieval.chunker import build_article_chunks


class IngestionRunner:
    """Runs full, incremental, or seed ingestion jobs with per-page checkpointing."""

    def __init__(self, db: KnowledgeDB, settings: Settings, llm: GeminiClient) -> None:
        self.db = db
        self.settings = settings
        self.llm = llm
        self._active_job_id: str | None = None

    @property
    def active_job_id(self) -> str | None:
        return self._active_job_id

    async def run_job(
        self,
        *,
        mode: str = "incremental",
        max_pages: int | None = None,
        process_images: bool = True,
    ) -> dict:
        if mode == "seed":
            return self.ingest_seed_articles()

        job_id = f"job-{uuid.uuid4().hex[:10]}"
        self._active_job_id = job_id
        started_at = utc_now()

        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO crawl_jobs (id, job_type, status, started_at)
                VALUES (?, ?, 'running', ?)
                """,
                (job_id, mode, started_at),
            )

        added = updated = removed = failed = skipped = 0
        notes = ""

        try:
            entries = await fetch_sitemap_entries(self.settings.sitemap_url)
            diff = diff_sitemap_against_manifest(self.db, entries)

            for removed_url in diff.removed_urls:
                if self.db.deactivate_article(removed_url):
                    removed += 1

            if mode == "full":
                targets = entries
                skipped = 0
            else:
                targets = diff.new_entries + diff.changed_entries
                skipped = len(diff.unchanged_urls)

            # Seed manifest entries upfront as pending so a partial run can resume cleanly.
            self._register_manifest_entries(targets)
            if max_pages is not None:
                targets = targets[:max_pages]

            sem = asyncio.Semaphore(self.settings.max_concurrent)

            async with httpx.AsyncClient(
                timeout=20.0,
                follow_redirects=True,
                headers={"User-Agent": "BusinessLabs-KnowledgeBrain/1.0 (+polite-crawler)"},
            ) as client:

                async def worker(entry: SitemapEntry) -> str:
                    async with sem:
                        await asyncio.sleep(self.settings.crawl_delay_sec)
                        return await self._process_single_entry(
                            client=client,
                            entry=entry,
                            process_images=process_images,
                        )

                results = await asyncio.gather(*(worker(e) for e in targets))

            for outcome in results:
                if outcome == "added":
                    added += 1
                elif outcome == "updated":
                    updated += 1
                elif outcome == "unchanged":
                    skipped += 1
                else:
                    failed += 1

            status = "completed"
        except Exception as exc:
            status = "failed"
            notes = str(exc)
        finally:
            self._active_job_id = None

        finished_at = utc_now()
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE crawl_jobs
                SET status = ?, added_count = ?, updated_count = ?, removed_count = ?,
                    failed_count = ?, skipped_count = ?, finished_at = ?, notes = ?
                WHERE id = ?
                """,
                (status, added, updated, removed, failed, skipped, finished_at, notes, job_id),
            )

        return {
            "job_id": job_id,
            "mode": mode,
            "status": status,
            "added": added,
            "updated": updated,
            "removed": removed,
            "failed": failed,
            "skipped": skipped,
            "notes": notes,
        }

    def _register_manifest_entries(self, entries: list[SitemapEntry]) -> None:
        with self.db.connection() as conn:
            for e in entries:
                conn.execute(
                    """
                    INSERT INTO ingestion_manifest (url, lastmod, status, attempts)
                    VALUES (?, ?, 'pending', 0)
                    ON CONFLICT(url) DO UPDATE SET lastmod = excluded.lastmod
                    """,
                    (e.url, e.lastmod),
                )

    async def _process_single_entry(
        self,
        *,
        client: httpx.AsyncClient,
        entry: SitemapEntry,
        process_images: bool,
    ) -> str:
        """Fetch one page with exponential backoff and checkpoint its result."""
        html: str | None = None
        last_error = ""

        for attempt in range(3):
            try:
                resp = await client.get(entry.url)
                if resp.status_code in (404, 410):
                    # Permanent removal: stop retrying and deactivate if it existed before.
                    self.db.deactivate_article(entry.url)
                    self._mark_manifest(entry.url, entry.lastmod, "removed", attempt + 1, f"HTTP {resp.status_code}", "")
                    return "removed"
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(
                        f"HTTP {resp.status_code}", request=resp.request, response=resp
                    )
                resp.raise_for_status()
                html = resp.text
                break
            except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.NetworkError) as exc:
                last_error = str(exc)
                if attempt < 2:
                    await asyncio.sleep(1.0 * (2**attempt))
            except Exception as exc:
                last_error = str(exc)
                break

        if html is None:
            self._mark_manifest(entry.url, entry.lastmod, "failed", 1, last_error, "")
            return "failed"

        parsed = parse_article_html(html, entry.url)

        image_records: list[dict] = []
        image_desc_map: dict[str, str] = {}
        if process_images and parsed.images:
            image_records = await process_article_images(
                images=parsed.images,
                article_title=parsed.title,
                settings=self.settings,
                llm=self.llm,
            )
            image_desc_map = {
                r["image_url"]: r["vision_description"]
                for r in image_records
                if r.get("vision_description")
            }

        chunks = build_article_chunks(
            article_id=parsed.article_id,
            title=parsed.title,
            url=parsed.url,
            body_markdown=parsed.body_markdown,
            image_descriptions=image_desc_map,
        )

        outcome = self.db.upsert_article_with_chunks(
            article_id=parsed.article_id,
            url=parsed.url,
            title=parsed.title,
            category=parsed.category,
            folder=parsed.folder,
            lastmod=entry.lastmod,
            content_hash=parsed.content_hash,
            body_markdown=parsed.body_markdown,
            chunks=chunks,
            images=image_records,
        )

        self._mark_manifest(
            entry.url, entry.lastmod, "done", 1, "", parsed.content_hash
        )
        return outcome

    def _mark_manifest(
        self,
        url: str,
        lastmod: str,
        status: str,
        attempts_inc: int,
        last_error: str,
        content_hash: str,
        origin: str = "sitemap",
    ) -> None:
        now = utc_now()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO ingestion_manifest (url, lastmod, origin, status, attempts, last_error, content_hash, last_crawled_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    lastmod = excluded.lastmod,
                    origin = excluded.origin,
                    status = excluded.status,
                    attempts = ingestion_manifest.attempts + excluded.attempts,
                    last_error = excluded.last_error,
                    content_hash = CASE
                        WHEN excluded.content_hash != '' THEN excluded.content_hash
                        ELSE ingestion_manifest.content_hash
                    END,
                    last_crawled_at = excluded.last_crawled_at
                """,
                (url, lastmod, origin, status, attempts_inc, last_error, content_hash, now),
            )

    def ingest_seed_articles(self, seed_path: Path | None = None) -> dict:
        """Load offline fixture articles so tests and local demos work before crawling."""
        path = seed_path or (self.settings.data_dir / "seed_articles.json")
        if not path.is_file():
            return {"status": "failed", "notes": f"Seed file not found: {path}"}

        records = json.loads(path.read_text(encoding="utf-8"))
        added = updated = skipped = 0
        job_id = f"seed-{uuid.uuid4().hex[:8]}"
        started = utc_now()

        for item in records:
            import hashlib

            url = item["url"]
            title = item["title"]
            body = item["body_markdown"]
            content_hash = hashlib.sha256(f"{title}\n{body}".encode("utf-8")).hexdigest()
            article_id = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
            images = item.get("images", [])
            img_desc_map = {
                img["image_url"]: img.get("vision_description", "")
                for img in images
                if img.get("vision_description")
            }
            chunks = build_article_chunks(
                article_id=article_id,
                title=title,
                url=url,
                body_markdown=body,
                image_descriptions=img_desc_map,
            )
            outcome = self.db.upsert_article_with_chunks(
                article_id=article_id,
                url=url,
                title=title,
                category=item.get("category", ""),
                folder=item.get("folder", ""),
                lastmod=item.get("lastmod", ""),
                content_hash=content_hash,
                body_markdown=body,
                chunks=chunks,
                images=images,
            )
            self._mark_manifest(url, item.get("lastmod", ""), "done", 1, "", content_hash, origin="seed")
            if outcome == "added":
                added += 1
            elif outcome == "updated":
                updated += 1
            else:
                skipped += 1

        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO crawl_jobs (id, job_type, status, added_count, updated_count, skipped_count, started_at, finished_at)
                VALUES (?, 'seed', 'completed', ?, ?, ?, ?, ?)
                """,
                (job_id, added, updated, skipped, started, utc_now()),
            )

        return {
            "job_id": job_id,
            "mode": "seed",
            "status": "completed",
            "added": added,
            "updated": updated,
            "removed": 0,
            "failed": 0,
            "skipped": skipped,
        }
