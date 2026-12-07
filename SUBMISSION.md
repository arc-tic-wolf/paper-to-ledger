# Submission

- Name: Aninda Sadman
- Submission date (YYYY-MM-DD): 2026-12-07
- Hours actually spent: 3.5 hours
- Repository / how to run it: `https://github.com/arc-tic-wolf/paper-to-ledger` — run `python run.py` (see `README.md`)

## 1. Understanding the request

**What the client described:** The CEO wants AI to read incoming supplier invoices (mixed layouts, text PDFs, image-only PDFs, copier scans and occasional handwritten notes) and enter them automatically into the existing accounting system to eliminate month-end overtime and prevent typos or double payments.

**The problem I actually set out to solve:** Blind end-to-end auto-posting of financial documents is dangerous — a single misread digit, an unregistered supplier, a ¥1 tax rounding discrepancy or a handwritten bank-account override can cause accounting errors or wire fraud. The real problem is **safe invoice triage**: automate the clean, verifiable majority straight into the accounting ledger while deterministically catching exceptions and routing only the risky or invalid invoices to a fast side-by-side human review queue.

## 2. What you would have asked the client

| What you wanted to ask | The assumption you made | Why |
|---|---|---|
| When a supplier's printed total differs by ¥1 from the accounting system's floor-rounded tax calculation (as on `invoice_09.pdf`), should accounting auto-adjust to match the ERP or contact the supplier for a corrected invoice? | Never auto-adjust; hold the invoice in human review and display both printed and recalculated figures with an explicit reviewer action. | Silently altering a vendor's legal invoice amount violates audit integrity under Japan's Qualified Invoice System (インボイス制度). |
| How should handwritten modifications to bank transfer details (`お振込先`, as on `invoice_08.jpg`) be handled? | Treat any handwritten alteration to bank details, amounts or dates as a critical hold requiring out-of-band human verification, while allowing benign internal receipt stamps (`受領 1/20 経理`). | Handwritten bank-account edits are a classic payment-fraud or BEC vector even though bank details are not part of the accounting API payload. |
| What is the approval workflow when an invoice arrives from a new supplier not yet in `/partners` (as on `invoice_10.jpg`)? | Block registration with a clear "Partner not in master" message and hold in the review queue until finance adds the vendor to the ERP master. | The accounting API strictly rejects unknown `partner_code` values (`400 PARTNER_NOT_FOUND`), and vendor onboarding requires separate KYC and bank verification. |
| Are all incoming invoices strictly in JPY and subject only to 8% (`T08`) or 10% (`T10`) consumption tax? | Assume JPY and `T08`/`T10` only for auto-posting; reject or hold any other currency or tax rate (such as 0% tax-exempt exports). | Matches the current accounting API contract (`Only JPY is supported`, `/tax-codes` returns `T08` and `T10`). |
| Should duplicate invoice detection block silently or alert staff? | Block registration both pre-flight and on `409 DUPLICATE_INVOICE`, and display the existing `accounting_id` in the audit queue. | Directly addresses the CEO's concern about nearly paying the same invoice twice while giving staff traceable evidence. |

## 3. Scoping decisions

**What you built**
- **Native multimodal extraction (`gemini-3.5-flash-lite`)** supporting text PDFs, multi-page PDFs, image-only PDFs and skewed JPG scans through one unified pipeline.
- **8-point deterministic verification gate** covering partner T-number and alias resolution, duplicate detection, Wareki (`令和`) date cross-checking, line-level math, `△` negative discounts, per-tax-code floor tax reconciliation, handwritten fraud-risk classification and confidence gating.
- **Split-pane Human Review Workbench** (FastAPI + single-page HTML/JS) displaying the original PDF or scan beside verification badges, editable fields, audit notes and live `:8080` ledger inspection.
- **Single-command launcher (`python run.py`)**, headless CLI mode, pluggable LLM provider support (`Gemini`, `OpenAI` and `Anthropic Claude` via `.env`) and a 16-test `pytest` unit and integration suite.

**What you left out, and why**
- **Email/folder watcher & SSO authentication:** Out of scope for an 8-hour local prototype; the CEO explicitly asked "to see something working first" on the 12 sample files.
- **Database migrations / multi-user locking (PostgreSQL):** Used atomic JSON persistence (`data/intake_state.json`) to keep setup zero-dependency; easy to swap behind the pipeline interface later.
- **Automated vendor master creation:** Intentionally omitted because creating suppliers in an accounting system is a high-privilege financial control, not an intake agent task.

## 4. Design and technology choices

**End-to-end flow:** `PDF/JPG File → Gemini 3.5 Flash-Lite (Structured JSON, temperature=0.0, store=False) → 8-Point Deterministic Verifier → Auto-POST to /invoices OR Hold in Review Workbench → Human Edit/Approve → POST /invoices`.

- **Provider-agnostic extraction layer (`InvoiceExtractor`):** Although all 12 sample invoices were live-tested on `gemini-3.5-flash-lite` (free tier, 2.67s avg), the extractor is decoupled behind a clean `InvoiceExtractor` interface with drop-in **OpenAI** (Responses API) and **Anthropic Claude** (Messages API) adapters selectable via `LLM_PROVIDER` in `.env` — avoiding vendor lock-in.
- **Decided against `gemini-3.8-flash` after live benchmarking:** I initially tested `gemini-3.8-flash` on `invoice_01.pdf`, which took **104–122 seconds** due to server-side thinking tokens (2,745 total tokens; `thinking_level="minimal"` is unsupported on that model). Switching to `gemini-3.5-flash-lite` cut latency **38×** to an average of **2.67 seconds** across all 12 invoices with identical 12/12 accuracy.
- **Decided against OCR + Regex/Template pipelines (Tesseract / pdfplumber):** Text-layer PDFs omit embedded CJK fonts in naive rasterizers, copier scans are skewed and contain red-pen handwriting, and layouts vary by supplier — native multimodal vision handles all three cleanly.
- **Decided against an LLM-as-Judge verifier:** Arithmetic, tax floor rounding, Wareki date conversion and duplicate detection must be 100% deterministic Python code, never probabilistic LLM guesses.
- **Python + FastAPI + Vanilla HTML/JS:** Keeps the stack unified with `accounting_api.py`, starts with one command (`python run.py`) and avoids Node/build-toolchain friction for reviewers.

## 5. How you used AI, and how you checked it

**What you delegated to AI**
- Multimodal visual reading of heterogeneous Japanese invoice layouts, multi-page line-item tables (`invoice_02.pdf`), skewed scans, `△` negative discount signs (`invoice_12.jpg`), Wareki dates (`invoice_11.jpg`) and visual detection/classification of handwritten stamps and red-pen edits (`invoice_04.jpg`, `invoice_08.jpg`).
- Explicitly instructed the model *never* to "fix" or silently recalculate printed totals so downstream verification can detect genuine supplier math errors.

**How you verified the output**
- Independent Python verification gate (`paper_to_ledger/verifier.py`) checks every extracted invoice against live `/partners`, `/tax-codes` and `/invoices` before any `POST /invoices` call:
  - Cross-checks `issue_date_raw`/`due_date_raw` through a deterministic Wareki regex parser (`令和N年 = 2018 + N`).
  - Recomputes every line (`quantity × unit_price == amount`), subtotal, per-tax-code `math.floor(subtotal × rate)` and grand total.
  - Verifies supplier identity by exact `T-number` first, then NFKC-normalized name and aliases.
  - Enforces a deterministic handwriting fraud gate and confidence threshold (`>= 0.85`).

**A case where the AI got it wrong**
- Two concrete observations from the live 12-invoice run:
  1. **Missing unit glyphs on text-layer PDFs (`invoice_01.pdf`):** Because the generated text-layer PDFs omit rendered glyphs for Japanese unit labels (`個`, `箱`) in the visual layer, the model fell back to `"式"` on lines 1–2 of `invoice_01.pdf` (`精密部品A-100`, `精密部品B-220`), whereas on `invoice_07.jpg` (the scanned copy of the exact same invoice) it read `"個"` accurately. While the accounting API accepts `"式"`, unit-sensitive inventory workflows would need a hybrid text-layer check or supplier-item defaults.
  2. **Ambiguous red-pen cross-outs (`invoice_08.jpg`):** Where `1234567` was struck through in red pen and overwritten with `5 に変更`, the model transcribed `1234567 5 に変更` — correctly triggering our `bank_account_change` fraud gate, while demonstrating why struck-through handwritten payment edits must always be routed to a human rather than auto-parsed into a new account number.

## 6. Integrating with the accounting system

- Dynamically loads `/partners`, `/tax-codes` and `/invoices` at verification time (never hardcoding master data).
- Enforces `YYYY-MM-DD`, integer JPY amounts, `null` for blank lump-sum `quantity` or `unit_price` fields, `T08` and `T10` tax codes and exact floor-per-code tax arithmetic.
- Live batch run across all 12 sample invoices (8 auto-registered `ACC-0001` through `ACC-0008`, 1 duplicate blocked, 3 held for human review):

| Invoice | Result | How you handled it |
|---|---|---|
| `invoice_01.pdf` | Auto-registered (`ACC-0001`) | Clean baseline (`P-1001`, `YM-2026-0107`, ¥334,400); null qty and unit price preserved on freight line |
| `invoice_02.pdf` | Auto-registered (`ACC-0002`) | 2-page PDF (`P-1004`, `OSK-26-0112`, ¥1,560,988); all 26 line items extracted and reconciled in 4.49s |
| `invoice_03.pdf` | Auto-registered (`ACC-0003`) | Mixed 8% (`T08`) and 10% (`T10`) lines (`P-1003`, `TF-2026-0115`, ¥125,357); per-code floor tax verified |
| `invoice_04.jpg` | Auto-registered (`ACC-0004`) | Benign `受領 1/20 経理` receipt stamp classified as `info` (`P-1002`, `SATO-260118`, ¥240,900) |
| `invoice_05.jpg` | Auto-registered (`ACC-0005`) | Scanned JPG with multiple `式` lump-sum lines (`P-1005`, `MIT-2026-011`, ¥436,700) |
| `invoice_06.jpg` | Auto-registered (`ACC-0006`) | Katakana alias `ヤマダ製作所` resolved to `P-1001` via T-number and alias master (`YM-2026-0122`, ¥102,300) |
| `invoice_07.jpg` | Duplicate blocked | Scanned copy of `YM-2026-0107`; blocked pre-flight referencing `ACC-0001` (also guarded against `409 DUPLICATE_INVOICE`) |
| `invoice_08.jpg` | Held for human review | Red-pen handwritten bank-account alteration (`1234567 5 に変更`) + `至急` flagged as critical `HANDWRITING_RISK` |
| `invoice_09.pdf` | Held for human review | Image-only PDF with ¥1 printed total mismatch (`¥147,497` printed vs `¥147,496` recalculated; avoids `422 AMOUNT_MISMATCH`) |
| `invoice_10.jpg` | Held for human review | Unregistered supplier `新星ロジスティクス株式会社` (`T9090009000909`) not in `/partners`; avoids `400 PARTNER_NOT_FOUND` |
| `invoice_11.jpg` | Auto-registered (`ACC-0007`) | Wareki dates `令和8年2月5日` and `令和8年3月31日` converted and cross-checked to `2026-02-05` and `2026-03-31` (`P-1002`, ¥125,070) |
| `invoice_12.jpg` | Auto-registered (`ACC-0008`) | Japanese negative discount notation `△ 30,000` parsed as `-30000` (`P-1005`, `MIT-2026-014`, ¥594,000) |

## 7. Cost, limits, and risk in production

Based on actual measured usage across the 12-invoice batch (`gemini-3.5-flash-lite`: 19,232 input tokens + 7,120 output tokens = 26,352 total tokens across 12 invoices):

- **Cost per invoice** (and what makes it up): **~\$0.00040 per invoice** on paid tier (measured average: 1,603 input tokens at \$0.10/1M + 593 output JSON tokens at \$0.40/1M; ranges from \$0.00028 for a 1-page PDF to \$0.00106 for the 2-page, 26-line `invoice_02.pdf`). Free tier costs \$0 for development, though production must use Paid Tier so Google does not train on financial documents.
- **Monthly cost at 1,000 invoices per month**: **~\$0.40/month** in LLM API spend (negligible compared to accounting staff overtime; hosting on a single small container plus managed Postgres adds ~\$15–\$30/month).
- **Processing time per invoice**: Measured average **2.67 seconds** per invoice (range **1.85s–4.49s**; 32.0s total for all 12 invoices sequentially). With 5–10 concurrent async workers, 1,000 invoices finish in ~5–9 minutes.
- **Where this breaks first**:
  1. **Accounting API rate limits and concurrency:** Synchronous posting without a job queue (e.g., Celery/Cloud Tasks) and retry/backoff will hit rate limits or transient 5xx errors at month-end spikes.
  2. **Master-data drift:** If suppliers change names, merge or add new bank accounts without updating `/partners`, false review holds increase — or worse, bank details change silently if bank accounts are not stored in the partner master.
  3. **Multi-invoice PDFs:** Real office scanners often batch 10 invoices into one multi-page PDF; a page-splitting step is needed before extraction.
- **How you would find out if something was registered incorrectly**:
  1. **Audit trail + immutable source linkage:** Store `file_sha256`, raw extracted JSON, verification report, reviewer ID and `accounting_id` for every entry.
  2. **Daily reconciliation & anomaly alerts:** Compare posted invoice totals against bank payment batches, flag statistical outliers per supplier (e.g. >3× historical average) and require two-person sign-off above a JPY threshold.
  3. **Random QA sampling:** Route 5% of auto-registered invoices to periodic spot-checks to measure silent extraction drift over time.

## 8. What you would do with another 8 hours

1. **Automated email/folder ingestion & multi-invoice PDF splitting (Priority 1):** Watch an accounting inbox or shared copier folder and split batched multi-invoice PDFs into individual documents before extraction. **Why #1:** Staff still have to upload files manually today; removing that friction delivers the biggest immediate reduction in month-end overtime for the CEO's team.
2. **PostgreSQL audit log, async job queue & bank-account master cross-check (Priority 2):** Replace local JSON persistence with PostgreSQL, add exponential-backoff worker retries and validate extracted `お振込先` bank details against a verified supplier bank master. **Why #2:** Once ingestion is automated, concurrency and subtle wire-fraud (BEC) attacks without red-pen markings become the primary operational and financial risks.
3. **Golden 50+ invoice evaluation harness & regression suite (Priority 3):** Build a labeled Japanese invoice benchmark set to track field-level precision, recall and confidence calibration across Gemini, OpenAI and Claude updates. **Why #3:** Automated regression scoring pays off continuously after the core ingestion pipeline and financial controls are in place, preventing silent accuracy drift when prompts or model versions change.
