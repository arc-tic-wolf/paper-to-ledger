"""Pluggable multimodal invoice extractors (Gemini, OpenAI and Anthropic Claude)."""

from __future__ import annotations

import base64
import json
import mimetypes
import time
from pathlib import Path
from typing import Protocol, Tuple

import httpx
from google import genai

from paper_to_ledger.config import Settings
from paper_to_ledger.models import ExtractedInvoice, UsageMetrics

# Approximate paid-tier pricing per 1M tokens (USD) for cost visibility
PRICING_PER_M_USD: dict[str, tuple[float, float]] = {
    "gemini": (0.10, 0.40),     # Gemini 3.5 Flash-Lite
    "openai": (0.40, 1.60),     # GPT-4.1-mini
    "anthropic": (3.00, 15.00), # Claude Sonnet
}

SYSTEM_PROMPT = """\
You are a precision Japanese accounting document extraction engine.
Your job is to transcribe Japanese supplier invoices (請求書 / 御請求書) into strict JSON.

CRITICAL RULES:
1. NEVER alter or "fix" printed numbers. Copy the printed subtotal (小計), consumption tax (消費税),
   and grand total (合計 / 御請求金額) VERBATIM — even if they appear off by 1 yen or do not add up.
   Downstream deterministic accounting software will verify arithmetic.
2. MULTI-PAGE DOCUMENTS: Extract EVERY line item across ALL pages in order. Do not skip or summarize rows.
3. NEGATIVE AMOUNTS: In Japanese invoices, △ or ▲ before a number indicates a negative amount
   (e.g., 値引き △30,000 -> amount: -30000). Always output a negative integer for discounts/credits.
4. OPTIONAL LINE FIELDS: If 数量 (quantity) or 単価 (unit_price) is blank on a lump-sum line (e.g., 単位: 式),
   set quantity=null and unit_price=null. Never invent 1 or copy the amount into unit_price.
   If 単位 (unit) is blank, default to "式".
5. TAX RATES: Read each line's 税率 column (8% or 10%). If there is no per-line tax column,
   infer from the invoice's tax summary (typically 10%). Output tax_rate_percent as 8 or 10.
6. DATES: Output both the exact printed string (issue_date_raw, due_date_raw) and the ISO YYYY-MM-DD date.
   Convert Japanese Imperial era dates accurately (令和1年=2019, 令和8年=2026, 平成1年=1989).
7. QUALIFIED INVOICE NUMBER: Extract 登録番号 (e.g., T1010001000101) if present.
8. HANDWRITTEN ANNOTATIONS & STAMPS: Visually inspect the entire document for any handwritten text,
   pen cross-outs, red-ink edits, or stamps.
   - Internal receipt stamps like "受領 1/20 経理" -> category="receipt_stamp", severity="info".
   - Urgency stamps/notes like "至急" -> category="urgency_note", severity="warning".
   - ANY crossed-out or handwritten modification to bank account / transfer details (お振込先)
     -> category="bank_account_change", severity="critical".
   - ANY handwritten change to amounts, totals, quantities, or dates
     -> category="amount_or_date_edit", severity="critical".
9. Return ONLY valid JSON conforming to the schema.
"""

USER_PROMPT = (
    "Extract all structured invoice fields, every line item across all pages, "
    "exact printed totals, and any handwritten annotations or stamps from this Japanese invoice."
)


class MissingAPIKeyError(RuntimeError):
    """Raised when live extraction is requested without an active provider API key."""


class InvoiceExtractor(Protocol):
    """Common interface implemented by all multimodal LLM extraction providers."""

    provider: str
    model: str

    def extract(self, file_path: Path) -> Tuple[ExtractedInvoice, UsageMetrics]: ...


def detect_media(file_path: Path) -> tuple[str, str]:
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        return "document", "application/pdf"
    mime_type, _ = mimetypes.guess_type(str(file_path))
    if not mime_type or not mime_type.startswith("image/"):
        mime_type = "image/jpeg"
    return "image", mime_type


def _estimate_cost(provider: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = PRICING_PER_M_USD.get(provider, (0.10, 0.40))
    return round((input_tokens / 1_000_000) * in_rate + (output_tokens / 1_000_000) * out_rate, 6)


def _strip_json_fences(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


class GeminiInvoiceExtractor:
    """Extracts structured Japanese invoices using Google Gemini Interactions API."""

    provider = "gemini"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.model = settings.gemini_model

    def extract(self, file_path: Path) -> Tuple[ExtractedInvoice, UsageMetrics]:
        if not self.settings.gemini_api_key:
            raise MissingAPIKeyError(
                "GEMINI_API_KEY is not set. Add GEMINI_API_KEY, OPENAI_API_KEY or ANTHROPIC_API_KEY to .env."
            )

        content_type, mime_type = detect_media(file_path)
        b64_data = base64.b64encode(file_path.read_bytes()).decode("utf-8")

        client = genai.Client(api_key=self.settings.gemini_api_key)
        started = time.perf_counter()

        interaction = None
        last_err: Exception | None = None
        for attempt in range(4):
            try:
                interaction = client.interactions.create(
                    model=self.model,
                    system_instruction=SYSTEM_PROMPT,
                    input=[
                        {
                            "type": content_type,
                            "data": b64_data,
                            "mime_type": mime_type,
                        },
                        {"type": "text", "text": USER_PROMPT},
                    ],
                    generation_config={
                        "thinking_level": "low",
                        "temperature": 0.0,
                    },
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": ExtractedInvoice.model_json_schema(),
                    },
                    store=False,
                )
                break
            except Exception as exc:
                last_err = exc
                msg = str(exc)
                if ("429" in msg or "RESOURCE_EXHAUSTED" in msg or "503" in msg) and attempt < 3:
                    time.sleep(2 ** (attempt + 1))
                    continue
                raise

        if interaction is None:
            raise RuntimeError(f"Gemini extraction failed for {file_path.name}: {last_err}")

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        output_text = interaction.output_text
        if not output_text:
            raise RuntimeError(
                f"Gemini returned an empty response for {file_path.name} (status={getattr(interaction, 'status', 'unknown')})"
            )

        extracted = ExtractedInvoice.model_validate_json(_strip_json_fences(output_text))

        usage_obj = getattr(interaction, "usage", None)
        input_tokens = int(getattr(usage_obj, "total_input_tokens", 0) or getattr(usage_obj, "input_tokens", 0) or 0)
        output_tokens = int(getattr(usage_obj, "total_output_tokens", 0) or getattr(usage_obj, "output_tokens", 0) or 0)
        total_tokens = int(getattr(usage_obj, "total_tokens", 0) or (input_tokens + output_tokens))

        metrics = UsageMetrics(
            model=self.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            estimated_cost_usd=_estimate_cost(self.provider, input_tokens, output_tokens),
            latency_ms=elapsed_ms,
        )
        return extracted, metrics


class OpenAIInvoiceExtractor:
    """Extracts structured Japanese invoices via OpenAI Responses API (native PDF & image)."""

    provider = "openai"
    endpoint = "https://api.openai.com/v1/responses"

    def __init__(self, settings: Settings, http_client: httpx.Client | None = None) -> None:
        self.settings = settings
        self.model = settings.openai_model
        self._http_client = http_client

    def _build_payload(self, file_path: Path) -> dict:
        content_type, mime_type = detect_media(file_path)
        b64_data = base64.b64encode(file_path.read_bytes()).decode("utf-8")
        data_uri = f"data:{mime_type};base64,{b64_data}"

        if content_type == "document":
            media_block = {
                "type": "input_file",
                "filename": file_path.name,
                "file_data": data_uri,
            }
        else:
            media_block = {
                "type": "input_image",
                "image_url": data_uri,
            }

        schema = ExtractedInvoice.model_json_schema()
        return {
            "model": self.model,
            "instructions": SYSTEM_PROMPT,
            "temperature": 0.0,
            "store": False,
            "input": [
                {
                    "role": "user",
                    "content": [
                        media_block,
                        {"type": "input_text", "text": USER_PROMPT},
                    ],
                }
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "extracted_invoice",
                    "schema": schema,
                    "strict": False,
                }
            },
        }

    def extract(self, file_path: Path) -> Tuple[ExtractedInvoice, UsageMetrics]:
        if not self.settings.openai_api_key:
            raise MissingAPIKeyError("OPENAI_API_KEY is not set in .env.")

        payload = self._build_payload(file_path)
        headers = {
            "Authorization": f"Bearer {self.settings.openai_api_key}",
            "Content-Type": "application/json",
        }
        started = time.perf_counter()

        resp_data: dict | None = None
        client = self._http_client or httpx.Client(timeout=90.0)
        close_after = self._http_client is None
        try:
            for attempt in range(4):
                resp = client.post(self.endpoint, headers=headers, json=payload)
                if resp.status_code in (429, 503) and attempt < 3:
                    time.sleep(2 ** (attempt + 1))
                    continue
                resp.raise_for_status()
                resp_data = resp.json()
                break
        finally:
            if close_after:
                client.close()

        if resp_data is None:
            raise RuntimeError(f"OpenAI extraction failed for {file_path.name}")

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        output_text = resp_data.get("output_text")
        if not output_text:
            # Extract from Responses API output message blocks
            parts = []
            for item in resp_data.get("output", []):
                for block in item.get("content", []):
                    if block.get("type") in ("output_text", "text") and block.get("text"):
                        parts.append(block["text"])
            output_text = "".join(parts)

        if not output_text:
            raise RuntimeError(f"OpenAI returned an empty response for {file_path.name}")

        extracted = ExtractedInvoice.model_validate_json(_strip_json_fences(output_text))

        usage = resp_data.get("usage", {})
        input_tokens = int(usage.get("input_tokens", 0) or 0)
        output_tokens = int(usage.get("output_tokens", 0) or 0)
        total_tokens = int(usage.get("total_tokens", 0) or (input_tokens + output_tokens))

        metrics = UsageMetrics(
            model=self.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            estimated_cost_usd=_estimate_cost(self.provider, input_tokens, output_tokens),
            latency_ms=elapsed_ms,
        )
        return extracted, metrics


class AnthropicInvoiceExtractor:
    """Extracts structured Japanese invoices via Anthropic Messages API (native PDF & image)."""

    provider = "anthropic"
    endpoint = "https://api.anthropic.com/v1/messages"
    api_version = "2023-06-01"

    def __init__(self, settings: Settings, http_client: httpx.Client | None = None) -> None:
        self.settings = settings
        self.model = settings.anthropic_model
        self._http_client = http_client

    def _build_payload(self, file_path: Path) -> dict:
        content_type, mime_type = detect_media(file_path)
        b64_data = base64.b64encode(file_path.read_bytes()).decode("utf-8")

        media_block = {
            "type": "document" if content_type == "document" else "image",
            "source": {
                "type": "base64",
                "media_type": mime_type,
                "data": b64_data,
            },
        }

        return {
            "model": self.model,
            "max_tokens": 4096,
            "temperature": 0.0,
            "system": SYSTEM_PROMPT,
            "tools": [
                {
                    "name": "record_invoice",
                    "description": "Record the structured Japanese invoice fields extracted from the document.",
                    "input_schema": ExtractedInvoice.model_json_schema(),
                }
            ],
            "tool_choice": {"type": "tool", "name": "record_invoice"},
            "messages": [
                {
                    "role": "user",
                    "content": [
                        media_block,
                        {"type": "text", "text": USER_PROMPT},
                    ],
                }
            ],
        }

    def extract(self, file_path: Path) -> Tuple[ExtractedInvoice, UsageMetrics]:
        if not self.settings.anthropic_api_key:
            raise MissingAPIKeyError("ANTHROPIC_API_KEY is not set in .env.")

        payload = self._build_payload(file_path)
        headers = {
            "x-api-key": self.settings.anthropic_api_key,
            "anthropic-version": self.api_version,
            "Content-Type": "application/json",
        }
        started = time.perf_counter()

        resp_data: dict | None = None
        client = self._http_client or httpx.Client(timeout=90.0)
        close_after = self._http_client is None
        try:
            for attempt in range(4):
                resp = client.post(self.endpoint, headers=headers, json=payload)
                if resp.status_code in (429, 529) and attempt < 3:
                    time.sleep(2 ** (attempt + 1))
                    continue
                resp.raise_for_status()
                resp_data = resp.json()
                break
        finally:
            if close_after:
                client.close()

        if resp_data is None:
            raise RuntimeError(f"Anthropic extraction failed for {file_path.name}")

        elapsed_ms = int((time.perf_counter() - started) * 1000)

        tool_input = None
        text_fallback = None
        for block in resp_data.get("content", []):
            if block.get("type") == "tool_use" and block.get("name") == "record_invoice":
                tool_input = block.get("input")
                break
            if block.get("type") == "text" and block.get("text"):
                text_fallback = block["text"]

        if tool_input is not None:
            extracted = ExtractedInvoice.model_validate(tool_input)
        elif text_fallback:
            extracted = ExtractedInvoice.model_validate_json(_strip_json_fences(text_fallback))
        else:
            raise RuntimeError(f"Anthropic returned no structured invoice data for {file_path.name}")

        usage = resp_data.get("usage", {})
        input_tokens = int(usage.get("input_tokens", 0) or 0)
        output_tokens = int(usage.get("output_tokens", 0) or 0)
        total_tokens = input_tokens + output_tokens

        metrics = UsageMetrics(
            model=self.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            estimated_cost_usd=_estimate_cost(self.provider, input_tokens, output_tokens),
            latency_ms=elapsed_ms,
        )
        return extracted, metrics


def create_extractor(settings: Settings) -> InvoiceExtractor:
    """Instantiate the active multimodal extractor based on LLM_PROVIDER and configured keys."""
    provider = settings.active_provider
    if provider == "openai":
        return OpenAIInvoiceExtractor(settings)
    if provider == "anthropic":
        return AnthropicInvoiceExtractor(settings)
    if provider == "gemini":
        return GeminiInvoiceExtractor(settings)
    raise ValueError(f"Unsupported LLM_PROVIDER '{provider}'. Choose 'auto', 'gemini', 'openai' or 'anthropic'.")
