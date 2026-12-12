"""Configuration for the Meeting to Scope service."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv_file() -> None:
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
    port: int = int(os.getenv("SCOPE_PORT", "8002"))
    knowledge_brain_url: str = os.getenv(
        "KNOWLEDGE_BRAIN_URL", "http://127.0.0.1:8001"
    ).rstrip("/")
    knowledge_api_key: str = os.getenv("KB_API_KEY", "dev-local-key")
    hourly_rate: float = float(os.getenv("SCOPE_HOURLY_RATE", "85.0"))
    currency: str = os.getenv("SCOPE_CURRENCY", "USD")
    tax_rate: float = float(os.getenv("SCOPE_TAX_RATE", "0.0"))
    data_dir: Path = Path(
        os.getenv(
            "SCOPE_DATA_DIR",
            str(Path(__file__).resolve().parents[1] / "data"),
        )
    )

    @property
    def db_path(self) -> Path:
        return Path(os.getenv("SCOPE_DB_PATH", str(self.data_dir / "scope_builder.db")))


def get_settings() -> Settings:
    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", ""),
        fast_model=os.getenv("GEMINI_FAST_MODEL", "gemini-3.5-flash-lite"),
        main_model=os.getenv("GEMINI_MAIN_MODEL", "gemini-3.5-flash"),
        llm_mode=os.getenv("LLM_MODE", "gemini"),
        port=int(os.getenv("SCOPE_PORT", "8002")),
        knowledge_brain_url=os.getenv(
            "KNOWLEDGE_BRAIN_URL", "http://127.0.0.1:8001"
        ).rstrip("/"),
        knowledge_api_key=os.getenv("KB_API_KEY", "dev-local-key"),
        hourly_rate=float(os.getenv("SCOPE_HOURLY_RATE", "85.0")),
        currency=os.getenv("SCOPE_CURRENCY", "USD"),
        tax_rate=float(os.getenv("SCOPE_TAX_RATE", "0.0")),
        data_dir=Path(
            os.getenv(
                "SCOPE_DATA_DIR",
                str(Path(__file__).resolve().parents[1] / "data"),
            )
        ),
    )
