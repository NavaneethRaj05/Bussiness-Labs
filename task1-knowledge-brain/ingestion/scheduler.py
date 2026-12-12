"""Daily background scheduler that checks the sitemap for incremental changes."""

from __future__ import annotations

import asyncio
import logging

from ingestion.crawler import IngestionRunner

logger = logging.getLogger(__name__)


async def daily_sync_loop(runner: IngestionRunner, interval_hours: float) -> None:
    """Wait interval_hours between incremental sitemap sync runs."""
    interval_sec = max(interval_hours * 3600.0, 60.0)
    while True:
        await asyncio.sleep(interval_sec)
        try:
            report = await runner.run_job(mode="incremental", process_images=True)
            logger.info("Daily knowledge sync completed: %s", report)
        except Exception as exc:
            logger.warning("Daily knowledge sync error: %s", exc)
