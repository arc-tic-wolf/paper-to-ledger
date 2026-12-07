"""Application configuration loaded from environment variables and .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

DEFAULT_MODELS = {
    "gemini": "gemini-3.5-flash-lite",
    "openai": "gpt-4.1-mini",
    "anthropic": "claude-sonnet-4-20250514",
}


@dataclass(frozen=True)
class Settings:
    llm_provider: str = "auto"
    gemini_api_key: str = ""
    gemini_model: str = DEFAULT_MODELS["gemini"]
    openai_api_key: str = ""
    openai_model: str = DEFAULT_MODELS["openai"]
    anthropic_api_key: str = ""
    anthropic_model: str = DEFAULT_MODELS["anthropic"]
    accounting_api_url: str = "http://127.0.0.1:8080"
    accounting_api_key: str = "demo-key-1234"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    invoices_dir: Path = PROJECT_ROOT / "invoices"
    state_file: Path = PROJECT_ROOT / "data" / "intake_state.json"

    @property
    def active_provider(self) -> str:
        choice = (self.llm_provider or "auto").strip().lower()
        if choice in ("gemini", "openai", "anthropic"):
            return choice
        if self.gemini_api_key:
            return "gemini"
        if self.openai_api_key:
            return "openai"
        if self.anthropic_api_key:
            return "anthropic"
        return "gemini"

    @property
    def active_model(self) -> str:
        provider = self.active_provider
        if provider == "openai":
            return self.openai_model
        if provider == "anthropic":
            return self.anthropic_model
        return self.gemini_model

    @property
    def is_llm_configured(self) -> bool:
        provider = self.active_provider
        if provider == "openai":
            return bool(self.openai_api_key)
        if provider == "anthropic":
            return bool(self.anthropic_api_key)
        return bool(self.gemini_api_key)


def get_settings() -> Settings:
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    return Settings(
        llm_provider=os.getenv("LLM_PROVIDER", "auto").strip().lower() or "auto",
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", DEFAULT_MODELS["gemini"]).strip() or DEFAULT_MODELS["gemini"],
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_model=os.getenv("OPENAI_MODEL", DEFAULT_MODELS["openai"]).strip() or DEFAULT_MODELS["openai"],
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
        anthropic_model=os.getenv("ANTHROPIC_MODEL", DEFAULT_MODELS["anthropic"]).strip() or DEFAULT_MODELS["anthropic"],
        accounting_api_url=os.getenv("ACCOUNTING_API_URL", "http://127.0.0.1:8080").rstrip("/"),
        accounting_api_key=os.getenv("ACCOUNTING_API_KEY", "demo-key-1234").strip(),
        app_host=os.getenv("APP_HOST", "127.0.0.1").strip(),
        app_port=int(os.getenv("APP_PORT", "8000")),
    )
