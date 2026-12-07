"""Single-command launcher for Paper-to-Ledger and the mock accounting API.

Usage:
    python run.py
"""

from __future__ import annotations

import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

from paper_to_ledger.config import PROJECT_ROOT, get_settings


def _is_healthy(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _ensure_accounting_api(api_url: str) -> subprocess.Popen | None:
    health_url = f"{api_url}/health"
    if _is_healthy(health_url):
        print(f"[accounting-api] Already running at {api_url}")
        return None

    script_path = PROJECT_ROOT / "accounting_api.py"
    if not script_path.exists():
        print(f"[accounting-api] Warning: {script_path} not found.", file=sys.stderr)
        return None

    print(f"[accounting-api] Starting mock accounting API from {script_path.name}...")
    proc = subprocess.Popen(
        [sys.executable, str(script_path)],
        cwd=str(PROJECT_ROOT),
    )

    for _ in range(30):
        if _is_healthy(health_url):
            print(f"[accounting-api] Ready at {api_url}")
            return proc
        time.sleep(0.2)

    print("[accounting-api] Warning: timed out waiting for /health", file=sys.stderr)
    return proc


def main() -> None:
    settings = get_settings()
    accounting_proc = _ensure_accounting_api(settings.accounting_api_url)

    ui_url = f"http://{settings.app_host}:{settings.app_port}"
    print("\n" + "=" * 64)
    print("  Paper-to-Ledger - AI Invoice Intake & Verification Workbench")
    print("=" * 64)
    print(f"  Review Workbench : {ui_url}")
    print(f"  Accounting API   : {settings.accounting_api_url}")
    print(f"  LLM Provider     : {settings.active_provider} ({settings.active_model})")
    if settings.is_llm_configured:
        print("  LLM API Key      : Configured (.env)")
    else:
        print("  LLM API Key      : NOT SET - add GEMINI_API_KEY, OPENAI_API_KEY or ANTHROPIC_API_KEY to .env")
    print("  Press Ctrl+C to stop both services.")
    print("=" * 64 + "\n")

    if "--no-browser" not in sys.argv:
        try:
            webbrowser.open(ui_url)
        except Exception:
            pass

    try:
        uvicorn.run(
            "paper_to_ledger.server:app",
            host=settings.app_host,
            port=settings.app_port,
            log_level="info",
        )
    finally:
        if accounting_proc and accounting_proc.poll() is None:
            print("\n[accounting-api] Shutting down...")
            accounting_proc.terminate()
            try:
                accounting_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                accounting_proc.kill()


if __name__ == "__main__":
    main()
