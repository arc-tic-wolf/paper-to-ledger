"""Application configuration loaded from environment variables and .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    accounting_api_url: str = os.getenv("ACCOUNTING_API_URL", "http://127.0.0.1:8080").rstrip("/")
    accounting_api_key: str = os.getenv("ACCOUNTING_API_KEY", "demo-key-1234").strip()
    app_host: str = os.getenv("APP_HOST", "127.0.0.1").strip()
    app_port: int = int(os.getenv("APP_PORT", "8000"))
    invoices_dir: Path = PROJECT_ROOT / "invoices"
    state_file: Path = PROJECT_ROOT / "data" / "intake_state.json"


def get_settings() -> Settings:
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash",
        accounting_api_url=os.getenv("ACCOUNTING_API_URL", "http://localhost:8080").rstrip("/"),
        accounting_api_key=os.getenv("ACCOUNTING_API_KEY", "demo-key-1234").strip(),
        app_host=os.getenv("APP_HOST", "127.0.0.1").strip(),
        app_port=int(os.getenv("APP_PORT", "8000")),
    )
