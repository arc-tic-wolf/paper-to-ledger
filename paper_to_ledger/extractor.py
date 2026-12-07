"""Multimodal invoice extractor powered by Gemini via the google-genai Interactions API."""

from __future__ import annotations

import base64
import mimetypes
import time
from pathlib import Path
from typing import Tuple

from google import genai

from paper_to_ledger.config import Settings
from paper_to_ledger.models import ExtractedInvoice, UsageMetrics

# Approximate Gemini 3.5 Flash-Lite pricing per 1M tokens (USD) for cost visibility
INPUT_COST_PER_M_USD = 0.10
OUTPUT_COST_PER_M_USD = 0.40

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
    """Raised when live extraction is requested without GEMINI_API_KEY configured."""


def detect_media(file_path: Path) -> tuple[str, str]:
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        return "document", "application/pdf"
    mime_type, _ = mimetypes.guess_type(str(file_path))
    if not mime_type or not mime_type.startswith("image/"):
        mime_type = "image/jpeg"
    return "image", mime_type


class GeminiInvoiceExtractor:
    """Extracts structured Japanese invoices using Gemini Interactions API."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.model = settings.gemini_model

    def extract(self, file_path: Path) -> Tuple[ExtractedInvoice, UsageMetrics]:
        if not self.settings.gemini_api_key:
            raise MissingAPIKeyError(
                "GEMINI_API_KEY is not set. Add it to .env (see .env.example) to run live extraction."
            )

        content_type, mime_type = detect_media(file_path)
        raw_bytes = file_path.read_bytes()
        b64_data = base64.b64encode(raw_bytes).decode("utf-8")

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
            raise RuntimeError(f"Extraction failed for {file_path.name}: {last_err}")

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        output_text = interaction.output_text
        if not output_text:
            raise RuntimeError(
                f"Gemini returned an empty response for {file_path.name} (status={getattr(interaction, 'status', 'unknown')})"
            )

        extracted = ExtractedInvoice.model_validate_json(output_text)

        usage_obj = getattr(interaction, "usage", None)
        input_tokens = int(getattr(usage_obj, "total_input_tokens", 0) or getattr(usage_obj, "input_tokens", 0) or 0)
        output_tokens = int(getattr(usage_obj, "total_output_tokens", 0) or getattr(usage_obj, "output_tokens", 0) or 0)
        total_tokens = int(getattr(usage_obj, "total_tokens", 0) or (input_tokens + output_tokens))
        est_cost = (input_tokens / 1_000_000) * INPUT_COST_PER_M_USD + (
            output_tokens / 1_000_000
        ) * OUTPUT_COST_PER_M_USD

        metrics = UsageMetrics(
            model=self.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            estimated_cost_usd=round(est_cost, 6),
            latency_ms=elapsed_ms,
        )
        return extracted, metrics
