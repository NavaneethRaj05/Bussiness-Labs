"""Section-aware document chunker preserving headings, table headers, and image links."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from retrieval.embeddings import embed_text


@dataclass
class SectionBlock:
    heading: str
    body: str
    image_urls: list[str]


HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")
IMG_REF_RE = re.compile(r"\[Image:\s*(https?://[^\]]+?)\s*(?:\||])")


def split_sections(markdown_body: str, fallback_title: str) -> list[SectionBlock]:
    """Split normalized markdown into sections at heading boundaries."""
    sections: list[SectionBlock] = []
    current_heading = fallback_title
    buffer: list[str] = []

    for line in markdown_body.splitlines():
        match = HEADING_RE.match(line.strip())
        if match:
            text = "\n".join(buffer).strip()
            if text:
                sections.append(
                    SectionBlock(
                        heading=current_heading,
                        body=text,
                        image_urls=IMG_REF_RE.findall(text),
                    )
                )
            current_heading = match.group(2).strip() or fallback_title
            buffer = []
        else:
            buffer.append(line)

    tail = "\n".join(buffer).strip()
    if tail:
        sections.append(
            SectionBlock(
                heading=current_heading,
                body=tail,
                image_urls=IMG_REF_RE.findall(tail),
            )
        )
    return sections


def _split_long_section(
    text: str, max_words: int = 260, overlap_words: int = 35
) -> list[str]:
    """Split oversized sections by paragraph while keeping markdown table headers intact."""
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    if not paragraphs:
        return []

    chunks: list[str] = []
    current: list[str] = []
    current_words = 0

    for para in paragraphs:
        p_words = len(para.split())
        # Split oversized markdown tables while repeating the header row on each piece.
        if para.startswith("|") and p_words > max_words:
            lines = para.splitlines()
            if len(lines) >= 3 and lines[1].replace(" ", "").startswith("|---"):
                header = "\n".join(lines[:2])
                rows = lines[2:]
                batch: list[str] = [header]
                batch_words = len(header.split())
                for row in rows:
                    rw = len(row.split())
                    if batch_words + rw > max_words and len(batch) > 2:
                        chunks.append("\n".join(batch))
                        batch = [header, row]
                        batch_words = len(header.split()) + rw
                    else:
                        batch.append(row)
                        batch_words += rw
                if len(batch) > 2:
                    chunks.append("\n".join(batch))
                continue

        if current and current_words + p_words > max_words:
            chunk_text = "\n\n".join(current)
            chunks.append(chunk_text)
            tail_words = chunk_text.split()[-overlap_words:]
            overlap_str = " ".join(tail_words)
            current = [overlap_str, para] if overlap_str else [para]
            current_words = len(overlap_str.split()) + p_words
        else:
            current.append(para)
            current_words += p_words

    if current:
        chunks.append("\n\n".join(current))
    return chunks


def build_article_chunks(
    *,
    article_id: str,
    title: str,
    url: str,
    body_markdown: str,
    image_descriptions: dict[str, str] | None = None,
    max_words: int = 260,
    overlap_words: int = 35,
) -> list[dict]:
    """Build embedded chunk dicts ready for database persistence."""
    image_descriptions = image_descriptions or {}
    sections = split_sections(body_markdown, fallback_title=title)
    out: list[dict] = []
    chunk_idx = 0

    for sec in sections:
        pieces = _split_long_section(sec.body, max_words=max_words, overlap_words=overlap_words)
        for piece in pieces:
            img_notes: list[str] = []
            refs = IMG_REF_RE.findall(piece) or sec.image_urls
            for ref in refs:
                desc = image_descriptions.get(ref, "").strip()
                if desc:
                    img_notes.append(f"[Screenshot ({ref}): {desc}]")

            enriched_body = piece
            if img_notes:
                enriched_body = f"{piece}\n\n" + "\n".join(img_notes)

            full_text = f"Article: {title}\nSection: {sec.heading}\nURL: {url}\n\n{enriched_body}"
            chunk_id = hashlib.sha1(
                f"{article_id}:{chunk_idx}:{sec.heading}".encode("utf-8")
            ).hexdigest()[:16]

            out.append(
                {
                    "id": chunk_id,
                    "section_heading": sec.heading,
                    "chunk_index": chunk_idx,
                    "content": full_text,
                    "image_refs": refs,
                    "embedding": embed_text(full_text),
                    "token_count": len(full_text.split()),
                }
            )
            chunk_idx += 1

    return out
