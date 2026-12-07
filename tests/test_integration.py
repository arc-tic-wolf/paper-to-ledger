"""Integration tests against the unmodified mock accounting_api.py and FastAPI server."""

from __future__ import annotations

import threading
from http.server import ThreadingHTTPServer

from fastapi.testclient import TestClient

import accounting_api
from paper_to_ledger.accounting_client import AccountingAPIClient
from paper_to_ledger.models import ExtractedInvoice, ExtractedLineItem
from paper_to_ledger.server import app
from paper_to_ledger.verifier import verify_invoice


def test_live_roundtrip_with_unmodified_accounting_api() -> None:
    """Verify our generated payload is accepted (201) and duplicate returns 409 on the real mock API."""
    accounting_api._records = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), accounting_api.Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        client = AccountingAPIClient(f"http://127.0.0.1:{port}", accounting_api.API_KEY)
        assert client.health()["data"]["status"] == "ok"

        partners = client.get_partners()
        tax_codes = client.get_tax_codes()
        assert len(partners) == 5
        assert {tc.tax_code for tc in tax_codes} == {"T10", "T08"}

        inv = ExtractedInvoice(
            supplier_name="みらいITソリューションズ株式会社",
            supplier_registration_no="T5050005000505",
            invoice_number="MIT-2026-014",
            issue_date_raw="2026年2月10日",
            issue_date="2026-02-10",
            due_date_raw="2026年3月31日",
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

        report = verify_invoice(inv, partners, tax_codes, client.list_invoices())
        assert report.decision == "auto_register"
        assert report.payload is not None

        status, body = client.register_invoice(report.payload.model_dump())
        assert status == 201
        assert body["success"] is True
        assert body["data"]["accounting_id"] == "ACC-0001"

        # Second attempt returns 409 DUPLICATE_INVOICE
        status2, body2 = client.register_invoice(report.payload.model_dump())
        assert status2 == 409
        assert body2["error"]["code"] == "DUPLICATE_INVOICE"
    finally:
        server.shutdown()
        server.server_close()


def test_fastapi_workbench_endpoints() -> None:
    """Verify the FastAPI server serves the UI, status, records and sample invoice files."""
    tc = TestClient(app)
    r_home = tc.get("/")
    assert r_home.status_code == 200
    assert "Paper-to-Ledger" in r_home.text

    r_status = tc.get("/api/status")
    assert r_status.status_code == 200
    data = r_status.json()
    assert data["total_files"] == 12

    r_records = tc.get("/api/records")
    assert r_records.status_code == 200
    assert len(r_records.json()["records"]) == 12

    r_pdf = tc.get("/api/files/invoice_01.pdf")
    assert r_pdf.status_code == 200
    assert r_pdf.headers["content-type"].startswith("application/pdf")
