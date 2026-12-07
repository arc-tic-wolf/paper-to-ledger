"""Unit tests covering all deterministic verification rules and Japanese invoice edge cases."""

from __future__ import annotations

import pytest

from paper_to_ledger.accounting_client import Partner, TaxCode
from paper_to_ledger.models import (
    ExtractedInvoice,
    ExtractedLineItem,
    HandwrittenAnnotation,
)
from paper_to_ledger.verifier import parse_japanese_date_raw, verify_invoice

PARTNERS = [
    Partner("P-1001", "株式会社山田製作所", ["ヤマダ製作所", "山田製作所"], "T1010001000101"),
    Partner("P-1002", "有限会社佐藤商店", ["佐藤商店"], "T2020002000202"),
    Partner("P-1003", "東京フーズ株式会社", ["東京フーズ"], "T3030003000303"),
    Partner("P-1004", "大阪機械工業株式会社", ["大阪機械", "大阪機械工業"], "T4040004000404"),
    Partner("P-1005", "みらいITソリューションズ株式会社", ["みらいIT", "みらいITソリューションズ"], "T5050005000505"),
]

TAX_CODES = [
    TaxCode("T10", 0.10, "Consumption tax 10%"),
    TaxCode("T08", 0.08, "Consumption tax 8%"),
]


def test_wareki_and_seireki_date_parser() -> None:
    assert parse_japanese_date_raw("令和8年2月5日") == "2026-02-05"
    assert parse_japanese_date_raw("令和元年5月1日") == "2019-05-01"
    assert parse_japanese_date_raw("平成31年4月30日") == "2019-04-30"
    assert parse_japanese_date_raw("2026/01/18") == "2026-01-18"
    assert parse_japanese_date_raw("2026年1月7日") == "2026-01-07"


def test_clean_mixed_tax_rate_invoice_auto_registers() -> None:
    """Mirrors invoice_03.pdf: mixed 8% and 10% lines with floor rounding per tax code."""
    inv = ExtractedInvoice(
        supplier_name="東京フーズ株式会社",
        supplier_registration_no="T3030003000303",
        invoice_number="TF-2026-0115",
        issue_date_raw="2026年1月15日",
        issue_date="2026-01-15",
        due_date_raw="2026年2月15日",
        due_date="2026-02-15",
        lines=[
            ExtractedLineItem(description="業務用コーヒー豆 1kg", quantity=24, unit="袋", unit_price=2800, amount=67200, tax_rate_percent=8),
            ExtractedLineItem(description="紙コップ 100個入", quantity=30, unit="箱", unit_price=1200, amount=36000, tax_rate_percent=10),
            ExtractedLineItem(description="ミネラルウォーター 2L", quantity=48, unit="本", unit_price=180, amount=8640, tax_rate_percent=8),
            ExtractedLineItem(description="配送手数料", quantity=None, unit="式", unit_price=None, amount=3500, tax_rate_percent=10),
        ],
        subtotal=115340,
        tax_amount=10017,  # floor(75840*0.08)=6067 + floor(39500*0.10)=3950
        total_amount=125357,
    )
    report = verify_invoice(inv, PARTNERS, TAX_CODES, existing_invoices=[])
    assert report.decision == "auto_register"
    assert report.resolved_partner_code == "P-1003"
    assert report.expected_tax_by_code == {"T08": 6067, "T10": 3950}
    assert report.payload is not None
    assert report.payload.lines[0].tax_code == "T08"
    assert report.payload.lines[3].quantity is None


def test_partner_alias_resolution() -> None:
    """Mirrors invoice_06.jpg: abbreviated Katakana alias without T-number still resolves."""
    inv = ExtractedInvoice(
        supplier_name="ヤマダ製作所",
        supplier_registration_no=None,
        invoice_number="YM-2026-0122",
        issue_date_raw="2026年1月22日",
        issue_date="2026-01-22",
        due_date_raw="2026年2月28日",
        due_date="2026-02-28",
        lines=[
            ExtractedLineItem(description="表面処理加工", quantity=200, unit="個", unit_price=340, amount=68000, tax_rate_percent=10),
            ExtractedLineItem(description="特急対応費", quantity=None, unit="式", unit_price=None, amount=25000, tax_rate_percent=10),
        ],
        subtotal=93000,
        tax_amount=9300,
        total_amount=102300,
    )
    report = verify_invoice(inv, PARTNERS, TAX_CODES, existing_invoices=[])
    assert report.decision == "auto_register"
    assert report.resolved_partner_code == "P-1001"
    assert report.partner_match_method == "alias"


def test_benign_receipt_stamp_allows_auto_register() -> None:
    """Mirrors invoice_04.jpg: benign internal receipt stamp does not block automation."""
    inv = ExtractedInvoice(
        supplier_name="有限会社佐藤商店",
        supplier_registration_no="T2020002000202",
        invoice_number="SATO-260118",
        issue_date_raw="2026/01/18",
        issue_date="2026-01-18",
        due_date_raw="2026/03/31",
        due_date="2026-03-31",
        lines=[
            ExtractedLineItem(description="事務用品セット", quantity=15, unit="セット", unit_price=4800, amount=72000, tax_rate_percent=10),
            ExtractedLineItem(description="コピー用紙 A4", quantity=60, unit="箱", unit_price=2450, amount=147000, tax_rate_percent=10),
        ],
        subtotal=219000,
        tax_amount=21900,
        total_amount=240900,
        handwritten_annotations=[
            HandwrittenAnnotation(text="受領 1/20 経理", category="receipt_stamp", severity="info")
        ],
    )
    report = verify_invoice(inv, PARTNERS, TAX_CODES, existing_invoices=[])
    assert report.decision == "auto_register"


def test_duplicate_invoice_is_blocked() -> None:
    """Mirrors invoice_07.jpg: duplicate of invoice_01.pdf (YM-2026-0107)."""
    inv = ExtractedInvoice(
        supplier_name="株式会社山田製作所",
        supplier_registration_no="T1010001000101",
        invoice_number="YM-2026-0107",
        issue_date_raw="2026年1月7日",
        issue_date="2026-01-07",
        due_date_raw="2026年2月28日",
        due_date="2026-02-28",
        lines=[ExtractedLineItem(description="精密部品A-100", quantity=120, unit="個", unit_price=1250, amount=150000, tax_rate_percent=10)],
        subtotal=150000,
        tax_amount=15000,
        total_amount=165000,
    )
    existing = [{"accounting_id": "ACC-0001", "partner_code": "P-1001", "invoice_number": "YM-2026-0107"}]
    report = verify_invoice(inv, PARTNERS, TAX_CODES, existing_invoices=existing)
    assert report.decision == "duplicate_blocked"


def test_handwritten_bank_change_held_for_review() -> None:
    """Mirrors invoice_08.jpg: red-pen bank account change triggers fraud-risk hold."""
    inv = ExtractedInvoice(
        supplier_name="東京フーズ株式会社",
        supplier_registration_no="T3030003000303",
        invoice_number="TF-2026-0125",
        issue_date_raw="2026年1月25日",
        issue_date="2026-01-25",
        due_date_raw="2026年2月25日",
        due_date="2026-02-25",
        lines=[
            ExtractedLineItem(description="冷凍食材セット", quantity=12, unit="箱", unit_price=8600, amount=103200, tax_rate_percent=8),
            ExtractedLineItem(description="保冷配送料", quantity=None, unit="式", unit_price=None, amount=6800, tax_rate_percent=10),
        ],
        subtotal=110000,
        tax_amount=8936,
        total_amount=118936,
        handwritten_annotations=[
            HandwrittenAnnotation(text="至急", category="urgency_note", severity="warning"),
            HandwrittenAnnotation(text="口座番号 1234567 -> 5 に変更", category="bank_account_change", severity="critical"),
        ],
    )
    report = verify_invoice(inv, PARTNERS, TAX_CODES, existing_invoices=[])
    assert report.decision == "needs_review"
    risk_check = next(c for c in report.checks if c.code == "HANDWRITING_RISK")
    assert risk_check.status == "fail"

    # Once human verifies by phone and approves with override
    approved = verify_invoice(inv, PARTNERS, TAX_CODES, existing_invoices=[], allow_handwriting_override=True)
    assert approved.decision == "auto_register"


def test_one_yen_total_mismatch_held_for_review() -> None:
    """Mirrors invoice_09.pdf: 134,088 + floor(13,408.8) = 147,496 vs printed 147,497."""
    inv = ExtractedInvoice(
        supplier_name="大阪機械工業株式会社",
        supplier_registration_no="T4040004000404",
        invoice_number="OSK-26-0128",
        issue_date_raw="2026年1月28日",
        issue_date="2026-01-28",
        due_date_raw="2026年2月20日",
        due_date="2026-02-20",
        lines=[
            ExtractedLineItem(description="シャフト加工", quantity=37, unit="個", unit_price=2733, amount=101121, tax_rate_percent=10),
            ExtractedLineItem(description="熱処理", quantity=37, unit="個", unit_price=891, amount=32967, tax_rate_percent=10),
        ],
        subtotal=134088,
        tax_amount=13408,
        total_amount=147497,
    )
    report = verify_invoice(inv, PARTNERS, TAX_CODES, existing_invoices=[])
    assert report.decision == "needs_review"
    assert report.expected_total == 147496
    tot_check = next(c for c in report.checks if c.code == "TOTAL_RECONCILIATION")
    assert tot_check.status == "fail"
    assert "+1 JPY" in tot_check.message


def test_unknown_partner_held_for_review() -> None:
    """Mirrors invoice_10.jpg: unregistered supplier 新星ロジスティクス株式会社."""
    inv = ExtractedInvoice(
        supplier_name="新星ロジスティクス株式会社",
        supplier_registration_no="T9090009000909",
        invoice_number="SSL-2026-0203",
        issue_date_raw="2026年2月3日",
        issue_date="2026-02-03",
        due_date_raw="2026年3月31日",
        due_date="2026-03-31",
        lines=[
            ExtractedLineItem(description="倉庫保管料 (1月分)", quantity=None, unit="式", unit_price=None, amount=120000, tax_rate_percent=10),
            ExtractedLineItem(description="入出庫作業", quantity=340, unit="件", unit_price=220, amount=74800, tax_rate_percent=10),
        ],
        subtotal=194800,
        tax_amount=19480,
        total_amount=214280,
    )
    report = verify_invoice(inv, PARTNERS, TAX_CODES, existing_invoices=[])
    assert report.decision == "needs_review"
    assert report.resolved_partner_code is None
    p_check = next(c for c in report.checks if c.code == "PARTNER_MATCH")
    assert p_check.status == "fail"


def test_negative_discount_line_and_wareki_date() -> None:
    """Mirrors invoice_11.jpg (Reiwa 8) and invoice_12.jpg (△30,000 negative discount)."""
    inv = ExtractedInvoice(
        supplier_name="みらいITソリューションズ株式会社",
        supplier_registration_no="T5050005000505",
        invoice_number="MIT-2026-014",
        issue_date_raw="令和8年2月10日",
        issue_date="2026-02-10",
        due_date_raw="令和8年3月31日",
        due_date="2026-03-31",
        lines=[
            ExtractedLineItem(description="業務システム改修", quantity=None, unit="式", unit_price=None, amount=450000, tax_rate_percent=10),
            ExtractedLineItem(description="追加ライセンス", quantity=5, unit="本", unit_price=24000, amount=120000, tax_rate_percent=10),
            ExtractedLineItem(description="値引き", quantity=None, unit="式", unit_price=None, amount=-30000, tax_rate_percent=10),
        ],
        subtotal=540000,
        tax_amount=54000,
        total_amount=594000,
    )
    report = verify_invoice(inv, PARTNERS, TAX_CODES, existing_invoices=[])
    assert report.decision == "auto_register"
    assert report.expected_subtotal == 540000
    assert report.expected_total == 594000


def test_wareki_misconversion_caught_deterministically() -> None:
    """If LLM misreads 令和8年 as 2025, deterministic Wareki parser catches it."""
    inv = ExtractedInvoice(
        supplier_name="有限会社佐藤商店",
        supplier_registration_no="T2020002000202",
        invoice_number="SATO-260205",
        issue_date_raw="令和8年2月5日",
        issue_date="2025-02-05",  # Wrong! Reiwa 8 is 2026
        due_date_raw="令和8年3月31日",
        due_date="2026-03-31",
        lines=[ExtractedLineItem(description="清掃用品一式", quantity=None, unit="式", unit_price=None, amount=34500, tax_rate_percent=10)],
        subtotal=34500,
        tax_amount=3450,
        total_amount=37950,
    )
    report = verify_invoice(inv, PARTNERS, TAX_CODES, existing_invoices=[])
    assert report.decision == "needs_review"
    d_check = next(c for c in report.checks if c.code == "DATE_VALIDATION")
    assert d_check.status == "fail"
    assert "2026-02-05" in d_check.message
