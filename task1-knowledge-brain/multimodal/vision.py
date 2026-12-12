"""Download article screenshots safely and extract searchable UI descriptions."""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.config import Settings
from app.llm import GeminiClient
from ingestion.parser import ExtractedImage


async def process_article_images(
    *,
    images: list[ExtractedImage],
    article_title: str,
    settings: Settings,
    llm: GeminiClient,
    max_images_per_article: int = 5,
) -> list[dict]:
    """Fetch images, filter tiny icons, and run Claude Vision when enabled."""
    settings.images_dir.mkdir(parents=True, exist_ok=True)
    processed: list[dict] = []

    if not images:
        return processed

    async with httpx.AsyncClient(
        timeout=15.0,
        follow_redirects=True,
        headers={"User-Agent": "BusinessLabs-KnowledgeBrain/1.0"},
    ) as client:
        for img in images[:max_images_per_article]:
            record = {
                "id": img.id,
                "image_url": img.image_url,
                "local_path": "",
                "alt_text": img.alt_text,
                "surrounding_text": img.surrounding_text,
                "vision_description": "",
                "uncertainty_note": "",
                "status": "skipped",
            }
            try:
                parsed = urlparse(img.image_url)
                if parsed.scheme not in ("http", "https"):
                    processed.append(record)
                    continue

                resp = await client.get(img.image_url)
                if resp.status_code != 200 or len(resp.content) < 4096:
                    # Skip missing images or tiny spacer/icon assets (<4 KB)
                    record["uncertainty_note"] = "Skipped small or unreachable asset"
                    processed.append(record)
                    continue

                ext = Path(parsed.path).suffix.lower()
                if ext not in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                    ext = ".png"
                fname = f"{hashlib.sha1(img.image_url.encode('utf-8')).hexdigest()[:16]}{ext}"
                local_path = settings.images_dir / fname
                local_path.write_bytes(resp.content)
                record["local_path"] = str(local_path)

                if llm.is_live_configured or settings.llm_mode == "mock":
                    desc, uncertainty = await llm.describe_image(
                        image_path=local_path,
                        article_title=article_title,
                        surrounding_text=img.surrounding_text,
                    )
                    record["vision_description"] = desc
                    record["uncertainty_note"] = uncertainty
                    record["status"] = "described" if desc else "downloaded_only"
                else:
                    record["vision_description"] = img.alt_text or "Screenshot saved (vision key pending)"
                    record["uncertainty_note"] = "GEMINI_API_KEY not configured for vision extraction"
                    record["status"] = "downloaded_only"
            except Exception as exc:
                record["uncertainty_note"] = f"Image fetch error: {exc}"
                record["status"] = "failed"

            processed.append(record)

    return processed
