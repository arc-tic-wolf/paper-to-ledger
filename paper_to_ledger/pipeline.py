"""End-to-end invoice intake orchestrator and persistent local review store."""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from paper_to_ledger.accounting_client import AccountingAPIClient
from paper_to_ledger.config import Settings, get_settings
from paper_to_ledger.extractor import GeminiInvoiceExtractor
from paper_to_ledger.models import ExtractedInvoice, InvoiceRecord
from paper_to_ledger.verifier import verify_invoice

SUPPORTED_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".webp"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class IntakePipeline:
    """Manages extraction, deterministic verification, accounting registration and human review."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self.accounting = AccountingAPIClient(
            base_url=self.settings.accounting_api_url,
            api_key=self.settings.accounting_api_key,
        )
        self.extractor = GeminiInvoiceExtractor(self.settings)
        self._lock = threading.Lock()
        self._records: dict[str, InvoiceRecord] = {}
        self._load_state()

    def _load_state(self) -> None:
        state_path = self.settings.state_file
        if not state_path.exists():
            return
        try:
            raw = json.loads(state_path.read_text(encoding="utf-8"))
            for item in raw.get("records", []):
                rec = InvoiceRecord.model_validate(item)
                self._records[rec.id] = rec
        except Exception:
            self._records = {}

    def _save_state(self) -> None:
        state_path = self.settings.state_file
        state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": _now_iso(),
            "records": [r.model_dump() for r in self._records.values()],
        }
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(state_path)

    def list_records(self) -> list[InvoiceRecord]:
        with self._lock:
            return sorted(self._records.values(), key=lambda r: r.filename)

    def get_record(self, record_id: str) -> Optional[InvoiceRecord]:
        with self._lock:
            return self._records.get(record_id)

    def list_available_files(self) -> list[Path]:
        if not self.settings.invoices_dir.exists():
            return []
        return sorted(
            p
            for p in self.settings.invoices_dir.iterdir()
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
        )

    def process_file(self, file_path: Path, force: bool = False) -> InvoiceRecord:
        record_id = file_path.stem
        file_hash = _file_sha256(file_path)
        file_type = "pdf" if file_path.suffix.lower() == ".pdf" else "image"

        with self._lock:
            existing = self._records.get(record_id)
            if existing and not force and existing.file_sha256 == file_hash and existing.status != "error":
                return existing

        try:
            # Refresh settings in case user updated .env while server is running
            self.settings = get_settings()
            self.extractor = GeminiInvoiceExtractor(self.settings)

            extracted, usage = self.extractor.extract(file_path)
            partners = self.accounting.get_partners()
            tax_codes = self.accounting.get_tax_codes()
            existing_ledger = self.accounting.list_invoices()

            verification = verify_invoice(
                extracted=extracted,
                partners=partners,
                tax_codes=tax_codes,
                existing_invoices=existing_ledger,
            )

            accounting_response: Optional[dict] = None
            status: InvoiceRecord.__annotations__["status"]  # type: ignore[valid-type]

            if verification.decision == "auto_register" and verification.payload:
                http_status, body = self.accounting.register_invoice(
                    verification.payload.model_dump()
                )
                accounting_response = {"http_status": http_status, "body": body}
                if http_status == 201 and body.get("success"):
                    status = "auto_registered"
                elif http_status == 409:
                    status = "duplicate_blocked"
                else:
                    status = "needs_review"
            elif verification.decision == "duplicate_blocked":
                status = "duplicate_blocked"
            else:
                status = "needs_review"

            record = InvoiceRecord(
                id=record_id,
                filename=file_path.name,
                file_sha256=file_hash,
                file_type=file_type,
                status=status,
                extracted=extracted,
                verification=verification,
                accounting_response=accounting_response,
                usage=usage,
                updated_at=_now_iso(),
            )
        except Exception as exc:
            record = InvoiceRecord(
                id=record_id,
                filename=file_path.name,
                file_sha256=file_hash,
                file_type=file_type,
                status="error",
                error_message=str(exc),
                updated_at=_now_iso(),
            )

        with self._lock:
            self._records[record.id] = record
            self._save_state()
        return record

    def process_all(self, force: bool = False) -> list[InvoiceRecord]:
        results: list[InvoiceRecord] = []
        for path in self.list_available_files():
            results.append(self.process_file(path, force=force))
        return results

    def approve_and_register(
        self,
        record_id: str,
        updated_extracted: ExtractedInvoice,
        human_note: Optional[str] = None,
        override_handwriting: bool = True,
    ) -> InvoiceRecord:
        with self._lock:
            record = self._records.get(record_id)
            if not record:
                raise KeyError(f"Record '{record_id}' not found")

        partners = self.accounting.get_partners()
        tax_codes = self.accounting.get_tax_codes()
        existing_ledger = self.accounting.list_invoices()

        verification = verify_invoice(
            extracted=updated_extracted,
            partners=partners,
            tax_codes=tax_codes,
            existing_invoices=existing_ledger,
            allow_handwriting_override=override_handwriting,
        )

        accounting_response: Optional[dict] = None
        if verification.decision == "duplicate_blocked":
            new_status = "duplicate_blocked"
        elif verification.decision == "auto_register" and verification.payload:
            http_status, body = self.accounting.register_invoice(
                verification.payload.model_dump()
            )
            accounting_response = {"http_status": http_status, "body": body}
            if http_status == 201 and body.get("success"):
                new_status = "human_approved"
            elif http_status == 409:
                new_status = "duplicate_blocked"
            else:
                new_status = "needs_review"
        else:
            new_status = "needs_review"

        updated = record.model_copy(
            update={
                "status": new_status,
                "extracted": updated_extracted,
                "verification": verification,
                "accounting_response": accounting_response or record.accounting_response,
                "human_note": human_note,
                "error_message": None,
                "updated_at": _now_iso(),
            }
        )

        with self._lock:
            self._records[record_id] = updated
            self._save_state()
        return updated

    def reject_record(self, record_id: str, reason: str) -> InvoiceRecord:
        with self._lock:
            record = self._records.get(record_id)
            if not record:
                raise KeyError(f"Record '{record_id}' not found")
            updated = record.model_copy(
                update={
                    "status": "rejected",
                    "human_note": reason,
                    "updated_at": _now_iso(),
                }
            )
            self._records[record_id] = updated
            self._save_state()
            return updated

    def reset_all(self) -> dict:
        api_res = self.accounting.reset_invoices()
        with self._lock:
            self._records = {}
            self._save_state()
        return {"ledger_reset": api_res, "local_state_cleared": True}
