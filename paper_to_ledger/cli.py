"""Headless CLI for batch invoice intake and deterministic verification."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from paper_to_ledger.pipeline import IntakePipeline


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="paper-to-ledger",
        description="Process Japanese supplier invoices and register verified entries into the accounting API.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    proc = sub.add_parser("process", help="Process a single invoice file or directory")
    proc.add_argument("target", type=Path, help="Invoice file or folder (e.g., invoices/)")
    proc.add_argument("--force", action="store_true", help="Re-extract even if already processed")

    sub.add_parser("reset", help="Reset both local review state and mock accounting ledger")

    args = parser.parse_args(argv)
    pipeline = IntakePipeline()

    if args.command == "reset":
        res = pipeline.reset_all()
        print(f"Reset complete: {res}")
        return 0

    target: Path = args.target
    if not target.exists():
        print(f"Error: path not found: {target}", file=sys.stderr)
        return 1

    files = [target] if target.is_file() else sorted(
        p for p in target.iterdir() if p.is_file() and p.suffix.lower() in {".pdf", ".jpg", ".jpeg", ".png"}
    )
    if not files:
        print("No supported invoice files found.")
        return 0

    print(f"Processing {len(files)} invoice(s)...\n")
    print(f"{'FILE':<18} {'STATUS':<19} {'PARTNER':<9} {'INVOICE #':<16} {'TOTAL (JPY)':>12}  NOTES")
    print("-" * 105)

    for path in files:
        rec = pipeline.process_file(path, force=args.force)
        partner = rec.verification.resolved_partner_code if rec.verification and rec.verification.resolved_partner_code else "-"
        inv_no = rec.extracted.invoice_number if rec.extracted else "-"
        total = f"{rec.extracted.total_amount:,}" if rec.extracted else "-"
        note = ""
        if rec.error_message:
            note = rec.error_message[:60]
        elif rec.verification:
            failed = [c.code for c in rec.verification.checks if c.status == "fail"]
            if failed:
                note = "Failed: " + ", ".join(failed)
            elif rec.accounting_response and rec.accounting_response.get("body", {}).get("data"):
                note = f"Registered as {rec.accounting_response['body']['data'].get('accounting_id')}"
        print(f"{rec.filename:<18} {rec.status:<19} {partner:<9} {inv_no:<16} {total:>12}  {note}", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
