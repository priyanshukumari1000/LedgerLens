# LedgerLens — invoice to decision

**Zamp AI Solutions Analyst case study · Problem Statement 1 (Finance / AP) · Submission A**

LedgerLens takes one vendor invoice PDF and returns one of four decisions —
**Auto-approve**, **Approve with note**, **Hold for review**, or **Reject** —
with every intermediate step visible as it happens and a written reason a
non-finance manager can read.

The screen is a conveyor: nine stage cards fill in as the invoice travels
through them, and each card keeps its output on screen. At the end of a run the
whole column is a readable transcript of what the process concluded at each
step. When a decision looks wrong, you can point at the stage that caused it.

---

## Run it

**Windows**

```
run.bat
```

**macOS / Linux**

```
./run.sh
```

Then open <http://127.0.0.1:8000>.

The script creates a virtual environment, installs dependencies, generates the
eight test invoices on first run, and starts the server. First run takes a few
minutes because the OCR model downloads; after that it starts in seconds.

Doing it by hand instead:

```
python -m venv .venv
.venv\Scripts\activate            # or: source .venv/bin/activate
pip install -r requirements.txt
python tools/generate_invoices.py
python -m uvicorn app.main:app --port 8000
```

Requires Python 3.10 or newer. Nothing else — no database server, no API key,
no system packages. OCR is `rapidocr-onnxruntime`, which is pip-installable
and carries its own model, so there is no Tesseract binary to install.

### Checking it without the browser

```
python tools/run_corpus.py --all
```

Resets the database, runs all eight invoices in demo order and asserts each
one's decision. This is the regression test, and it is worth running before a
live demo so the machine is in a known state.

---

## What to click, in order

The sample buttons on the left run in this sequence. Each one builds on the
last, so run them in order:

| # | Sample | What it demonstrates | Decision |
|---|---|---|---|
| 1 | Clean invoice | Happy path. Bills part of PO-2026-0041 with no sign on the document that it is partial. | Approve with note |
| 2 | Scanned image | **Edge case 1** — no text layer at all. The OCR stage appears where it was skipped before. | Auto-approve |
| 3 | Rest of the PO | **Edge case 2** — the remaining lines of PO-2026-0041. Expected amount is now the *remaining* balance, and the PO closes. | Auto-approve |
| 4 | Bundled lines | Second happy path. Sets up the duplicate. | Auto-approve |
| 5 | Re-sent invoice | **Edge case 3** — same invoice number as #4, regenerated so the bytes differ. | Reject |
| 6 | Fields missing | **Edge case 4** — no invoice number anywhere, date illegible. | Hold for review |

Two spares are kept for questions: **Over tolerance** (7.4% above the agreed
unit price) and **Unknown vendor** (not in the registry at all).

To start over, use **Reset demo data** on the dashboard. It clears every run
and restores the purchase orders to their opening balances.

---

## The four edge cases

### EC-1 · Scanned image with no text layer

`INV-C-scanned.pdf` is a 200 dpi flatbed scan, skewed by 1.4°, with zero
extractable characters. Stage 2 detects that and switches on stage 3, which is
skipped on every other run — the pipeline visibly grows a stage.

The interesting part is not that OCR runs, it is how the text is put back
together. OCR returns a cloud of boxes, not lines. Rows are reconstructed by
grouping boxes on `y − slope · x`, where the slope is measured from the
baseline angle of the detected boxes themselves. Rotating the image based on a
bounding rectangle was tried first and was unreliable; measuring the skew from
the text and correcting the coordinate system instead is both faster and far
more robust.

One quantity on the scan is illegible. Rather than guess it, the extractor
derives it from amount ÷ rate and marks the line `qty_inferred`, which the UI
shows with an asterisk and a footnote. The invoice still **auto-approves** at
83% mean OCR confidence, which is the point: the OCR branch is real, not a
fallback that always ends in a human hand-off.

### EC-2 · One PO split across two invoices

Run **Clean invoice**, then **Rest of the PO**.

The first invoice bills ₹56,000 against a ₹70,000 PO with nothing on the
document saying it is partial. Naive logic rejects that as a shortfall. R4
instead recognises partial billing — the invoice is under the expected amount
*and* every line is inside its ordered quantity — and returns **Approve with
note**. Stage 9 then writes the consumed quantities back to the PO.

On the second invoice the expected amount is no longer the PO total; it is the
₹14,000 **remaining**, which the invoice matches exactly. It auto-approves and
the PO closes. Two runs, two different decisions from the same PO, because
state moved between them. Watch the *expected* figure on the Match card change
between the two runs, and watch the PO master at the bottom of the dashboard.

### EC-3 · Duplicate with a different file

`INV-E-duplicate.pdf` carries the same vendor, invoice number and total as
`INV-B-bundled.pdf` but was regenerated, so the SHA-256 differs. Tier-1 hash
matching finds nothing. Tier 2 catches it on `(vendor_id, invoice_number)`.

The part worth pointing at is what the process declines to do: a rejected run
does **not** consume PO balance. A duplicate check that corrupts purchase-order
state is worse than no check at all. The Decide card shows `PO lines consumed:
none — balances untouched`.

### EC-4 · Critical fields missing

`INV-F-missing.pdf` has no invoice number printed anywhere and a date rendered
illegible. The extractor returns `null` with confidence 0 rather than
inventing a value, because every field must quote the literal text it was read
from and there is nothing to quote. That check runs in code
(`verify_against_source`), not on the model's good behaviour.

R1 fails, but the process does not stop at "incomplete" — it runs matching and
the remaining rules anyway, reports that the amount *would* have passed
tolerance against PO-2026-0052, and drafts a message naming exactly the two
missing fields. The reviewer learns this is a two-field fix, not an
investigation.

Note the deliberate policy choice: missing fields are a **hold**, not a
rejection. Only an unapproved vendor or a confirmed duplicate is a rejection.
Rejecting an invoice because a vendor forgot to print a number starts an
argument over a clerical omission.

---

## How it works

### Nine stages

| # | Stage | What it does |
|---|---|---|
| 1 | Ingest | Hash, store, count pages. Accepts upload or the watched `inbox/` folder. |
| 2 | Classify | Text-layer density plus a money-value check decides `digital` or `scanned`. |
| 3 | OCR | Only for scanned. Row reconstruction by measured skew. Records mean confidence. |
| 4 | Extract | Fields, confidences and a `source_quote` per value. Unverifiable values are discarded. |
| 5 | Normalise | Dates, money, currency, vendor key, PO key — and the tax posture. |
| 6 | Resolve vendor | Tax ID → legal name → alias → fuzzy, recording which one hit. |
| 7 | Match PO | Explicit reference → inferred by balance → inferred by line content. Then line alignment. |
| 8 | Validate | All seven rules, never short-circuited. |
| 9 | Decide | Decision table, memo, notification, and the PO write-back. |

### The LLM does one job

Stage 4 is the only stage that may call a model. Everything after it —
matching, tolerance arithmetic, duplicate detection, the verdict — is
deterministic Python. Two runs of the same invoice always produce the same
decision, which is the property a finance team needs. The model proposes facts;
code decides.

Extraction has two interchangeable backends:

- **`heuristic`** (default) — label-driven regex extraction with per-field
  confidence. No API key, so the process runs on a clean machine.
- **`claude`** — Anthropic tool-use with a strict JSON schema at temperature 0.
  Used automatically when `ANTHROPIC_API_KEY` is set.

```
set ANTHROPIC_API_KEY=sk-ant-...        # Windows
export ANTHROPIC_API_KEY=sk-ant-...     # macOS / Linux
```

The badge in the top bar shows which backend is live. Both return the same
shape and both are subject to the same source-quote verification, so swapping
them changes nothing downstream — which is the argument for the boundary being
where it is.

### Tolerance is computed against the remaining balance

Not the PO header. For matched lines:

```
expected = Σ (qty_ordered − qty_invoiced_to_date) × unit_price
```

For a first invoice against a fresh PO that equals the PO total, so the happy
path looks simple. For a second invoice it does not, and that is exactly what
makes EC-2 work.

Comparison is always tax-exclusive. The tax posture — whether line extendeds
sum to the subtotal (`separated`) or to the gross total (`embedded`) — is
decided before anything is compared. Get it wrong and every tolerance check is
off by the tax rate.

All money is `Decimal` with `ROUND_HALF_UP`. No floats in the decision path.

### The seven rules

| Code | Rule |
|---|---|
| R1 | Mandatory fields present |
| R2 | Vendor approved |
| R3 | Purchase order found and open |
| R4 | Amount within tolerance of the remaining balance |
| R5 | Quantity within goods received |
| R6 | Not a duplicate (hash → vendor+number → fuzzy signature) |
| R7 | Arithmetic internally consistent |

Every rule is evaluated on every run, including the ones that pass. A reviewer
needs to know that an invoice failed one check and passed six, not just that it
failed. The seven-square strip on the dashboard is built from that, and it is
what lets you scan fifty rows and see that every hold this week came from the
same rule.

Thresholds live in `config/rules.json` and are editable at
<http://127.0.0.1:8000/rules>. Change the global tolerance to 8, re-run the
over-tolerance invoice, and the verdict flips — the rules are data, not code.

---

## Project layout

```
app/
  config.py       paths and the editable rule configuration
  db.py           SQLite schema, seeding, audit helper
  extract.py      heuristic and claude extraction backends
  normalise.py    dates, money, vendor keys, tax posture
  matching.py     vendor resolution, PO matching, line alignment
  rules.py        the seven rules, decision table, memo, notification
  pipeline.py     the nine stages and the OCR layer
  main.py         FastAPI routes and the SSE stream
web/              three pages, one stylesheet, no build step
data/             vendors.csv and po_master.csv — the masters
samples/          the eight generated invoices
tools/
  generate_invoices.py   builds the corpus from four vendor templates
  run_corpus.py          headless regression over all eight
config/rules.json        thresholds
storage/                 SQLite database and stored invoice files
inbox/                   drop a PDF here and it is picked up in 5 seconds
```

The front end is three HTML files and three scripts with no build step, so
what you read is what runs.

---

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/runs` | Multipart PDF upload, returns `{run_id}` immediately |
| `GET` | `/api/runs/{id}/stream` | Server-sent events, one per stage transition |
| `GET` | `/api/runs/{id}` | Full record: stages, rules, extractions, decision, audit |
| `GET` | `/api/runs/{id}/export` | The decision record as JSON |
| `GET` | `/api/runs/{id}/document` | The original PDF |
| `POST` | `/api/runs/{id}/override` | Records a human override as a new audit event |
| `GET` | `/api/runs` | Filterable run list with per-rule results |
| `GET` | `/api/stats` | Dashboard KPIs |
| `GET` `PUT` | `/api/rules` | Read and write thresholds |
| `POST` | `/api/samples/{name}` | Fire a bundled sample |
| `POST` | `/api/demo/reset` | Reset runs and restore PO balances |

An override never mutates the original decision; it is recorded as a new audit
event alongside it.

---

## Assumptions

Stated rather than hidden, as the brief asks.

| Assumption | If it is wrong |
|---|---|
| One invoice per PDF | A splitting stage ahead of Classify |
| The PO master is authoritative and current | Needs an ERP read and a staleness check |
| Invoice currency equals PO currency | An FX stage plus a rate source and date convention |
| Goods receipts exist on PO lines | Degrade to two-way match; R5 becomes unavailable |
| No approval hierarchy beyond the ceiling | A routing table keyed on amount and cost centre |
| English-language invoices | A different OCR language pack and a localised prompt |

## Deliberately not built

- **No ERP write-back.** The output is a decision record and a JSON export.
  Wiring a real AP module is integration work, not process-design work.
- **No real email ingestion.** A watched folder stands in for IMAP. The
  interface between "a file arrived" and the pipeline is identical either way.
- **No learning loop.** Overrides are recorded; nothing reads them yet.
- **No multi-user auth.** A single operator is assumed.
- **Line matching is greedy, not optimal.** A Hungarian assignment would be
  marginally better on invoices with many near-identical lines; greedy matching
  with unit-price tie-breakers handles the realistic cases and is far easier to
  explain on screen.

## What would come next

1. **Learn from overrides.** Every override is a labelled example. After a few
   hundred, per-vendor tolerances and confidence thresholds can be fitted
   rather than configured.
2. **Vendor-specific extraction profiles.** After five invoices from one
   vendor the field positions are known; cache a layout profile and fall back
   to the model only when it fails.
3. **Batch mode** with a queue view, which is what a real month-end looks like.
4. **ERP write-back** behind a feature flag with a dry-run mode.
5. **A reviewer inbox** — a keyboard-first work queue for held invoices.
