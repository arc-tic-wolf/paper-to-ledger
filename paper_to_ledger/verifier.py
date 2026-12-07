"""Deterministic verification gate — never trust raw LLM output blindly."""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import date
from typing import Optional

from paper_to_ledger.accounting_client import Partner, TaxCode
from paper_to_ledger.models import (
    AccountingPayload,
    AccountingPayloadLine,
    ExtractedInvoice,
    VerificationCheck,
    VerificationReport,
)

CONFIDENCE_THRESHOLD = 0.85

# Japanese Imperial era start offsets (year = offset + era_year)
ERA_OFFSETS = {
    "令和": 2018,
    "R": 2018,
    "平成": 1988,
    "H": 1988,
    "昭和": 1925,
    "S": 1925,
}

WAREKI_RE = re.compile(
    r"(令和|平成|昭和|R|H|S)\s*(元|\d{1,2})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})\s*日?"
)
SEIREKI_RE = re.compile(r"(\d{4})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})\s*日?")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def normalize_text(value: str) -> str:
    """NFKC normalize (handles full-width/half-width Japanese chars) and strip whitespace."""
    normalized = unicodedata.normalize("NFKC", value or "")
    return re.sub(r"\s+", "", normalized).lower()


def parse_japanese_date_raw(raw: str) -> Optional[str]:
    """Deterministically parse Japanese Wareki (令和8年2月5日) or Seireki dates into YYYY-MM-DD."""
    if not raw:
        return None
    text = unicodedata.normalize("NFKC", raw).strip()

    m_wareki = WAREKI_RE.search(text)
    if m_wareki:
        era, year_str, month_str, day_str = m_wareki.groups()
        era_year = 1 if year_str == "元" else int(year_str)
        year = ERA_OFFSETS[era] + era_year
        try:
            return date(year, int(month_str), int(day_str)).isoformat()
        except ValueError:
            return None

    m_seireki = SEIREKI_RE.search(text)
    if m_seireki:
        year_str, month_str, day_str = m_seireki.groups()
        try:
            return date(int(year_str), int(month_str), int(day_str)).isoformat()
        except ValueError:
            return None

    return None


def resolve_partner(
    supplier_name: str,
    registration_no: Optional[str],
    partners: list[Partner],
) -> tuple[Optional[Partner], Optional[str]]:
    """Resolve supplier against accounting master: T-registration number first, then name/alias."""
    if registration_no:
        norm_reg = normalize_text(registration_no).upper()
        for partner in partners:
            if partner.registration_no and normalize_text(partner.registration_no).upper() == norm_reg:
                return partner, "registration_no"

    norm_name = normalize_text(supplier_name)
    if norm_name:
        for partner in partners:
            if normalize_text(partner.name) == norm_name:
                return partner, "exact_name"
        for partner in partners:
            for alias in partner.aliases:
                if normalize_text(alias) == norm_name:
                    return partner, "alias"

    return None, None


def rate_to_tax_code(rate_percent: int, tax_codes: list[TaxCode]) -> Optional[str]:
    target_rate = round(rate_percent / 100.0, 4)
    for tc in tax_codes:
        if abs(tc.rate - target_rate) < 1e-6:
            return tc.tax_code
    return None


def verify_invoice(
    extracted: ExtractedInvoice,
    partners: list[Partner],
    tax_codes: list[TaxCode],
    existing_invoices: list[dict],
    allow_handwriting_override: bool = False,
) -> VerificationReport:
    """Run all deterministic accounting, format, duplicate and risk checks."""
    checks: list[VerificationCheck] = []
    tax_rate_map = {tc.tax_code: tc.rate for tc in tax_codes}

    # 1. Partner master resolution
    partner, match_method = resolve_partner(
        extracted.supplier_name,
        extracted.supplier_registration_no,
        partners,
    )
    if partner:
        checks.append(
            VerificationCheck(
                code="PARTNER_MATCH",
                label="Supplier Master Match",
                status="pass",
                message=f"Matched {partner.partner_code} ({partner.name}) via {match_method}",
                details={"partner_code": partner.partner_code, "method": match_method},
            )
        )
    else:
        checks.append(
            VerificationCheck(
                code="PARTNER_MATCH",
                label="Supplier Master Match",
                status="fail",
                message=(
                    f"Supplier '{extracted.supplier_name}' "
                    f"(reg: {extracted.supplier_registration_no or 'none'}) is not in /partners master. "
                    "Register partner in the accounting system before posting."
                ),
                details={
                    "supplier_name": extracted.supplier_name,
                    "registration_no": extracted.supplier_registration_no,
                },
            )
        )

    # 2. Duplicate invoice check
    is_duplicate = False
    if partner:
        norm_inv_no = normalize_text(extracted.invoice_number)
        for existing in existing_invoices:
            if (
                existing.get("partner_code") == partner.partner_code
                and normalize_text(existing.get("invoice_number", "")) == norm_inv_no
            ):
                is_duplicate = True
                checks.append(
                    VerificationCheck(
                        code="DUPLICATE_CHECK",
                        label="Duplicate Invoice Guard",
                        status="fail",
                        message=(
                            f"Invoice {extracted.invoice_number} for {partner.partner_code} "
                            f"is already registered as {existing.get('accounting_id')}."
                        ),
                        details={
                            "existing_accounting_id": existing.get("accounting_id"),
                            "partner_code": partner.partner_code,
                            "invoice_number": extracted.invoice_number,
                        },
                    )
                )
                break
    if not is_duplicate:
        checks.append(
            VerificationCheck(
                code="DUPLICATE_CHECK",
                label="Duplicate Invoice Guard",
                status="pass",
                message="No existing invoice with this (partner_code, invoice_number) in ledger.",
            )
        )

    # 3. Date format, Wareki cross-check and chronological order
    date_errors: list[str] = []
    parsed_issue: Optional[date] = None
    parsed_due: Optional[date] = None

    for label, iso_val, raw_val in (
        ("issue_date", extracted.issue_date, extracted.issue_date_raw),
        ("due_date", extracted.due_date, extracted.due_date_raw),
    ):
        if not ISO_DATE_RE.match(iso_val or ""):
            date_errors.append(f"{label} '{iso_val}' is not YYYY-MM-DD")
            continue
        try:
            dt = date.fromisoformat(iso_val)
            if label == "issue_date":
                parsed_issue = dt
            else:
                parsed_due = dt
        except ValueError:
            date_errors.append(f"{label} '{iso_val}' is not a valid calendar date")
            continue

        raw_parsed = parse_japanese_date_raw(raw_val)
        if raw_parsed and raw_parsed != iso_val:
            date_errors.append(
                f"{label} mismatch: raw '{raw_val}' parses to {raw_parsed}, AI output {iso_val}"
            )

    if parsed_issue and parsed_due and parsed_due < parsed_issue:
        date_errors.append(
            f"due_date ({parsed_due.isoformat()}) precedes issue_date ({parsed_issue.isoformat()})"
        )

    if date_errors:
        checks.append(
            VerificationCheck(
                code="DATE_VALIDATION",
                label="Date & Wareki Verification",
                status="fail",
                message="; ".join(date_errors),
                details={
                    "issue_date": extracted.issue_date,
                    "issue_date_raw": extracted.issue_date_raw,
                    "due_date": extracted.due_date,
                    "due_date_raw": extracted.due_date_raw,
                },
            )
        )
    else:
        wareki_note = ""
        if any(era in (extracted.issue_date_raw + extracted.due_date_raw) for era in ("令和", "平成", "昭和")):
            wareki_note = f" (Wareki verified: {extracted.issue_date_raw} → {extracted.issue_date})"
        checks.append(
            VerificationCheck(
                code="DATE_VALIDATION",
                label="Date & Wareki Verification",
                status="pass",
                message=f"Dates valid ({extracted.issue_date} → due {extracted.due_date}){wareki_note}.",
            )
        )

    # 4. Currency check
    if extracted.currency != "JPY":
        checks.append(
            VerificationCheck(
                code="CURRENCY",
                label="Currency Check",
                status="fail",
                message=f"Unsupported currency '{extracted.currency}' (API accepts JPY only).",
            )
        )
    else:
        checks.append(
            VerificationCheck(
                code="CURRENCY",
                label="Currency Check",
                status="pass",
                message="Currency is JPY.",
            )
        )

    # 5. Line items, tax codes and row-level math
    payload_lines: list[AccountingPayloadLine] = []
    line_errors: list[str] = []
    unknown_rates: set[int] = set()

    if not extracted.lines:
        line_errors.append("No line items extracted.")

    for idx, line in enumerate(extracted.lines):
        if not line.description.strip():
            line_errors.append(f"Line {idx + 1} missing description")
        unit = (line.unit or "").strip() or "式"
        tax_code = rate_to_tax_code(line.tax_rate_percent, tax_codes)
        if not tax_code:
            unknown_rates.add(line.tax_rate_percent)
            tax_code = f"T{line.tax_rate_percent:02d}"

        if line.quantity is not None and line.unit_price is not None:
            if line.quantity * line.unit_price != line.amount:
                line_errors.append(
                    f"Line {idx + 1} ({line.description}): {line.quantity} × {line.unit_price:,} "
                    f"= {line.quantity * line.unit_price:,}, but extracted amount is {line.amount:,}"
                )

        payload_lines.append(
            AccountingPayloadLine(
                description=line.description.strip(),
                quantity=line.quantity,
                unit=unit,
                unit_price=line.unit_price,
                amount=line.amount,
                tax_code=tax_code,
            )
        )

    if unknown_rates:
        line_errors.append(f"Unsupported tax rate(s): {sorted(unknown_rates)}%")

    if line_errors:
        checks.append(
            VerificationCheck(
                code="LINE_MATH",
                label="Line Item & Tax Code Math",
                status="fail",
                message="; ".join(line_errors),
            )
        )
    else:
        neg_count = sum(1 for item in payload_lines if item.amount < 0)
        extra = f" (includes {neg_count} negative discount line)" if neg_count else ""
        checks.append(
            VerificationCheck(
                code="LINE_MATH",
                label="Line Item & Tax Code Math",
                status="pass",
                message=f"All {len(payload_lines)} line item(s) and tax codes valid{extra}.",
            )
        )

    # 6. Subtotal, per-tax-code floor tax and grand total reconciliation
    expected_subtotal = sum(item.amount for item in payload_lines)
    subtotal_by_code: dict[str, int] = {}
    for item in payload_lines:
        subtotal_by_code[item.tax_code] = subtotal_by_code.get(item.tax_code, 0) + item.amount

    expected_tax_by_code = {
        code: math.floor(sub * tax_rate_map[code])
        for code, sub in subtotal_by_code.items()
        if code in tax_rate_map
    }
    expected_tax = sum(expected_tax_by_code.values())
    expected_total = expected_subtotal + expected_tax

    amount_mismatches: list[str] = []
    if extracted.subtotal != expected_subtotal:
        amount_mismatches.append(
            f"Subtotal printed ¥{extracted.subtotal:,} vs sum of lines ¥{expected_subtotal:,}"
        )
    if extracted.tax_amount != expected_tax:
        amount_mismatches.append(
            f"Tax printed ¥{extracted.tax_amount:,} vs recalculated ¥{expected_tax:,}"
        )
    if extracted.total_amount != expected_total:
        diff = extracted.total_amount - expected_total
        amount_mismatches.append(
            f"Total printed ¥{extracted.total_amount:,} vs recalculated ¥{expected_total:,} (diff {diff:+d} JPY)"
        )

    if amount_mismatches:
        checks.append(
            VerificationCheck(
                code="TOTAL_RECONCILIATION",
                label="Subtotal / Tax / Total Reconciliation",
                status="fail",
                message="; ".join(amount_mismatches),
                details={
                    "printed_subtotal": extracted.subtotal,
                    "expected_subtotal": expected_subtotal,
                    "printed_tax": extracted.tax_amount,
                    "expected_tax": expected_tax,
                    "printed_total": extracted.total_amount,
                    "expected_total": expected_total,
                    "expected_tax_by_code": expected_tax_by_code,
                },
            )
        )
    else:
        tax_breakdown = ", ".join(f"{k}: ¥{v:,}" for k, v in sorted(expected_tax_by_code.items()))
        checks.append(
            VerificationCheck(
                code="TOTAL_RECONCILIATION",
                label="Subtotal / Tax / Total Reconciliation",
                status="pass",
                message=f"Exact match: ¥{expected_subtotal:,} + ¥{expected_tax:,} ({tax_breakdown}) = ¥{expected_total:,}.",
                details={"expected_tax_by_code": expected_tax_by_code},
            )
        )

    # 7. Handwritten annotation & payment-fraud risk gate
    critical_notes = [
        ann
        for ann in extracted.handwritten_annotations
        if ann.severity == "critical"
        or ann.category in ("bank_account_change", "amount_or_date_edit", "other_modification")
    ]
    warn_notes = [
        ann for ann in extracted.handwritten_annotations if ann not in critical_notes and ann.severity == "warning"
    ]
    info_notes = [
        ann for ann in extracted.handwritten_annotations if ann not in critical_notes and ann not in warn_notes
    ]

    if critical_notes and not allow_handwriting_override:
        summary = "; ".join(f"[{a.category}] {a.text}" for a in critical_notes)
        checks.append(
            VerificationCheck(
                code="HANDWRITING_RISK",
                label="Handwriting & Fraud Risk Gate",
                status="fail",
                message=(
                    f"Critical handwritten modification detected — human verification required before payment/posting: {summary}"
                ),
                details={"annotations": [a.model_dump() for a in critical_notes]},
            )
        )
    elif critical_notes and allow_handwriting_override:
        summary = "; ".join(f"[{a.category}] {a.text}" for a in critical_notes)
        checks.append(
            VerificationCheck(
                code="HANDWRITING_RISK",
                label="Handwriting & Fraud Risk Gate",
                status="warn",
                message=f"Human reviewer acknowledged handwritten modification: {summary}",
                details={"annotations": [a.model_dump() for a in critical_notes]},
            )
        )
    elif warn_notes:
        summary = "; ".join(f"[{a.category}] {a.text}" for a in warn_notes)
        checks.append(
            VerificationCheck(
                code="HANDWRITING_RISK",
                label="Handwriting & Fraud Risk Gate",
                status="warn",
                message=f"Operational note observed: {summary}",
                details={"annotations": [a.model_dump() for a in warn_notes]},
            )
        )
    elif info_notes:
        summary = "; ".join(f"[{a.category}] {a.text}" for a in info_notes)
        checks.append(
            VerificationCheck(
                code="HANDWRITING_RISK",
                label="Handwriting & Fraud Risk Gate",
                status="pass",
                message=f"Benign internal stamp only (safe to auto-post): {summary}",
                details={"annotations": [a.model_dump() for a in info_notes]},
            )
        )
    else:
        checks.append(
            VerificationCheck(
                code="HANDWRITING_RISK",
                label="Handwriting & Fraud Risk Gate",
                status="pass",
                message="No handwritten alterations detected.",
            )
        )

    # 8. Extraction confidence gate
    if extracted.confidence < CONFIDENCE_THRESHOLD:
        checks.append(
            VerificationCheck(
                code="CONFIDENCE",
                label="Extraction Confidence",
                status="fail",
                message=f"Confidence {extracted.confidence:.2f} is below threshold {CONFIDENCE_THRESHOLD:.2f}.",
            )
        )
    else:
        checks.append(
            VerificationCheck(
                code="CONFIDENCE",
                label="Extraction Confidence",
                status="pass",
                message=f"High confidence ({extracted.confidence:.0%}).",
            )
        )

    # Final triage decision
    has_failure = any(c.status == "fail" for c in checks)
    if is_duplicate:
        decision = "duplicate_blocked"
    elif has_failure:
        decision = "needs_review"
    else:
        decision = "auto_register"

    payload: Optional[AccountingPayload] = None
    if partner and payload_lines:
        payload = AccountingPayload(
            partner_code=partner.partner_code,
            invoice_number=extracted.invoice_number.strip(),
            issue_date=extracted.issue_date,
            due_date=extracted.due_date,
            currency=extracted.currency,
            lines=payload_lines,
            subtotal=extracted.subtotal,
            tax_amount=extracted.tax_amount,
            total_amount=extracted.total_amount,
        )

    return VerificationReport(
        decision=decision,
        resolved_partner_code=partner.partner_code if partner else None,
        resolved_partner_name=partner.name if partner else None,
        partner_match_method=match_method,
        expected_subtotal=expected_subtotal,
        expected_tax=expected_tax,
        expected_total=expected_total,
        expected_tax_by_code=expected_tax_by_code,
        checks=checks,
        payload=payload,
    )
