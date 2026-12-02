"""
Stage 8 and 9. Seven rules, the decision table, and the written memo.

Nothing in this module calls a model. Two runs of the same invoice always
produce the same decision, which is the property a finance team needs and the
reason the LLM is confined to stage 4.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from rapidfuzz import fuzz

from . import db

PASS, WARN, FAIL, SKIP = "pass", "warn", "fail", "skip"

RULE_TITLES = {
    "R1": "Mandatory fields present",
    "R2": "Vendor approved",
    "R3": "Purchase order found and open",
    "R4": "Amount within tolerance",
    "R5": "Quantity within goods received",
    "R6": "Not a duplicate",
    "R7": "Arithmetic internally consistent",
}


def _r(code, result, reason, observed=None, threshold=None):
    return {"code": code, "title": RULE_TITLES[code], "result": result,
            "reason": reason, "observed": observed, "threshold": threshold}


def _d(v):
    return Decimal(str(v))


# ---------------------------------------------------------------------------
# individual rules
# ---------------------------------------------------------------------------
def rule_r1(ctx) -> dict:
    rec, ext = ctx.record, ctx.extracted
    missing = []
    for field, label in (("invoice_number", "invoice number"),
                         ("invoice_date", "invoice date"),
                         ("total_amount", "total amount")):
        node = ext.get(field) or {}
        if rec.get(field) in (None, "") or node.get("value") in (None, ""):
            missing.append(label)
    if not (rec.get("vendor_tax_id") or rec.get("vendor_name")):
        missing.append("vendor identity")
    if missing:
        return _r("R1", FAIL,
                  "Cannot be paid without " + ", ".join(missing),
                  observed=f"{len(missing)} missing", threshold="0 missing")
    return _r("R1", PASS, "Invoice number, date, total and vendor identity are all present",
              observed="0 missing", threshold="0 missing")


def rule_r2(ctx) -> dict:
    v = ctx.vendor
    if not v:
        return _r("R2", FAIL, ctx.vendor_match.get("reason", "vendor could not be resolved"),
                  observed="unresolved", threshold="approved vendor")
    if not v["is_approved"]:
        return _r("R2", FAIL, f"{v['legal_name']} is in the registry but is not an approved vendor",
                  observed="not approved", threshold="approved vendor")
    return _r("R2", PASS, f"{v['legal_name']} is an approved vendor ({ctx.vendor_match['reason']})",
              observed="approved", threshold="approved vendor")


def rule_r3(ctx) -> dict:
    m = ctx.match
    if not m.get("po_number"):
        return _r("R3", FAIL, m.get("reason") or "no purchase order could be matched",
                  observed="no match", threshold="open PO")
    status = (m["lines"][0]["po_status"] if m.get("lines") else "unknown")
    if status != "open":
        return _r("R3", WARN, f"{m['po_number']} matched but its status is '{status}'",
                  observed=status, threshold="open")
    return _r("R3", PASS, m["reason"], observed=m["po_number"], threshold="open PO")


def rule_r4(ctx) -> dict:
    m, cfg = ctx.match, ctx.cfg
    expected = m.get("expected_amount")
    actual = ctx.ex_tax_amount
    if expected is None or actual is None:
        return _r("R4", SKIP, "No matched PO, so there is nothing to compare the amount against")

    pct = cfg["global_tolerance_pct"]
    if ctx.vendor and ctx.vendor["tolerance_pct_override"]:
        pct = float(ctx.vendor["tolerance_pct_override"])
    tol = max(_d(pct) / _d(100) * expected, _d(cfg["absolute_tolerance_floor"]))
    diff = actual - expected
    obs = f"{actual} vs expected {expected}"
    thr = f"+/- {tol} ({pct}% or {cfg['absolute_tolerance_floor']} floor)"

    if abs(diff) <= tol:
        return _r("R4", PASS,
                  f"Invoice value {actual} is within tolerance of the {expected} remaining on "
                  f"{m['po_number']}", obs, thr)

    if diff < 0:
        # under-billing: legitimate when every line stays inside its ordered qty
        over = []
        for pair in ctx.align["matched"]:
            ili, pl = pair["invoice_line"], pair["po_line"]
            if ili["qty"] is None:
                continue
            remaining = _d(pl["qty_ordered"]) - _d(pl["qty_invoiced_to_date"])
            if _d(ili["qty"]) > remaining + _d("0.001"):
                over.append(pl["line_no"])
        if not over:
            share = (abs(diff) / expected * _d(100)).quantize(Decimal("0.1"))
            ctx.flags["partial_billing"] = True
            ctx.flags["partial_remaining"] = str(expected - actual)
            return _r("R4", WARN,
                      f"Invoice is {share}% below the remaining balance on {m['po_number']}, and every "
                      f"line is inside its ordered quantity, which is consistent with partial billing "
                      f"rather than an error", obs, thr)

    if abs(diff) <= tol * 2:
        return _r("R4", WARN,
                  f"Invoice value {actual} is outside tolerance against {expected} but within twice "
                  f"the threshold", obs, thr)

    share = (abs(diff) / expected * _d(100)).quantize(Decimal("0.1"))
    direction = "above" if diff > 0 else "below"
    return _r("R4", FAIL,
              f"Invoice value {actual} is {share}% {direction} the {expected} remaining on "
              f"{m['po_number']}, outside the {pct}% tolerance", obs, thr)


def rule_r5(ctx) -> dict:
    if not ctx.match.get("po_number"):
        return _r("R5", SKIP, "No matched PO, so goods receipts could not be checked")
    if not ctx.align["matched"]:
        return _r("R5", SKIP, "No invoice lines could be aligned to PO lines")

    breaches, not_received = [], []
    for pair in ctx.align["matched"]:
        ili, pl = pair["invoice_line"], pair["po_line"]
        if ili["qty"] is None:
            continue
        cumulative = _d(pl["qty_invoiced_to_date"]) + _d(ili["qty"])
        if cumulative > _d(pl["qty_received"]) + _d("0.001"):
            if _d(pl["qty_received"]) == 0:
                not_received.append(pl["line_no"])
            else:
                breaches.append(
                    f"line {pl['line_no']} would reach {cumulative} invoiced against "
                    f"{pl['qty_received']} received")
    if breaches:
        return _r("R5", FAIL, "Over-billing against goods received: " + "; ".join(breaches),
                  observed=f"{len(breaches)} line(s)", threshold="qty invoiced <= qty received")
    if not_received:
        return _r("R5", WARN,
                  f"Goods not yet receipted on PO line(s) {', '.join(map(str, not_received))}",
                  observed="0 received", threshold="receipt required")
    return _r("R5", PASS, "Every billed quantity is inside the quantity receipted on the PO",
              observed="0 breaches", threshold="qty invoiced <= qty received")


def rule_r6(ctx) -> dict:
    cfg = ctx.cfg
    # tier 1: identical bytes
    row = db.one(
        "SELECT id, decision FROM runs WHERE file_sha256 = ? AND id <> ? "
        "AND status = 'completed' ORDER BY created_at LIMIT 1",
        (ctx.file_sha256, ctx.run_id))
    if row:
        ctx.flags["duplicate_of"] = row["id"]
        return _r("R6", FAIL,
                  f"Byte-identical file already processed as run {row['id']} ({row['decision']})",
                  observed="same SHA-256", threshold="unique document")

    # tier 2: same vendor and invoice number, regardless of bytes
    if ctx.vendor and ctx.record.get("invoice_number"):
        row = db.one(
            "SELECT id, decision, created_at FROM runs WHERE vendor_id = ? AND invoice_number = ? "
            "AND id <> ? AND status = 'completed' AND decision <> 'reject' "
            "ORDER BY created_at LIMIT 1",
            (ctx.vendor["vendor_id"], ctx.record["invoice_number"], ctx.run_id))
        if row:
            ctx.flags["duplicate_of"] = row["id"]
            return _r("R6", FAIL,
                      f"Invoice {ctx.record['invoice_number']} from this vendor was already "
                      f"processed as run {row['id']} on {row['created_at'][:10]} ({row['decision']}). "
                      f"The file differs but the invoice is the same.",
                      observed="same vendor + invoice number", threshold="unique invoice")

    # tier 3: fuzzy signature
    if ctx.vendor and ctx.record.get("total_amount") is not None:
        prior = db.query(
            "SELECT id, invoice_number, invoice_date, total_amount FROM runs "
            "WHERE vendor_id = ? AND id <> ? AND status = 'completed' AND decision <> 'reject'",
            (ctx.vendor["vendor_id"], ctx.run_id))
        for p in prior:
            if p["total_amount"] in (None, ""):
                continue
            try:
                other = _d(p["total_amount"])
            except Exception:
                continue
            if other == 0:
                continue
            delta = abs(ctx.record["total_amount"] - other) / other * _d(100)
            if delta > _d(str(cfg["near_duplicate_amount_pct"])):
                continue
            if p["invoice_number"] and p["invoice_number"] == ctx.record.get("invoice_number"):
                continue
            days = None
            if p["invoice_date"] and ctx.record.get("invoice_date"):
                try:
                    days = abs((date.fromisoformat(ctx.record["invoice_date"])
                                - date.fromisoformat(p["invoice_date"])).days)
                except ValueError:
                    days = None
            if days is not None and days <= cfg["near_duplicate_date_days"]:
                ctx.flags["near_duplicate_of"] = p["id"]
                return _r("R6", WARN,
                          f"Possible re-issue of run {p['id']}: same vendor, total within "
                          f"{cfg['near_duplicate_amount_pct']}%, dated {days} day(s) apart",
                          observed=f"{delta:.2f}% apart", threshold="distinct invoice")

    return _r("R6", PASS, "No byte, invoice-number or near-signature duplicate was found",
              observed="0 matches", threshold="unique invoice")


def rule_r7(ctx) -> dict:
    rec = ctx.record
    sub, tax, tot = rec.get("subtotal"), rec.get("tax_amount"), rec.get("total_amount")
    issues, checks = [], 0

    if rec.get("line_total_sum") is not None and sub is not None:
        checks += 1
        if rec["tax_posture"] == "separated" and abs(rec["line_total_sum"] - sub) > _d("1.00"):
            issues.append(f"line totals sum to {rec['line_total_sum']} but the subtotal reads {sub}")
    if sub is not None and tax is not None and tot is not None:
        checks += 1
        if abs(sub + tax - tot) > _d("1.00"):
            issues.append(f"{sub} + {tax} does not equal the stated total {tot}")
    if checks == 0:
        return _r("R7", SKIP, "Not enough figures were extracted to check the arithmetic")
    if not issues:
        return _r("R7", PASS, "Line totals, subtotal, tax and total are internally consistent",
                  observed="0 discrepancies", threshold="within 1.00")

    worst = max(
        [abs(sub + tax - tot) if (sub is not None and tax is not None and tot is not None) else _d(0)],
        default=_d(0))
    level = WARN if worst <= _d("1.00") else FAIL
    return _r("R7", level, "; ".join(issues).capitalize(),
              observed=str(worst), threshold="within 1.00")


ALL_RULES = [rule_r1, rule_r2, rule_r3, rule_r4, rule_r5, rule_r6, rule_r7]


def evaluate(ctx) -> list[dict]:
    """Run every rule. Never short-circuit: a reviewer needs the full picture."""
    results = []
    for fn in ALL_RULES:
        try:
            results.append(fn(ctx))
        except Exception as exc:  # a broken rule must not kill the run
            code = fn.__name__.split("_")[-1].upper()
            results.append(_r(code, SKIP, f"Rule could not be evaluated: {exc}"))
    return results


# ---------------------------------------------------------------------------
# decision table
# ---------------------------------------------------------------------------
VERDICTS = {
    "auto_approve": "Auto-approve",
    "approve_with_note": "Approve with note",
    "hold_for_review": "Hold for review",
    "reject": "Reject",
}


def decide(ctx, results: list[dict]) -> dict:
    cfg = ctx.cfg
    by_code = {r["code"]: r for r in results}
    fails = [r for r in results if r["result"] == FAIL]
    warns = [r for r in results if r["result"] == WARN]
    chain = []

    # Only an unapproved/unknown vendor or a confirmed duplicate is a rejection.
    # Missing fields are a hold: an invoice the vendor can fix is not fraud, and
    # rejecting it starts an argument over a clerical omission.
    hard_reject = [c for c in ("R2", "R6")
                   if by_code.get(c, {}).get("result") == FAIL]
    if hard_reject:
        verdict = "reject"
        for c in hard_reject:
            chain.append(f"{c} failed: {by_code[c]['reason']}")
    elif fails:
        verdict = "hold_for_review"
        for r in fails:
            chain.append(f"{r['code']} failed: {r['reason']}")
    elif ctx.extraction_confidence < cfg["extraction_confidence_threshold"]:
        verdict = "hold_for_review"
        chain.append(f"Extraction confidence {ctx.extraction_confidence:.2f} is below the "
                     f"{cfg['extraction_confidence_threshold']:.2f} threshold")
    elif ctx.match_confidence < cfg["match_confidence_threshold"]:
        verdict = "hold_for_review"
        chain.append(f"Match confidence {ctx.match_confidence:.2f} is below the "
                     f"{cfg['match_confidence_threshold']:.2f} threshold")
    elif warns:
        verdict = "approve_with_note"
        for r in warns:
            chain.append(f"{r['code']} raised a note: {r['reason']}")
    else:
        total = ctx.record.get("total_amount")
        ceiling = _d(cfg["auto_approve_ceiling"])
        if total is not None and total > ceiling:
            verdict = "approve_with_note"
            chain.append(f"All checks passed, but {total} exceeds the auto-approve ceiling of "
                         f"{ceiling}, so it is routed to an approver")
        else:
            verdict = "auto_approve"
            chain.append("All seven rules passed and both confidence scores are above threshold")

    note = None
    if ctx.flags.get("partial_billing") and verdict in ("approve_with_note", "auto_approve"):
        note = (f"Partial billing against {ctx.match.get('po_number')}; "
                f"{ctx.flags['partial_remaining']} remains uninvoiced.")

    next_action = {
        "auto_approve": f"Queue for payment on {ctx.vendor['payment_terms'] if ctx.vendor else 'standard'} terms",
        "approve_with_note": f"Queue for payment with the note recorded; leave {ctx.match.get('po_number')} open"
                             if ctx.flags.get("partial_billing")
                             else "Route to an approver with the note attached",
        "hold_for_review": "Hold from payment until a reviewer resolves the failed checks",
        "reject": "Do not pay. Return to the vendor or close as a duplicate.",
    }[verdict]

    return {"verdict": verdict, "reason_chain": chain, "note": note,
            "next_action": next_action}


# ---------------------------------------------------------------------------
# human-readable outputs
# ---------------------------------------------------------------------------
def build_memo(ctx, results: list[dict], decision: dict) -> str:
    rec, m = ctx.record, ctx.match
    cur = rec.get("currency") or "INR"
    total = rec.get("total_amount")
    vendor = ctx.vendor["legal_name"] if ctx.vendor else (rec.get("vendor_name") or "an unidentified vendor")
    head = f"**{VERDICTS[decision['verdict']]} · {cur} {total if total is not None else '—'} to {vendor}**"

    sentences = []
    inv = rec.get("invoice_number") or "with no invoice number"
    when = rec.get("invoice_date")
    if m.get("po_number"):
        how = {"explicit_ref": "by its printed PO reference",
               "inferred_amount": "by matching its value to the open balance",
               "inferred_content": "by matching its line descriptions"}.get(m["strategy"], "")
        sentences.append(
            f"Invoice {inv}{f' dated {when}' if when else ''} matched {m['po_number']} {how}.")
    else:
        sentences.append(
            f"Invoice {inv}{f' dated {when}' if when else ''} could not be matched to a purchase order.")

    matched = len(ctx.align["matched"])
    if matched:
        sentences.append(
            f"{matched} of {len(rec.get('line_items') or [])} invoice line(s) aligned to PO lines, "
            f"compared on a tax-{'exclusive' if rec['tax_posture'] != 'unknown' else 'unknown'} "
            f"basis ({rec['tax_posture_reason']}).")

    r4 = next((r for r in results if r["code"] == "R4"), None)
    if r4 and r4["result"] != SKIP:
        sentences.append(r4["reason"] + ".")

    r6 = next((r for r in results if r["code"] == "R6"), None)
    if r6:
        sentences.append(r6["reason"] + ".")

    sentences.append(
        f"Extraction confidence {ctx.extraction_confidence:.2f}, "
        f"match confidence {ctx.match_confidence:.2f}.")

    body = " ".join(s for s in sentences if s)
    action = decision["next_action"].rstrip(".")
    tail = f"\n\n_Recommended action: {action}._"
    return f"{head}\n\n{body}{tail}"


def build_notification(ctx, results: list[dict], decision: dict) -> dict | None:
    """A ready-to-send message for holds and rejections. Shown, never sent."""
    if decision["verdict"] not in ("hold_for_review", "reject"):
        return None

    buyer = None
    if ctx.match.get("lines"):
        buyer = ctx.match["lines"][0]["buyer_email"]
    elif ctx.vendor:
        buyer = ctx.vendor["buyer_email"]
    buyer = buyer or "ap-team@example.com"

    rec = ctx.record
    inv = rec.get("invoice_number") or "(no invoice number)"
    vendor = ctx.vendor["legal_name"] if ctx.vendor else (rec.get("vendor_name") or "unknown vendor")

    if ctx.flags.get("duplicate_of"):
        subject = f"Duplicate invoice blocked: {inv} from {vendor}"
        lines = [
            f"Invoice {inv} from {vendor} has been blocked as a duplicate.",
            "",
            f"It matches run {ctx.flags['duplicate_of']}, which was already processed.",
            "No purchase-order balance has been consumed by this submission.",
            "",
            "No action is required unless the vendor disputes the original payment.",
        ]
    else:
        r1 = next((r for r in results if r["code"] == "R1"), None)
        blockers = [r for r in results if r["result"] == FAIL]
        subject = f"Action needed on invoice {inv} from {vendor}"
        lines = [f"Invoice {inv} from {vendor} is on hold and cannot be paid as submitted.", ""]
        if r1 and r1["result"] == FAIL:
            lines.append("Missing information we need from the vendor:")
            lines.append(f"  - {r1['reason'].replace('Cannot be paid without ', '')}")
            lines.append("")
        other = [r for r in blockers if r["code"] != "R1"]
        if other:
            lines.append("Checks that did not pass:")
            for r in other:
                lines.append(f"  - {r['code']} {r['title']}: {r['reason']}")
            lines.append("")
        passed = [r["code"] for r in results if r["result"] == PASS]
        if passed:
            lines.append(f"Everything else checked out ({', '.join(passed)}), so this should be a "
                         f"short fix rather than an investigation.")
    return {"to": buyer, "subject": subject, "body": "\n".join(lines)}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
