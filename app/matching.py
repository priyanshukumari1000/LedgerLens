"""
Stages 6 and 7. Vendor identity resolution and purchase-order matching.

Three PO strategies are tried in order and the one that succeeded is always
recorded, because a reviewer needs to know whether the PO was printed on the
document or inferred by this process.
"""
from __future__ import annotations

from decimal import Decimal

from rapidfuzz import fuzz

from . import db
from .normalise import vendor_key


# ---------------------------------------------------------------------------
# vendor
# ---------------------------------------------------------------------------
def resolve_vendor(record: dict, fuzzy_threshold: int = 92) -> dict:
    vendors = db.query("SELECT * FROM vendors")

    tax_id = record.get("vendor_tax_id")
    if tax_id:
        for v in vendors:
            if (v["tax_id"] or "").replace(" ", "").upper() == tax_id:
                return {"vendor": v, "strategy": "tax_id", "score": 100.0,
                        "reason": f"GSTIN {tax_id} matched the vendor registry exactly"}

    key = record.get("vendor_key") or ""
    if key:
        for v in vendors:
            if vendor_key(v["legal_name"]) == key:
                return {"vendor": v, "strategy": "legal_name", "score": 100.0,
                        "reason": "legal name matched exactly after normalisation"}
        for v in vendors:
            for alias in (v["aliases"] or "").split("|"):
                if alias and vendor_key(alias) == key:
                    return {"vendor": v, "strategy": "alias", "score": 100.0,
                            "reason": f"matched the registered trading name '{alias.strip()}'"}

        best, best_score, best_on = None, 0.0, None
        for v in vendors:
            candidates = [v["legal_name"]] + [a for a in (v["aliases"] or "").split("|") if a]
            for cand in candidates:
                score = fuzz.token_set_ratio(key, vendor_key(cand))
                if score > best_score:
                    best, best_score, best_on = v, score, cand
        if best and best_score >= fuzzy_threshold:
            return {"vendor": best, "strategy": "fuzzy_name", "score": round(best_score, 1),
                    "reason": f"fuzzy name match to '{best_on.strip()}' at {best_score:.0f}"}

    return {"vendor": None, "strategy": "none", "score": 0.0,
            "reason": "no registry entry matched by tax ID, name or alias"}


# ---------------------------------------------------------------------------
# purchase order
# ---------------------------------------------------------------------------
def _po_lines(po_number: str) -> list[dict]:
    return db.query(
        "SELECT * FROM po_lines WHERE po_number = ? ORDER BY line_no", (po_number,))


def remaining_balance(lines: list[dict]) -> Decimal:
    """Uninvoiced value still open on these PO lines, tax-exclusive."""
    total = Decimal("0")
    for ln in lines:
        remaining_qty = Decimal(str(ln["qty_ordered"])) - Decimal(str(ln["qty_invoiced_to_date"]))
        if remaining_qty < 0:
            remaining_qty = Decimal("0")
        total += remaining_qty * Decimal(str(ln["unit_price"]))
    return total.quantize(Decimal("0.01"))


def open_pos_for_vendor(vendor_id: str) -> list[str]:
    rows = db.query(
        "SELECT DISTINCT po_number FROM po_lines WHERE vendor_id = ? AND po_status = 'open'",
        (vendor_id,))
    return [r["po_number"] for r in rows]


def match_po(record: dict, vendor: dict | None, ex_tax_amount: Decimal | None,
             tolerance_pct: float, line_threshold: int = 80) -> dict:
    """Returns the matched PO, the strategy used, and the candidates considered."""
    result = {"po_number": None, "strategy": "none", "confidence": 0.0,
              "lines": [], "candidates": [], "reason": "", "expected_amount": None}

    ref = record.get("po_reference")
    if ref:
        lines = _po_lines(ref)
        if lines:
            if vendor and lines[0]["vendor_id"] != vendor["vendor_id"]:
                result["reason"] = (f"{ref} exists but belongs to "
                                    f"{lines[0]['vendor_name']}, not this vendor")
            else:
                result.update({"po_number": ref, "strategy": "explicit_ref",
                               "confidence": 1.0, "lines": lines,
                               "reason": f"{ref} was printed on the invoice and matched the PO master"})
                result["expected_amount"] = remaining_balance(lines)
                return result
        else:
            result["reason"] = f"{ref} was printed on the invoice but is not in the PO master"

    if not vendor:
        result["reason"] = result["reason"] or "no vendor resolved, so no PO search was possible"
        return result

    candidates = []
    for po in open_pos_for_vendor(vendor["vendor_id"]):
        lines = _po_lines(po)
        bal = remaining_balance(lines)
        if bal <= 0:
            continue
        amt_score = 0.0
        if ex_tax_amount is not None and bal > 0:
            delta = abs(ex_tax_amount - bal) / bal
            amt_score = max(0.0, 100.0 * (1 - float(delta)))
        desc_scores = []
        for ili in record.get("line_items") or []:
            best = max((fuzz.token_set_ratio(ili["description"].lower(),
                                             (pl["description"] or "").lower())
                        for pl in lines), default=0)
            desc_scores.append(best)
        content_score = (sum(desc_scores) / len(desc_scores)) if desc_scores else 0.0
        candidates.append({"po_number": po, "balance": str(bal),
                           "amount_score": round(amt_score, 1),
                           "content_score": round(content_score, 1),
                           "lines": lines})

    result["candidates"] = [{k: v for k, v in c.items() if k != "lines"} for c in candidates]
    if not candidates:
        result["reason"] = result["reason"] or "this vendor has no open purchase orders with a remaining balance"
        return result

    by_amount = sorted(candidates, key=lambda c: -c["amount_score"])
    if by_amount[0]["amount_score"] >= (100.0 - tolerance_pct):
        runner_up = by_amount[1]["amount_score"] if len(by_amount) > 1 else 0.0
        if by_amount[0]["amount_score"] - runner_up >= 5.0:
            top = by_amount[0]
            result.update({"po_number": top["po_number"], "strategy": "inferred_amount",
                           "confidence": 0.8, "lines": top["lines"],
                           "reason": (f"no PO reference on the document; {top['po_number']} is the only "
                                      f"open PO whose remaining balance matches the invoice value")})
            result["expected_amount"] = remaining_balance(top["lines"])
            return result
        result["reason"] = "two or more open POs have a balance matching this invoice"
        return result

    by_content = sorted(candidates, key=lambda c: -c["content_score"])
    if by_content[0]["content_score"] >= line_threshold:
        top = by_content[0]
        result.update({"po_number": top["po_number"], "strategy": "inferred_content",
                       "confidence": 0.65, "lines": top["lines"],
                       "reason": (f"no PO reference and no balance match; line descriptions matched "
                                  f"{top['po_number']} at {top['content_score']:.0f}")})
        result["expected_amount"] = remaining_balance(top["lines"])
        return result

    result["reason"] = result["reason"] or "no open PO matched by reference, balance or line content"
    return result


def align_lines(invoice_lines: list[dict], po_lines: list[dict],
                threshold: int = 80) -> dict:
    """
    Greedy assignment on description similarity, with unit price as a
    tie-breaker. Unmatched rows on either side are carried forward as named
    exceptions rather than silently dropped.
    """
    pairs, used = [], set()
    for ili in invoice_lines:
        best, best_score = None, -1.0
        for pl in po_lines:
            if pl["line_no"] in used:
                continue
            score = fuzz.token_set_ratio((ili["description"] or "").lower(),
                                         (pl["description"] or "").lower())
            if ili["unit_price"] is not None and pl["unit_price"]:
                if abs(float(ili["unit_price"]) - float(pl["unit_price"])) < 0.01:
                    score += 8
            if score > best_score:
                best, best_score = pl, score
        if best is not None and best_score >= threshold:
            used.add(best["line_no"])
            pairs.append({"invoice_line": ili, "po_line": best,
                          "similarity": round(min(best_score, 100.0), 1)})
        else:
            pairs.append({"invoice_line": ili, "po_line": None,
                          "similarity": round(max(best_score, 0.0), 1)})

    unbilled = [pl for pl in po_lines if pl["line_no"] not in used]
    return {
        "pairs": pairs,
        "matched": [p for p in pairs if p["po_line"]],
        "unmatched_on_invoice": [p for p in pairs if not p["po_line"]],
        "unbilled_on_po": unbilled,
    }
