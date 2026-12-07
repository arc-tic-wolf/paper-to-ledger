"""Pydantic data models for AI extraction, deterministic verification and triage."""

from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


class ExtractedLineItem(BaseModel):
    description: str = Field(description="Line item description (品名・摘要).")
    quantity: Optional[int] = Field(
        default=None,
        description="Integer quantity if printed, otherwise null.",
    )
    unit: str = Field(
        default="式",
        description="Unit label (単位), e.g., 個, 箱, 式, 時間, 本, 件. Default to '式' if blank.",
    )
    unit_price: Optional[int] = Field(
        default=None,
        description="Integer unit price in JPY if printed, otherwise null.",
    )
    amount: int = Field(
        description=(
            "Integer line amount in JPY. Negative for discounts or credits "
            "(in Japanese invoices, △ or ▲ before a number means negative, e.g., △30,000 -> -30000)."
        )
    )
    tax_rate_percent: int = Field(
        default=10,
        description="Consumption tax rate percentage for this line: 10 or 8.",
    )


class HandwrittenAnnotation(BaseModel):
    text: str = Field(description="Transcribed handwritten note, stamp or manual edit.")
    category: Literal[
        "receipt_stamp",
        "urgency_note",
        "bank_account_change",
        "amount_or_date_edit",
        "other_modification",
    ] = Field(
        description=(
            "Classify the annotation: "
            "'receipt_stamp' for benign internal receipt stamps like 受領 1/20 経理; "
            "'urgency_note' for notes like 至急; "
            "'bank_account_change' if bank transfer details (お振込先) are crossed out or altered; "
            "'amount_or_date_edit' if any price, total, quantity or date is altered by hand; "
            "'other_modification' for any other manual change."
        )
    )
    severity: Literal["info", "warning", "critical"] = Field(
        description=(
            "'info' for benign stamps, 'warning' for urgency/operational notes, "
            "'critical' for any handwritten alteration to bank details, amounts, dates or supplier."
        )
    )


class ExtractedInvoice(BaseModel):
    """Structured output schema returned directly by Gemini."""

    supplier_name: str = Field(description="Supplier company name printed on the invoice.")
    supplier_registration_no: Optional[str] = Field(
        default=None,
        description="Japanese Qualified Invoice registration number (登録番号), e.g., T1010001000101.",
    )
    invoice_number: str = Field(description="Invoice number (請求書番号).")
    issue_date_raw: str = Field(
        description="Exact issue date string as printed on the invoice (e.g., 2026年1月7日 or 令和8年2月5日)."
    )
    issue_date: str = Field(
        description="Normalized issue date in ISO YYYY-MM-DD format (convert Japanese era dates like 令和8年 -> 2026)."
    )
    due_date_raw: str = Field(
        description="Exact payment due date string as printed on the invoice."
    )
    due_date: str = Field(
        description="Normalized payment due date in ISO YYYY-MM-DD format."
    )
    currency: str = Field(default="JPY", description="Currency code, typically JPY.")
    lines: list[ExtractedLineItem] = Field(
        description="All invoice line items across all pages, preserving exact order."
    )
    subtotal: int = Field(description="Printed subtotal before tax (小計) as integer JPY.")
    tax_amount: int = Field(
        description="Sum of all printed consumption tax amounts (消費税合計) as integer JPY."
    )
    total_amount: int = Field(
        description="Printed grand total including tax (合計 / 御請求金額) as integer JPY. Copy verbatim — do NOT adjust to fix math errors."
    )
    bank_details_raw: Optional[str] = Field(
        default=None,
        description="Bank transfer details (お振込先) if printed.",
    )
    handwritten_annotations: list[HandwrittenAnnotation] = Field(
        default_factory=list,
        description="Any handwritten notes, stamps, cross-outs or manual edits visible on the document.",
    )
    confidence: float = Field(
        default=0.95,
        ge=0.0,
        le=1.0,
        description="Self-assessed extraction legibility confidence from 0.0 to 1.0.",
    )
    extraction_notes: Optional[str] = Field(
        default=None,
        description="Brief note on any ambiguity, scan skew, multi-page continuation or anomaly.",
    )


class VerificationCheck(BaseModel):
    code: str
    label: str
    status: Literal["pass", "warn", "fail"]
    message: str
    details: dict = Field(default_factory=dict)


class AccountingPayloadLine(BaseModel):
    description: str
    quantity: Optional[int] = None
    unit: str
    unit_price: Optional[int] = None
    amount: int
    tax_code: str


class AccountingPayload(BaseModel):
    partner_code: str
    invoice_number: str
    issue_date: str
    due_date: str
    currency: str = "JPY"
    lines: list[AccountingPayloadLine]
    subtotal: int
    tax_amount: int
    total_amount: int


class VerificationReport(BaseModel):
    decision: Literal["auto_register", "needs_review", "duplicate_blocked"]
    resolved_partner_code: Optional[str] = None
    resolved_partner_name: Optional[str] = None
    partner_match_method: Optional[str] = None
    expected_subtotal: int
    expected_tax: int
    expected_total: int
    expected_tax_by_code: dict[str, int] = Field(default_factory=dict)
    checks: list[VerificationCheck] = Field(default_factory=list)
    payload: Optional[AccountingPayload] = None


class UsageMetrics(BaseModel):
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    latency_ms: int = 0


class InvoiceRecord(BaseModel):
    id: str
    filename: str
    file_sha256: str
    file_type: Literal["pdf", "image"]
    status: Literal[
        "auto_registered",
        "human_approved",
        "needs_review",
        "duplicate_blocked",
        "rejected",
        "error",
    ]
    extracted: Optional[ExtractedInvoice] = None
    verification: Optional[VerificationReport] = None
    accounting_response: Optional[dict] = None
    usage: Optional[UsageMetrics] = None
    error_message: Optional[str] = None
    human_note: Optional[str] = None
    updated_at: str
