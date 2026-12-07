"""FastAPI server for the Paper-to-Ledger human-in-the-loop review workbench."""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from paper_to_ledger.config import get_settings
from paper_to_ledger.models import ExtractedInvoice
from paper_to_ledger.pipeline import SUPPORTED_EXTENSIONS, IntakePipeline

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(
    title="Paper-to-Ledger",
    description="AI invoice intake with deterministic verification and human review.",
    version="0.1.0",
)

pipeline = IntakePipeline()


class ApproveRequest(BaseModel):
    extracted: ExtractedInvoice
    human_note: Optional[str] = None
    override_handwriting: bool = True


class RejectRequest(BaseModel):
    reason: str = "Rejected by reviewer"


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html_path = STATIC_DIR / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/api/status")
def get_status() -> dict:
    settings = get_settings()
    try:
        health = pipeline.accounting.health()
        accounting_ok = True
        ledger_count = health.get("data", {}).get("registered_invoices", 0)
    except Exception as exc:
        accounting_ok = False
        ledger_count = 0
        health = {"error": str(exc)}

    records = pipeline.list_records()
    counts = {
        "auto_registered": 0,
        "human_approved": 0,
        "needs_review": 0,
        "duplicate_blocked": 0,
        "rejected": 0,
        "error": 0,
    }
    total_tokens = 0
    total_cost_usd = 0.0
    latencies: list[int] = []
    registered_jpy = 0

    for rec in records:
        counts[rec.status] = counts.get(rec.status, 0) + 1
        if rec.usage:
            total_tokens += rec.usage.total_tokens
            total_cost_usd += rec.usage.estimated_cost_usd
            if rec.usage.latency_ms:
                latencies.append(rec.usage.latency_ms)
        if rec.status in ("auto_registered", "human_approved") and rec.extracted:
            registered_jpy += rec.extracted.total_amount

    files = [p.name for p in pipeline.list_available_files()]

    return {
        "accounting_api_ok": accounting_ok,
        "accounting_api_url": settings.accounting_api_url,
        "ledger_count": ledger_count,
        "llm_provider": settings.active_provider,
        "llm_model": settings.active_model,
        "llm_configured": settings.is_llm_configured,
        "gemini_configured": bool(settings.gemini_api_key),
        "gemini_model": settings.gemini_model,
        "available_files": files,
        "counts": counts,
        "processed_count": len(records),
        "total_files": len(files),
        "registered_jpy": registered_jpy,
        "total_tokens": total_tokens,
        "total_cost_usd": round(total_cost_usd, 6),
        "avg_latency_ms": int(sum(latencies) / len(latencies)) if latencies else 0,
    }


@app.get("/api/records")
def list_records() -> dict:
    records = pipeline.list_records()
    by_filename = {r.filename: r.model_dump() for r in records}
    items = []
    for path in pipeline.list_available_files():
        if path.name in by_filename:
            items.append(by_filename[path.name])
        else:
            items.append(
                {
                    "id": path.stem,
                    "filename": path.name,
                    "file_type": "pdf" if path.suffix.lower() == ".pdf" else "image",
                    "status": "pending",
                    "extracted": None,
                    "verification": None,
                    "accounting_response": None,
                    "usage": None,
                    "error_message": None,
                    "human_note": None,
                    "updated_at": None,
                }
            )
    return {"records": items}


@app.get("/api/files/{filename}")
def serve_invoice_file(filename: str) -> FileResponse:
    safe_name = Path(filename).name
    target = pipeline.settings.invoices_dir / safe_name
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Invoice file not found")
    media_type, _ = mimetypes.guess_type(str(target))
    return FileResponse(target, media_type=media_type or "application/octet-stream")


@app.post("/api/process-all")
def process_all(force: bool = Query(default=False)) -> dict:
    results = pipeline.process_all(force=force)
    return {"processed": len(results), "records": [r.model_dump() for r in results]}


@app.post("/api/process/{filename}")
def process_one(filename: str, force: bool = Query(default=True)) -> dict:
    safe_name = Path(filename).name
    target = pipeline.settings.invoices_dir / safe_name
    if not target.exists():
        raise HTTPException(status_code=404, detail="Invoice file not found")
    rec = pipeline.process_file(target, force=force)
    return {"record": rec.model_dump()}


@app.post("/api/upload")
async def upload_invoice(file: UploadFile = File(...)) -> dict:
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename")
    safe_name = Path(file.filename).name
    suffix = Path(safe_name).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{suffix}'. Allowed: {sorted(SUPPORTED_EXTENSIONS)}",
        )
    pipeline.settings.invoices_dir.mkdir(parents=True, exist_ok=True)
    dest = pipeline.settings.invoices_dir / safe_name
    content = await file.read()
    dest.write_bytes(content)
    rec = pipeline.process_file(dest, force=True)
    return {"record": rec.model_dump()}


@app.post("/api/records/{record_id}/approve")
def approve_record(record_id: str, req: ApproveRequest) -> dict:
    try:
        updated = pipeline.approve_and_register(
            record_id=record_id,
            updated_extracted=req.extracted,
            human_note=req.human_note,
            override_handwriting=req.override_handwriting,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"record": updated.model_dump()}


@app.post("/api/records/{record_id}/reject")
def reject_record(record_id: str, req: RejectRequest) -> dict:
    try:
        updated = pipeline.reject_record(record_id=record_id, reason=req.reason)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"record": updated.model_dump()}


@app.get("/api/ledger")
def get_ledger() -> dict:
    try:
        invoices = pipeline.accounting.list_invoices()
        partners = [
            {
                "partner_code": p.partner_code,
                "name": p.name,
                "aliases": p.aliases,
                "registration_no": p.registration_no,
            }
            for p in pipeline.accounting.get_partners()
        ]
        tax_codes = [
            {"tax_code": t.tax_code, "rate": t.rate, "label": t.label}
            for t in pipeline.accounting.get_tax_codes()
        ]
        return {"invoices": invoices, "partners": partners, "tax_codes": tax_codes}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Accounting API unreachable: {exc}") from exc


@app.post("/api/reset")
def reset_all() -> dict:
    return pipeline.reset_all()
