"""Sitemap XML parser, URL validator, deduplicator, and manifest diff."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

import httpx

from app.db import KnowledgeDB


@dataclass
class SitemapEntry:
    url: str
    lastmod: str = ""


@dataclass
class SitemapDiff:
    new_entries: list[SitemapEntry]
    changed_entries: list[SitemapEntry]
    unchanged_urls: list[str]
    removed_urls: list[str]


def _is_valid_article_url(url: str) -> bool:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    # Brilliant Directories solution center articles live under /support/solutions/articles/
    # When crawling another help center, accept any non-empty path.
    if "brilliantdirectories.com" in parsed.netloc:
        return "/support/solutions/articles/" in parsed.path
    return True


def parse_sitemap_xml(xml_text: str) -> tuple[list[SitemapEntry], list[str]]:
    """Return (article_entries, nested_sitemap_urls) from a sitemap XML payload."""
    root = ET.fromstring(xml_text)
    entries: list[SitemapEntry] = []
    nested_sitemaps: list[str] = []
    seen_urls: set[str] = set()

    for elem in root.iter():
        tag = elem.tag.split("}")[-1].lower()
        if tag == "sitemap":
            loc = ""
            for child in elem:
                if child.tag.split("}")[-1].lower() == "loc" and child.text:
                    loc = child.text.strip()
            if loc:
                nested_sitemaps.append(loc)
        elif tag == "url":
            loc = ""
            lastmod = ""
            for child in elem:
                cname = child.tag.split("}")[-1].lower()
                if cname == "loc" and child.text:
                    loc = child.text.strip()
                elif cname == "lastmod" and child.text:
                    lastmod = child.text.strip()
            if loc and loc not in seen_urls and _is_valid_article_url(loc):
                seen_urls.add(loc)
                entries.append(SitemapEntry(url=loc, lastmod=lastmod))

    return entries, nested_sitemaps


async def fetch_sitemap_entries(sitemap_url: str, timeout: float = 20.0) -> list[SitemapEntry]:
    """Download sitemap (and any child sitemaps) and return deduplicated entries."""
    all_entries: list[SitemapEntry] = []
    seen_urls: set[str] = set()
    to_fetch = [sitemap_url]
    visited_sitemaps: set[str] = set()

    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": "BusinessLabs-KnowledgeBrain/1.0 (+polite-crawler)"},
    ) as client:
        while to_fetch:
            current = to_fetch.pop(0)
            if current in visited_sitemaps:
                continue
            visited_sitemaps.add(current)

            resp = await client.get(current)
            resp.raise_for_status()
            entries, nested = parse_sitemap_xml(resp.text)
            for ns in nested:
                if ns not in visited_sitemaps:
                    to_fetch.append(ns)
            for entry in entries:
                if entry.url not in seen_urls:
                    seen_urls.add(entry.url)
                    all_entries.append(entry)

    return all_entries


def diff_sitemap_against_manifest(
    db: KnowledgeDB, entries: list[SitemapEntry]
) -> SitemapDiff:
    """Compare live sitemap URLs/timestamps against the saved manifest."""
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT url, lastmod, status, origin FROM ingestion_manifest"
        ).fetchall()

    existing = {r["url"]: dict(r) for r in rows}
    live_urls = {e.url for e in entries}

    new_entries: list[SitemapEntry] = []
    changed_entries: list[SitemapEntry] = []
    unchanged_urls: list[str] = []

    for entry in entries:
        prev = existing.get(entry.url)
        if not prev:
            new_entries.append(entry)
        elif prev["status"] in ("pending", "failed", "removed"):
            changed_entries.append(entry)
        elif entry.lastmod and prev["lastmod"] and entry.lastmod != prev["lastmod"]:
            changed_entries.append(entry)
        else:
            unchanged_urls.append(entry.url)

    removed_urls = [
        url
        for url, row in existing.items()
        if url not in live_urls and row["status"] != "removed" and row.get("origin", "sitemap") == "sitemap"
    ]

    return SitemapDiff(
        new_entries=new_entries,
        changed_entries=changed_entries,
        unchanged_urls=unchanged_urls,
        removed_urls=removed_urls,
    )
