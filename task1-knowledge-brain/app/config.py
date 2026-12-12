"""Configuration loaded from environment and optional root .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv_file() -> None:
    """Read key=value pairs from repo-root .env without overriding real env vars."""
    candidates = [
        Path.cwd() / ".env",
        Path(__file__).resolve().parents[2] / ".env",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
        break


load_dotenv_file()


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    fast_model: str = os.getenv("GEMINI_FAST_MODEL", "gemini-3.5-flash-lite")
    main_model: str = os.getenv("GEMINI_MAIN_MODEL", "gemini-3.5-flash")
    llm_mode: str = os.getenv("LLM_MODE", "gemini")
    port: int = int(os.getenv("KB_PORT", "8001"))
    api_key: str = os.getenv("KB_API_KEY", "dev-local-key")
    sitemap_url: str = os.getenv(
        "KB_SITEMAP_URL", "https://support.brilliantdirectories.com/support/sitemap.xml"
    )
    crawl_delay_sec: float = float(os.getenv("KB_CRAWL_DELAY_SEC", "0.5"))
    max_concurrent: int = int(os.getenv("KB_MAX_CONCURRENT", "3"))
    confidence_threshold: float = float(os.getenv("KB_CONFIDENCE_THRESHOLD", "0.45"))
    retrieval_min_score: float = float(os.getenv("KB_RETRIEVAL_MIN_SCORE", "0.18"))
    daily_sync_hours: float = float(os.getenv("KB_DAILY_SYNC_HOURS", "24.0"))
    data_dir: Path = Path(
        os.getenv(
            "KB_DATA_DIR",
            str(Path(__file__).resolve().parents[1] / "data"),
        )
    )

    @property
    def db_path(self) -> Path:
        return Path(os.getenv("KB_DB_PATH", str(self.data_dir / "knowledge_brain.db")))

    @property
    def images_dir(self) -> Path:
        return self.data_dir / "images"


def get_settings() -> Settings:
    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", ""),
        fast_model=os.getenv("GEMINI_FAST_MODEL", "gemini-3.5-flash-lite"),
        main_model=os.getenv("GEMINI_MAIN_MODEL", "gemini-3.5-flash"),
        llm_mode=os.getenv("LLM_MODE", "gemini"),
        port=int(os.getenv("KB_PORT", "8001")),
        api_key=os.getenv("KB_API_KEY", "dev-local-key"),
        sitemap_url=os.getenv(
            "KB_SITEMAP_URL",
            "https://support.brilliantdirectories.com/support/sitemap.xml",
        ),
        crawl_delay_sec=float(os.getenv("KB_CRAWL_DELAY_SEC", "0.5")),
        max_concurrent=int(os.getenv("KB_MAX_CONCURRENT", "3")),
        confidence_threshold=float(os.getenv("KB_CONFIDENCE_THRESHOLD", "0.45")),
        retrieval_min_score=float(os.getenv("KB_RETRIEVAL_MIN_SCORE", "0.18")),
        daily_sync_hours=float(os.getenv("KB_DAILY_SYNC_HOURS", "24.0")),
        data_dir=Path(
            os.getenv(
                "KB_DATA_DIR",
                str(Path(__file__).resolve().parents[1] / "data"),
            )
        ),
    )
