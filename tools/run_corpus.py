"""
Headless regression run over the whole corpus.

    python tools/run_corpus.py            # the five demo runs, in demo order
    python tools/run_corpus.py --all      # every sample, including the spares
    python tools/run_corpus.py -v         # also print each stage

Used during the build to prove the four edge cases behave, and useful before
a live demo to confirm the machine is in a known state.
"""
from __future__ import annotations

import os
import shutil
import sys
import uuid
import warnings

warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db  # noqa: E402
from app.config import SAMPLES_DIR, STORAGE_DIR, load_rules  # noqa: E402
from app.pipeline import RunContext, run_pipeline  # noqa: E402

DEMO_ORDER = [
    ("INV-A-clean.pdf", "approve_with_note", "happy path, partial bill against PO-2026-0041"),
    ("INV-C-scanned.pdf", "auto_approve", "EC-1 scanned image, OCR branch"),
    ("INV-D-partial.pdf", "auto_approve", "EC-2 the rest of PO-2026-0041, closes it"),
    ("INV-B-bundled.pdf", "auto_approve", "second happy path, sets up the duplicate"),
    ("INV-E-duplicate.pdf", "reject", "EC-3 same invoice, different bytes"),
    ("INV-F-missing.pdf", "hold_for_review", "EC-4 no invoice number, unreadable date"),
]
SPARES = [
    ("INV-G-overtol.pdf", "hold_for_review", "7.4% over the agreed unit price"),
    ("INV-H-newvendor.pdf", "reject", "vendor not in the registry"),
]

INVOICE_DIR = os.path.join(STORAGE_DIR, "invoices")


def run_one(name: str, verbose: bool = False):
    src = os.path.join(SAMPLES_DIR, name)
    if not os.path.exists(src):
        raise SystemExit(f"missing sample {name} - run tools/generate_invoices.py first")
    os.makedirs(INVOICE_DIR, exist_ok=True)
    dest = os.path.join(INVOICE_DIR, f"{uuid.uuid4().hex[:8]}_{name}")
    shutil.copyfile(src, dest)

    ctx = RunContext(run_id="run_" + uuid.uuid4().hex[:8], path=dest,
                     filename=name, source="corpus", cfg=load_rules())
    events: list[dict] = []
    run_pipeline(ctx, events.append)
    final = next(e for e in events if e["event"] == "run_completed")
    if verbose:
        for e in events:
            if e["event"] == "stage_completed":
                print(f"      {e['seq']} {e['label']:<24} {e['status']:<8} "
                      f"{e['duration_ms']:>6}ms  {str(e['summary'])[:90]}")
    return final


def main():
    verbose = "-v" in sys.argv
    plan = DEMO_ORDER + (SPARES if "--all" in sys.argv else [])

    db.init(reset=True)
    if os.path.isdir(INVOICE_DIR):
        for f in os.listdir(INVOICE_DIR):
            try:
                os.remove(os.path.join(INVOICE_DIR, f))
            except OSError:
                pass

    print(f"Running {len(plan)} invoice(s) against a freshly seeded database.\n")
    failures = 0
    for name, expected, why in plan:
        final = run_one(name, verbose)
        got = final.get("decision") or final.get("status")
        ok = got == expected
        failures += 0 if ok else 1
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {name:<22} {str(got):<18} expected {expected:<18} {why}")
        if not ok:
            for r in final.get("reason_chain") or []:
                print(f"         reason: {r}")
        if verbose:
            print()

    print()
    if failures:
        print(f"{failures} of {len(plan)} runs did not produce the expected decision.")
        return 1
    print(f"All {len(plan)} runs produced the expected decision.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
