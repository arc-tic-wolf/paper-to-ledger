# Paper-to-Ledger

**AI invoice intake with an 8-point deterministic verification gate and human-in-the-loop review workbench for Japanese business documents.**

Paper-to-Ledger automates monthly supplier invoice entry without blindly trusting LLM outputs. Multimodal AI extracts structured fields from PDFs (text-layer or image-only, single or multi-page) and scanned images, while an independent deterministic verification engine checks partner identity, Japanese Wareki dates, line-item math, per-tax-code floor rounding, duplicate invoices and handwritten payment alterations before anything touches the accounting ledger.

```mermaid
flowchart LR
    A["PDF / JPG Invoices"] --> B["Gemini 3.5 Flash-Lite<br/>Structured Extraction"]
    B --> C{"Deterministic<br/>Verification Gate<br/>(8 Checks)"}
    C -->|All checks pass| D["Auto-Register<br/>POST /invoices (:8080)"]
    C -->|Duplicate detected| E["Duplicate Blocked<br/>(Prevent Double Pay)"]
    C -->|Math, Partner or<br/>Fraud Risk Flag| F["Human Review Workbench<br/>(Side-by-Side Edit & Approve)"]
    F -->|Human Approved| D
```

## Key Capabilities

- **Native Multimodal Extraction (`google-genai` Interactions API):** Sends PDFs and scanned JPGs directly to `gemini-3.5-flash-lite` (configurable via `GEMINI_MODEL`) with strict Pydantic JSON schema enforcement (`store=False` for financial privacy) — avoiding brittle OCR pipelines and CJK-font PDF rasterization failures while averaging **2.67 seconds** per invoice.
- **8-Point Deterministic Verification Gate:**
  1. **Partner Master Resolution (`PARTNER_MATCH`):** Matches Japan's Qualified Invoice Registration Number (`登録番号`, e.g. `T1010001000101`) first, then normalized company name or Katakana/short aliases (e.g. `ヤマダ製作所` → `P-1001`) against live `GET /partners`.
  2. **Duplicate Invoice Guard (`DUPLICATE_CHECK`):** Pre-checks `(partner_code, invoice_number)` against `GET /invoices` and handles `409 DUPLICATE_INVOICE` to prevent double payments.
  3. **Date & Wareki Cross-Check (`DATE_VALIDATION`):** Independently parses Japanese Imperial era dates (`令和8年2月5日` → `2026-02-05`) and verifies `due_date >= issue_date`.
  4. **Currency Guard (`CURRENCY`):** Enforces integer JPY amounts.
  5. **Line Item & Tax Code Math (`LINE_MATH`):** Validates `quantity × unit_price == amount`, handles optional lump-sum (`式`) lines with `null` quantity or unit price, supports negative discount lines (`△ 30,000` → `-30000`) and maps 8% and 10% rates to `T08` and `T10`.
  6. **Per-Tax-Code Floor Reconciliation (`TOTAL_RECONCILIATION`):** Independently recalculates subtotal, per-code floored consumption tax (`floor(subtotal × rate)`) and grand total — flagging even a ¥1 supplier rounding discrepancy for human sign-off rather than silently altering the invoice.
  7. **Handwriting & Fraud Risk Gate (`HANDWRITING_RISK`):** Distinguishes benign internal receipt stamps (`受領 1/20 経理`) from high-risk handwritten modifications (such as crossed-out bank transfer details `お振込先`), holding payment alterations for mandatory human verification.
  8. **Extraction Confidence Gate (`CONFIDENCE`):** Holds extractions below `0.85` confidence for manual inspection.
- **Human-in-the-Loop Review Workbench:** Split-pane web UI showing the original PDF or scanned image beside deterministic check results, editable extracted fields, recalculation helpers, audit notes and live Accounting Ledger visibility.

## Screenshots & System Guide

- **Plain-English Behind-the-Scenes PDF Guide (3 pages):** [`docs/behind_the_scenes.pdf`](docs/behind_the_scenes.pdf)

| View | Screenshot | What It Shows |
|---|---|---|
| Multi-Page Auto-Posted | [`demo/screenshot_invoice_02.png`](demo/screenshot_invoice_02.png) | 2-page PDF (`OSK-26-0112`), 26 lines reconciled and auto-registered as `ACC-0002` |
| Handwritten Fraud Hold | [`demo/screenshot_invoice_08.png`](demo/screenshot_invoice_08.png) | Red-pen bank-account edit caught by `HANDWRITING_RISK` and held for human review |
| ¥1 Tax Rounding Hold | [`demo/screenshot_invoice_09.png`](demo/screenshot_invoice_09.png) | Printed ¥147,497 vs recalculated ¥147,496 caught by `TOTAL_RECONCILIATION` |
| Live Accounting Ledger | [`demo/screenshot_ledger.png`](demo/screenshot_ledger.png) | Registered ledger entries (`ACC-0001`–`ACC-0008`) and 5-supplier master on `:8080` |

![Paper-to-Ledger Review Workbench — Fraud-Risk Hold](demo/screenshot_invoice_08.png)

![Paper-to-Ledger Live Accounting Ledger](demo/screenshot_ledger.png)

## Quickstart (Single Command)

### 1. Setup

```bash
python -m venv .venv

# macOS / Linux
source .venv/bin/activate
# Windows (Git Bash)
source .venv/Scripts/activate

pip install -r requirements.txt
cp .env.example .env
```

Add your Gemini API key (free tier available at [Google AI Studio](https://aistudio.google.com/apikey)) to `.env`:

```env
GEMINI_API_KEY=your-key-here
```

### 2. Run Everything with One Command

```bash
python run.py
```

This single command:
1. Starts the local accounting ledger API (`accounting_api.py`) on `http://127.0.0.1:8080` if it is not already running.
2. Starts the Paper-to-Ledger Review Workbench on `http://127.0.0.1:8000` and opens it in your browser.

### 3. Optional: Headless CLI Batch Mode

```bash
python -m paper_to_ledger process invoices/
python -m paper_to_ledger reset
```

### 4. Run Automated Tests

```bash
pytest -v
```

## Configuration (`.env`)

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | *(required)* | Google AI Studio API key for multimodal extraction |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model invoked via `google-genai` Interactions API |
| `ACCOUNTING_API_URL` | `http://127.0.0.1:8080` | Target accounting system API base URL |
| `ACCOUNTING_API_KEY` | `demo-key-1234` | `X-API-Key` header sent to the accounting API |
| `APP_PORT` | `8000` | Port for the FastAPI Review Workbench |

## Workbench REST API

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/status` | Service health, KPIs, token usage and cost summary |
| `GET` | `/api/records` | All invoice records and pending files |
| `POST` | `/api/process-all` | Extract, verify and triage all invoices in `invoices/` |
| `POST` | `/api/upload` | Upload and immediately process a new PDF or JPG |
| `POST` | `/api/records/{id}/approve` | Re-verify human edits and post to accounting ledger |
| `POST` | `/api/records/{id}/reject` | Reject a held invoice with an audit note |
| `GET` | `/api/ledger` | Live view of registered invoices and partner master on `:8080` |
| `POST` | `/api/reset` | Clear local review state and reset `:8080` ledger |

## Project Structure

```text
paper-to-ledger/
├── accounting_api.py           # Local accounting ledger API (:8080)
├── run.py                      # Single-command launcher for both services
├── invoices/                   # 12 sample Japanese supplier invoices (PDF & JPG)
├── demo/                       # 1080p workbench & live ledger screenshots
├── docs/                       # Plain-English Behind-the-Scenes architecture PDF
├── paper_to_ledger/
│   ├── config.py               # Environment & .env settings
│   ├── models.py               # Pydantic schemas for extraction, verification & state
│   ├── accounting_client.py    # Typed HTTP client for the accounting API
│   ├── extractor.py            # Gemini 3.5 Flash-Lite Interactions API multimodal extractor
│   ├── verifier.py             # 8-point deterministic verification & triage gate
│   ├── pipeline.py             # End-to-end orchestrator & JSON state persistence
│   ├── server.py               # FastAPI backend for review workbench & uploads
│   ├── cli.py                  # Headless batch processing CLI
│   └── static/index.html       # Split-pane human review workbench UI
└── tests/
    ├── test_verifier.py        # Unit tests for all Japanese invoice & math edge cases
    └── test_integration.py     # Live roundtrip tests against accounting_api.py & FastAPI
```
