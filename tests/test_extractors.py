"""Unit tests for pluggable multi-provider invoice extraction (Gemini, OpenAI, Anthropic)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from paper_to_ledger.config import Settings
from paper_to_ledger.extractor import (
    AnthropicInvoiceExtractor,
    GeminiInvoiceExtractor,
    MissingAPIKeyError,
    OpenAIInvoiceExtractor,
    create_extractor,
)

SAMPLE_INVOICE_JSON = {
    "supplier_name": "株式会社山田製作所",
    "supplier_registration_no": "T1010001000101",
    "invoice_number": "YM-2026-0107",
    "issue_date_raw": "2026年1月7日",
    "issue_date": "2026-01-07",
    "due_date_raw": "2026年2月28日",
    "due_date": "2026-02-28",
    "currency": "JPY",
    "lines": [
        {
            "description": "精密部品A-100",
            "quantity": 120,
            "unit": "個",
            "unit_price": 1250,
            "amount": 150000,
            "tax_rate_percent": 10,
        }
    ],
    "subtotal": 150000,
    "tax_amount": 15000,
    "total_amount": 165000,
    "bank_details_raw": "架空銀行 丸の内支店 普通 1234567",
    "handwritten_annotations": [],
    "confidence": 0.97,
    "extraction_notes": None,
}


def test_provider_auto_selection_priority() -> None:
    s_gemini = Settings(llm_provider="auto", gemini_api_key="g-key", openai_api_key="o-key")
    assert isinstance(create_extractor(s_gemini), GeminiInvoiceExtractor)

    s_openai = Settings(llm_provider="auto", openai_api_key="o-key", anthropic_api_key="a-key")
    assert isinstance(create_extractor(s_openai), OpenAIInvoiceExtractor)

    s_claude = Settings(llm_provider="auto", anthropic_api_key="a-key")
    assert isinstance(create_extractor(s_claude), AnthropicInvoiceExtractor)

    s_explicit = Settings(llm_provider="anthropic", gemini_api_key="g-key", anthropic_api_key="a-key")
    assert isinstance(create_extractor(s_explicit), AnthropicInvoiceExtractor)


def test_openai_extractor_pdf_and_image_roundtrip(tmp_path: Path) -> None:
    pdf_file = tmp_path / "sample.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 mock")
    captured_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sk-test-openai"
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        return httpx.Response(
            200,
            json={
                "output_text": json.dumps(SAMPLE_INVOICE_JSON, ensure_ascii=False),
                "usage": {"input_tokens": 1200, "output_tokens": 400, "total_tokens": 1600},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    settings = Settings(llm_provider="openai", openai_api_key="sk-test-openai", openai_model="gpt-4.1-mini")
    extractor = OpenAIInvoiceExtractor(settings, http_client=client)

    inv, usage = extractor.extract(pdf_file)
    assert inv.invoice_number == "YM-2026-0107"
    assert inv.total_amount == 165000
    assert usage.model == "gpt-4.1-mini"
    assert usage.total_tokens == 1600
    assert usage.estimated_cost_usd > 0
    # Verify native PDF input_file block and store=False
    req_body = captured_requests[0]
    assert req_body["store"] is False
    assert req_body["input"][0]["content"][0]["type"] == "input_file"


def test_anthropic_extractor_tool_use_roundtrip(tmp_path: Path) -> None:
    jpg_file = tmp_path / "scan.jpg"
    jpg_file.write_bytes(b"\xff\xd8\xff\xe0mockjpg")
    captured_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "sk-ant-test"
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        return httpx.Response(
            200,
            json={
                "content": [
                    {"type": "tool_use", "id": "toolu_1", "name": "record_invoice", "input": SAMPLE_INVOICE_JSON}
                ],
                "usage": {"input_tokens": 1500, "output_tokens": 450},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    settings = Settings(
        llm_provider="anthropic",
        anthropic_api_key="sk-ant-test",
        anthropic_model="claude-sonnet-4-20250514",
    )
    extractor = AnthropicInvoiceExtractor(settings, http_client=client)

    inv, usage = extractor.extract(jpg_file)
    assert inv.supplier_name == "株式会社山田製作所"
    assert inv.total_amount == 165000
    assert usage.model == "claude-sonnet-4-20250514"
    assert usage.total_tokens == 1950
    req_body = captured_requests[0]
    assert req_body["tool_choice"] == {"type": "tool", "name": "record_invoice"}
    assert req_body["messages"][0]["content"][0]["type"] == "image"


def test_missing_api_key_raises_clear_error(tmp_path: Path) -> None:
    pdf_file = tmp_path / "empty.pdf"
    pdf_file.write_bytes(b"%PDF-1.4")
    for provider in ("gemini", "openai", "anthropic"):
        ext = create_extractor(Settings(llm_provider=provider))
        with pytest.raises(MissingAPIKeyError):
            ext.extract(pdf_file)
