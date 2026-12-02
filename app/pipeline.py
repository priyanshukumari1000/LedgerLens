"""
The nine stages.

Every stage has the same signature - it takes the run context, mutates it,
and returns (summary, payload). That uniformity is what makes the live run
view trivial to build and lets a stage be added later without touching the UI.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import warnings
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable

from . import db, extract as extract_mod, matching, normalise as norm_mod, rules as rules_mod
from .config import STORAGE_DIR, extraction_backend, load_rules

warnings.filterwarnings("ignore")


# ---------------------------------------------------------------------------
@dataclass
class RunContext:
    run_id: str
    path: str
    filename: str
    source: str = "upload"
    file_sha256: str = ""
    page_count: int = 0
    doc_type: str = "digital"
    text_lines: list = field(default_factory=list)
    source_text: str = ""
    page_images: list = field(default_factory=list)
    ocr_engine: str | None = None
    ocr_confidence: float | None = None
    extracted: dict = field(default_factory=dict)
    record: dict = field(default_factory=dict)
    vendor_match: dict = field(default_factory=dict)
    vendor: dict | None = None
    match: dict = field(default_factory=dict)
    align: dict = field(default_factory=lambda: {"pairs": [], "matched": [],
                                                 "unmatched_on_invoice": [],
                                                 "unbilled_on_po": []})
    ex_tax_amount: Decimal | None = None
    ex_tax_basis: str = ""
    rule_results: list = field(default_factory=list)
    decision: dict = field(default_factory=dict)
    flags: dict = field(default_factory=dict)
    cfg: dict = field(default_factory=load_rules)
    backend: str = "heuristic"
    extraction_confidence: float = 0.0
    match_confidence: float = 0.0


def _j(obj):
    """JSON-safe conversion (Decimals, sqlite Rows, nested structures)."""
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _j(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_j(v) for v in obj]
    try:
        import sqlite3
        if isinstance(obj, sqlite3.Row):
            return {k: _j(obj[k]) for k in obj.keys()}
    except Exception:
        pass
    return obj


# ---------------------------------------------------------------------------
# shared text helpers
# ---------------------------------------------------------------------------
def _rows_from_boxes(items: list[dict], slope: float = 0.0) -> list[str]:
    """
    Group OCR boxes into visual rows, then read each row left to right.

    `slope` is the page's measured text skew (dy/dx). Rows are grouped on
    ``y - slope * x`` so a tilted scan is handled by a coordinate transform
    rather than by rotating the image, which is both faster and far more
    reliable than estimating the angle from a bounding rectangle.

    The comparison is against the row's own anchor, not the previous box.
    Chaining off the previous box lets a row drift down the page and swallow
    everything below it, which turns a readable invoice into one unparseable
    line.
    """
    if not items:
        return []
    for it in items:
        it["k"] = it["y"] - slope * it["x"]
    items.sort(key=lambda i: i["k"])
    heights = sorted(i["h"] for i in items)
    median_h = heights[len(heights) // 2] or 12.0
    tol = max(8.0, median_h * 0.55)

    rows: list[list[dict]] = []
    anchor = None
    for it in items:
        if anchor is None or abs(it["k"] - anchor) > tol:
            rows.append([it])
            anchor = it["k"]
        else:
            rows[-1].append(it)
            anchor = sum(x["k"] for x in rows[-1]) / len(rows[-1])

    out = []
    for row in rows:
        row.sort(key=lambda i: i["x"])
        out.append(" ".join(i["t"] for i in row).strip())
    return [r for r in out if r]


def _measure_slope(boxes) -> float:
    """Median baseline slope across detected text boxes."""
    import math
    slopes = []
    for box in boxes:
        (x0, y0), (x1, y1) = box[0], box[1]
        if abs(x1 - x0) < 20:
            continue
        ang = math.atan2(y1 - y0, x1 - x0)
        if abs(ang) < math.radians(20):
            slopes.append(math.tan(ang))
    if not slopes:
        return 0.0
    slopes.sort()
    return slopes[len(slopes) // 2]


def ocr_pages(path: str, dpi: int = 300):
    """
    OCR every page. rapidocr-onnxruntime first (pip-only, no system binary),
    pytesseract second. Returns (lines, mean_confidence_pct, engine_name).
    """
    import fitz
    from PIL import Image

    doc = fitz.open(path)
    images = []
    for page in doc:
        pix = page.get_pixmap(dpi=dpi)
        images.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
    doc.close()

    try:
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR
        engine = RapidOCR()
        lines, confs = [], []
        for img in images:
            res, _ = engine(np.array(img))
            if not res:
                continue
            slope = _measure_slope([r[0] for r in res])
            items = []
            for box, text, conf in res:
                ys = [p[1] for p in box]
                xs = [p[0] for p in box]
                items.append({"y": sum(ys) / len(ys), "x": min(xs),
                              "h": max(ys) - min(ys), "t": text})
                confs.append(float(conf))
            lines.extend(_rows_from_boxes(items, slope))
        mean = round(100.0 * sum(confs) / len(confs), 1) if confs else 0.0
        return lines, mean, "rapidocr-onnxruntime"
    except ImportError:
        pass

    try:
        import pytesseract
        from pytesseract import Output
        lines, confs = [], []
        for img in images:
            data = pytesseract.image_to_data(img, config="--psm 6", output_type=Output.DICT)
            items = []
            for i, text in enumerate(data["text"]):
                if not text.strip():
                    continue
                conf = float(data["conf"][i])
                if conf < 0:
                    continue
                confs.append(conf)
                items.append({"y": data["top"][i] + data["height"][i] / 2,
                              "x": data["left"][i], "h": data["height"][i],
                              "t": text.strip()})
            lines.extend(_rows_from_boxes(items))
        mean = round(sum(confs) / len(confs), 1) if confs else 0.0
        return lines, mean, "tesseract"
    except Exception as exc:
        raise RuntimeError(
            "No OCR engine available. Install one with: "
            "pip install rapidocr-onnxruntime"
        ) from exc


def s1_ingest(ctx: RunContext):
    import pdfplumber
    with open(ctx.path, "rb") as fh:
        raw = fh.read()
    ctx.file_sha256 = hashlib.sha256(raw).hexdigest()
    with pdfplumber.open(ctx.path) as pdf:
        ctx.page_count = len(pdf.pages)
    size_kb = len(raw) / 1024
    return (f"{ctx.page_count} page{'s' if ctx.page_count != 1 else ''} · "
            f"{size_kb:.0f} KB · sha {ctx.file_sha256[:10]}",
            {"filename": ctx.filename, "source": ctx.source, "bytes": len(raw),
             "sha256": ctx.file_sha256, "pages": ctx.page_count})


def s2_classify(ctx: RunContext):
    import pdfplumber
    chars, texts = 0, []
    with pdfplumber.open(ctx.path) as pdf:
        for page in pdf.pages:
            t = page.extract_text() or ""
            texts.append(t)
            chars += len(t.strip())
    mean = chars / max(1, ctx.page_count)
    joined = "\n".join(texts)
    has_numbers = bool(re.search(r"\d[\d,]*\.\d{2}", joined))

    if mean < 50 or not has_numbers:
        ctx.doc_type = "scanned"
        why = (f"only {mean:.0f} extractable characters per page"
               if mean < 50 else "a text layer exists but carries no money values")
    else:
        ctx.doc_type = "digital"
        why = f"{mean:.0f} extractable characters per page with money values present"
        ctx.text_lines = [ln.strip() for ln in joined.splitlines() if ln.strip()]
        ctx.source_text = joined

    return (f"{ctx.doc_type} · {chars:,} chars · "
            f"OCR {'required' if ctx.doc_type == 'scanned' else 'not required'}",
            {"doc_type": ctx.doc_type, "chars": chars, "chars_per_page": round(mean, 1),
             "has_money_values": has_numbers, "reason": why})


def s3_ocr(ctx: RunContext):
    if ctx.doc_type != "scanned":
        return None, None  # signals "skipped"
    t0 = time.time()
    lines, conf, engine = ocr_pages(ctx.path)
    ctx.text_lines = lines
    ctx.source_text = "\n".join(lines)
    ctx.ocr_confidence = conf
    ctx.ocr_engine = engine
    floor = ctx.cfg["ocr_confidence_floor"]
    if conf < floor:
        ctx.flags["low_ocr_confidence"] = True
    return (f"{engine} · {len(lines)} text rows · mean confidence {conf:.1f}% · "
            f"{time.time() - t0:.1f}s",
            {"engine": engine, "mean_confidence": conf, "rows": len(lines),
             "below_floor": conf < floor, "floor": floor,
             "sample": lines[:12]})


def s4_extract(ctx: RunContext):
    ctx.backend = extraction_backend()
    if ctx.backend == "claude":
        try:
            ctx.extracted = extract_mod.extract_claude(ctx.text_lines, ctx.page_images)
        except Exception as exc:
            ctx.flags["extraction_degraded"] = str(exc)
            ctx.backend = "heuristic (claude call failed)"
            ctx.extracted = extract_mod.extract_heuristic(ctx.text_lines)
    else:
        ctx.extracted = extract_mod.extract_heuristic(ctx.text_lines)

    discarded = extract_mod.verify_against_source(ctx.extracted, ctx.source_text)
    if discarded:
        ctx.flags["unverified_fields"] = discarded

    confs = [(ctx.extracted.get(f) or {}).get("confidence", 0.0)
             for f in ("invoice_number", "invoice_date", "total_amount")]
    base = min(confs) if confs else 0.0
    if ctx.flags.get("low_ocr_confidence"):
        base *= 0.85
    ctx.extraction_confidence = round(base, 3)

    found = [f for f in extract_mod.FIELDS
             if (ctx.extracted.get(f) or {}).get("value") not in (None, "")]
    n_lines = len(ctx.extracted.get("line_items") or [])
    return (f"{len(found)}/{len(extract_mod.FIELDS)} fields · {n_lines} line item(s) · "
            f"backend {ctx.backend} · confidence {ctx.extraction_confidence:.2f}",
            {"backend": ctx.backend, "fields": _j(ctx.extracted),
             "discarded": discarded,
             "confidence": ctx.extraction_confidence})


def s5_normalise(ctx: RunContext):
    ctx.record = norm_mod.normalise(ctx.extracted)
    return (f"tax posture: {ctx.record['tax_posture']} — {ctx.record['tax_posture_reason']}",
            {"trail": _j(ctx.record["trail"]),
             "tax_posture": ctx.record["tax_posture"],
             "tax_posture_reason": ctx.record["tax_posture_reason"],
             "line_items": _j(ctx.record["line_items"])})


def s6_vendor(ctx: RunContext):
    ctx.vendor_match = matching.resolve_vendor(
        ctx.record, int(ctx.cfg["vendor_fuzzy_threshold"]))
    ctx.vendor = ctx.vendor_match["vendor"]
    if ctx.vendor and not ctx.record.get("currency"):
        ctx.record["currency"] = ctx.vendor["default_currency"]
    name = ctx.vendor["legal_name"] if ctx.vendor else "unknown vendor"
    approved = "approved" if (ctx.vendor and ctx.vendor["is_approved"]) else "not approved"
    return (f"{name} · matched by {ctx.vendor_match['strategy']} · {approved}",
            {"strategy": ctx.vendor_match["strategy"],
             "score": ctx.vendor_match["score"],
             "reason": ctx.vendor_match["reason"],
             "vendor": _j(dict(ctx.vendor)) if ctx.vendor else None})


def s7_match(ctx: RunContext):
    rate = 18.0
    if ctx.record.get("po_reference"):
        rows = db.query("SELECT tax_rate_pct FROM po_lines WHERE po_number = ? LIMIT 1",
                        (ctx.record["po_reference"],))
        if rows:
            rate = rows[0]["tax_rate_pct"]
    ctx.ex_tax_amount, ctx.ex_tax_basis = norm_mod.ex_tax_amount(
        ctx.record["tax_posture"], ctx.record.get("subtotal"),
        ctx.record.get("total_amount"), ctx.record.get("tax_amount"), rate)

    tol = ctx.cfg["global_tolerance_pct"]
    ctx.match = matching.match_po(ctx.record, ctx.vendor, ctx.ex_tax_amount, tol,
                                  int(ctx.cfg["line_fuzzy_threshold"]))
    ctx.match_confidence = ctx.match["confidence"]

    if ctx.match.get("lines"):
        ctx.align = matching.align_lines(ctx.record["line_items"], ctx.match["lines"],
                                         int(ctx.cfg["line_fuzzy_threshold"]))

    if ctx.match.get("po_number"):
        summary = (f"{ctx.match['po_number']} matched by {ctx.match['strategy']} · "
                   f"{len(ctx.align['matched'])} of {len(ctx.record['line_items'])} line(s) aligned · "
                   f"expected {ctx.match['expected_amount']}")
    else:
        summary = f"no PO matched — {ctx.match['reason']}"

    return (summary, {
        "po_number": ctx.match.get("po_number"),
        "strategy": ctx.match.get("strategy"),
        "reason": ctx.match.get("reason"),
        "confidence": ctx.match_confidence,
        "expected_amount": str(ctx.match["expected_amount"]) if ctx.match.get("expected_amount") else None,
        "ex_tax_amount": str(ctx.ex_tax_amount) if ctx.ex_tax_amount is not None else None,
        "ex_tax_basis": ctx.ex_tax_basis,
        "candidates": _j(ctx.match.get("candidates")),
        "pairs": _j([{
            "invoice": p["invoice_line"], "po": dict(p["po_line"]) if p["po_line"] else None,
            "similarity": p["similarity"],
        } for p in ctx.align["pairs"]]),
        "unbilled_on_po": _j([dict(r) for r in ctx.align["unbilled_on_po"]]),
    })


def s8_validate(ctx: RunContext):
    ctx.rule_results = rules_mod.evaluate(ctx)
    counts = {}
    for r in ctx.rule_results:
        counts[r["result"]] = counts.get(r["result"], 0) + 1
    parts = [f"{counts.get(k, 0)} {k}" for k in ("pass", "warn", "fail", "skip")
             if counts.get(k)]
    return (" · ".join(parts), {"rules": _j(ctx.rule_results)})


def s9_decide(ctx: RunContext):
    ctx.decision = rules_mod.decide(ctx, ctx.rule_results)
    memo = rules_mod.build_memo(ctx, ctx.rule_results, ctx.decision)
    notification = rules_mod.build_notification(ctx, ctx.rule_results, ctx.decision)
    ctx.decision["memo_md"] = memo
    ctx.decision["notification"] = notification

    # Consume PO balance only on an approval. A duplicate rejection that
    # corrupts PO state is worse than no duplicate check at all.
    consumed = []
    if ctx.decision["verdict"] in ("auto_approve", "approve_with_note") and ctx.match.get("po_number"):
        for pair in ctx.align["matched"]:
            ili, pl = pair["invoice_line"], pair["po_line"]
            if ili["qty"] is None:
                continue
            new_qty = float(pl["qty_invoiced_to_date"]) + float(ili["qty"])
            new_amt = float(pl["amount_invoiced_to_date"]) + float(ili["line_total"] or 0)
            db.execute(
                "UPDATE po_lines SET qty_invoiced_to_date = ?, amount_invoiced_to_date = ? "
                "WHERE po_number = ? AND line_no = ?",
                (new_qty, new_amt, pl["po_number"], pl["line_no"]))
            consumed.append({"po_line": pl["line_no"], "qty": ili["qty"],
                             "qty_invoiced_to_date": new_qty})
        remaining = matching.remaining_balance(
            db.query("SELECT * FROM po_lines WHERE po_number = ?", (ctx.match["po_number"],)))
        if remaining <= 0:
            db.execute("UPDATE po_lines SET po_status = 'closed' WHERE po_number = ?",
                       (ctx.match["po_number"],))
            ctx.flags["po_closed"] = ctx.match["po_number"]

    return (rules_mod.VERDICTS[ctx.decision["verdict"]] +
            (f" · {ctx.decision['note']}" if ctx.decision.get("note") else ""),
            {"verdict": ctx.decision["verdict"],
             "reason_chain": ctx.decision["reason_chain"],
             "note": ctx.decision.get("note"),
             "next_action": ctx.decision["next_action"],
             "memo_md": memo, "notification": notification,
             "po_consumed": consumed, "po_closed": ctx.flags.get("po_closed"),
             "extraction_confidence": ctx.extraction_confidence,
             "match_confidence": ctx.match_confidence})


PIPELINE = [
    ("ingest", "Ingest", s1_ingest),
    ("classify", "Classify document", s2_classify),
    ("ocr", "OCR", s3_ocr),
    ("extract", "Extract to schema", s4_extract),
    ("normalise", "Normalise", s5_normalise),
    ("vendor", "Resolve vendor", s6_vendor),
    ("match_po", "Match purchase order", s7_match),
    ("validate", "Validate", s8_validate),
    ("decide", "Decide and persist", s9_decide),
]


# ---------------------------------------------------------------------------
def run_pipeline(ctx: RunContext, emit: Callable[[dict], None]) -> RunContext:
    """Execute all nine stages, emitting one event per stage transition."""
    started = time.time()
    db.execute(
        "INSERT INTO runs (id, created_at, source, filename, file_sha256, status) "
        "VALUES (?,?,?,?,?,?)",
        (ctx.run_id, rules_mod.utcnow(), ctx.source, ctx.filename, "", "running"))
    db.audit(ctx.run_id, "run_created", {"filename": ctx.filename, "source": ctx.source})

    for seq, (name, label, fn) in enumerate(PIPELINE, start=1):
        emit({"event": "stage_started", "run_id": ctx.run_id, "seq": seq,
              "name": name, "label": label, "status": "running"})
        t0 = time.time()
        started_at = rules_mod.utcnow()
        try:
            summary, payload = fn(ctx)
            if summary is None:
                status, summary, payload = "skipped", "not required for this document", {}
            else:
                worst = None
                if name == "validate":
                    worst = max((r["result"] for r in ctx.rule_results),
                                key=lambda r: {"pass": 0, "skip": 0, "warn": 1, "fail": 2}[r])
                status = {"fail": "fail", "warn": "warn"}.get(worst, "done")
        except Exception as exc:
            import traceback
            status = "failed"
            summary = f"{type(exc).__name__}: {exc}"
            payload = {"traceback": traceback.format_exc()}

        ms = int((time.time() - t0) * 1000)
        db.execute(
            "INSERT INTO stages (run_id, seq, name, label, status, started_at, finished_at, "
            "duration_ms, summary, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (ctx.run_id, seq, name, label, status, started_at, rules_mod.utcnow(),
             ms, summary, json.dumps(_j(payload), default=str)))
        emit({"event": "stage_completed", "run_id": ctx.run_id, "seq": seq,
              "name": name, "label": label, "status": status,
              "duration_ms": ms, "summary": summary, "payload": _j(payload)})

        if status == "failed":
            db.execute("UPDATE runs SET status = 'failed', duration_ms = ? WHERE id = ?",
                       (int((time.time() - started) * 1000), ctx.run_id))
            db.audit(ctx.run_id, "run_failed", {"stage": name, "error": summary})
            emit({"event": "run_completed", "run_id": ctx.run_id, "status": "failed",
                  "decision": None, "summary": summary})
            return ctx

    _persist(ctx, int((time.time() - started) * 1000))
    emit({"event": "run_completed", "run_id": ctx.run_id, "status": "completed",
          "decision": ctx.decision["verdict"],
          "verdict_label": rules_mod.VERDICTS[ctx.decision["verdict"]],
          "reason_chain": ctx.decision["reason_chain"],
          "note": ctx.decision.get("note"),
          "memo_md": ctx.decision["memo_md"],
          "notification": ctx.decision.get("notification"),
          "extraction_confidence": ctx.extraction_confidence,
          "match_confidence": ctx.match_confidence,
          "duration_ms": int((time.time() - started) * 1000)})
    return ctx


def _persist(ctx: RunContext, duration_ms: int):
    rec = ctx.record
    db.execute(
        "UPDATE runs SET file_sha256=?, page_count=?, doc_type=?, status=?, decision=?, "
        "extraction_confidence=?, match_confidence=?, duration_ms=?, invoice_number=?, "
        "invoice_date=?, vendor_id=?, vendor_name=?, po_number=?, match_strategy=?, "
        "currency=?, total_amount=? WHERE id=?",
        (ctx.file_sha256, ctx.page_count, ctx.doc_type, "completed",
         ctx.decision["verdict"], ctx.extraction_confidence, ctx.match_confidence,
         duration_ms, rec.get("invoice_number"), rec.get("invoice_date"),
         ctx.vendor["vendor_id"] if ctx.vendor else None,
         ctx.vendor["legal_name"] if ctx.vendor else rec.get("vendor_name"),
         ctx.match.get("po_number"), ctx.match.get("strategy"),
         rec.get("currency"),
         str(rec.get("total_amount")) if rec.get("total_amount") is not None else None,
         ctx.run_id))

    db.executemany(
        "INSERT INTO extractions (run_id, field, raw_value, normalised_value, confidence, "
        "source_quote, verified) VALUES (?,?,?,?,?,?,?)",
        [(ctx.run_id, f,
          str((ctx.extracted.get(f) or {}).get("value")),
          str(rec.get(f)) if rec.get(f) is not None else None,
          (ctx.extracted.get(f) or {}).get("confidence", 0.0),
          (ctx.extracted.get(f) or {}).get("source_quote"),
          1 if (ctx.extracted.get(f) or {}).get("value") not in (None, "") else 0)
         for f in extract_mod.FIELDS])

    if ctx.match.get("po_number"):
        db.executemany(
            "INSERT INTO matches (run_id, po_number, strategy, expected_amount, "
            "invoice_line_no, po_line_no, similarity, note) VALUES (?,?,?,?,?,?,?,?)",
            [(ctx.run_id, ctx.match["po_number"], ctx.match["strategy"],
              str(ctx.match.get("expected_amount")),
              p["invoice_line"]["line_no"],
              p["po_line"]["line_no"] if p["po_line"] else None,
              p["similarity"], ctx.match.get("reason"))
             for p in ctx.align["pairs"]])

    db.executemany(
        "INSERT INTO rule_results (run_id, rule_code, title, result, reason, observed, threshold) "
        "VALUES (?,?,?,?,?,?,?)",
        [(ctx.run_id, r["code"], r["title"], r["result"], r["reason"],
          str(r.get("observed")), str(r.get("threshold"))) for r in ctx.rule_results])

    db.execute(
        "INSERT OR REPLACE INTO decisions (run_id, verdict, memo_md, reason_chain_json, "
        "next_action, notification_json, decided_at) VALUES (?,?,?,?,?,?,?)",
        (ctx.run_id, ctx.decision["verdict"], ctx.decision["memo_md"],
         json.dumps(ctx.decision["reason_chain"]), ctx.decision["next_action"],
         json.dumps(ctx.decision.get("notification")), rules_mod.utcnow()))

    db.audit(ctx.run_id, "decision", {"verdict": ctx.decision["verdict"],
                                      "reasons": ctx.decision["reason_chain"]})
    for r in ctx.rule_results:
        db.audit(ctx.run_id, f"rule_{r['code']}",
                 {"result": r["result"], "observed": r.get("observed"),
                  "threshold": r.get("threshold")})
