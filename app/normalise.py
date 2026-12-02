"""
Stage 5. Deterministic cleanup. No model involved anywhere in this module.

The tax-posture decision at the bottom is quietly the most important routine
in the build: get it wrong and every tolerance check downstream is off by the
tax rate.
"""
from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

LEGAL_SUFFIXES = [
    "private limited", "pvt ltd", "pvt. ltd.", "pvt", "limited", "ltd",
    "llp", "llc", "inc", "incorporated", "gmbh", "co", "company",
    "corporation", "corp", "and sons", "& sons",
]

DATE_FORMATS = [
    "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%m-%d-%Y",
    "%b %d %Y", "%b %d, %Y", "%d %b %Y", "%B %d %Y", "%B %d, %Y",
    "%d %B %Y",
]


def money(value) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    text = str(value).strip().replace("₹", "")
    text = re.sub(r"(?i)\b(inr|rs\.?|usd|eur)\b", "", text).strip()
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1]
    if text.upper().endswith("CR"):
        negative, text = True, text[:-2].strip()
    # European 1.234,56 -> 1234.56
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d{1,2}", text):
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", "")
    text = re.sub(r"[^\d.\-]", "", text)
    if text in ("", "-", "."):
        return None
    try:
        d = Decimal(text)
    except InvalidOperation:
        return None
    if negative:
        d = -d
    return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def iso_date(value):
    """
    Return (iso_string, ambiguous_flag). Ambiguous means day-first and
    month-first both parse and disagree, which the UI surfaces rather than
    silently picking one.
    """
    if not value:
        return None, False
    text = str(value).strip().rstrip(".")
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text, flags=re.I)
    parsed = []
    for fmt in DATE_FORMATS:
        try:
            parsed.append((fmt, datetime.strptime(text, fmt).date()))
        except ValueError:
            continue
    if not parsed:
        return None, False
    day_first = next((d for f, d in parsed if f in ("%d/%m/%Y", "%d-%m-%Y")), None)
    month_first = next((d for f, d in parsed if f in ("%m/%d/%Y", "%m-%d-%Y")), None)
    ambiguous = bool(day_first and month_first and day_first != month_first)
    chosen = day_first or parsed[0][1]
    return chosen.isoformat(), ambiguous


def vendor_key(name: str) -> str:
    if not name:
        return ""
    t = name.lower()
    t = re.sub(r"[^a-z0-9& ]+", " ", t)
    for suffix in sorted(LEGAL_SUFFIXES, key=len, reverse=True):
        t = re.sub(r"\b" + re.escape(suffix) + r"\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def po_key(value: str):
    if not value:
        return None
    m = re.search(r"P\.?O\.?[-\s]?(\d{4})[-\s]?(\d{3,5})", str(value), re.I)
    if m:
        return f"PO-{m.group(1)}-{m.group(2)}"
    m = re.search(r"\b(\d{4})[-\s](\d{3,5})\b", str(value))
    if m:
        return f"PO-{m.group(1)}-{m.group(2)}"
    return None


def currency_code(value, fallback="INR"):
    if not value:
        return fallback
    t = str(value).upper()
    for code in ("INR", "USD", "EUR", "GBP", "AED", "SGD"):
        if code in t:
            return code
    if "₹" in str(value):
        return "INR"
    return fallback


def tax_posture(line_total_sum, subtotal, total):
    """
    'separated' - line extendeds sum to the subtotal, tax added on top.
    'embedded'  - line extendeds already sum to the gross total.
    """
    if line_total_sum is None:
        return "unknown", "no line items extracted"
    tol = Decimal("1.00")
    if subtotal is not None and abs(line_total_sum - subtotal) <= tol:
        return "separated", "line totals sum to the stated subtotal"
    if total is not None and abs(line_total_sum - total) <= tol:
        return "embedded", "line totals sum to the stated gross total"
    return "unknown", "line totals match neither the subtotal nor the total"


def ex_tax_amount(posture, subtotal, total, tax, tax_rate_pct):
    """The invoice value on a tax-exclusive basis, for comparison with a PO."""
    if posture == "separated" and subtotal is not None:
        return subtotal, "stated subtotal"
    if posture == "embedded" and total is not None and tax_rate_pct:
        rate = Decimal(str(tax_rate_pct)) / Decimal("100")
        return (total / (Decimal("1") + rate)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP), "gross total restated ex-tax"
    if subtotal is not None:
        return subtotal, "stated subtotal (posture unknown)"
    if total is not None and tax is not None:
        return total - tax, "total less stated tax"
    return total, "gross total, no tax information"


def normalise(extracted: dict, vendor_default_currency="INR") -> dict:
    """Produce a clean record plus a before/after trail for the UI."""
    trail = []

    def record(field, raw, value, note=""):
        trail.append({"field": field, "raw": raw if raw is not None else "-",
                      "normalised": value if value is not None else "-",
                      "note": note})

    def val(field):
        node = extracted.get(field) or {}
        return node.get("value")

    out: dict = {}

    out["invoice_number"] = (str(val("invoice_number")).strip().upper()
                             if val("invoice_number") else None)
    record("invoice_number", val("invoice_number"), out["invoice_number"])

    iso, ambiguous = iso_date(val("invoice_date"))
    out["invoice_date"] = iso
    out["date_ambiguous"] = ambiguous
    record("invoice_date", val("invoice_date"), iso,
           "day-first and month-first both parse" if ambiguous else "")

    out["vendor_name"] = val("vendor_name")
    out["vendor_key"] = vendor_key(val("vendor_name") or "")
    record("vendor_name", val("vendor_name"), out["vendor_key"], "comparison key")

    out["vendor_tax_id"] = (str(val("vendor_tax_id")).replace(" ", "").upper()
                            if val("vendor_tax_id") else None)
    record("vendor_tax_id", val("vendor_tax_id"), out["vendor_tax_id"])

    out["po_reference"] = po_key(val("po_reference"))
    record("po_reference", val("po_reference"), out["po_reference"])

    out["currency"] = currency_code(val("currency"), vendor_default_currency)
    record("currency", val("currency"), out["currency"])

    for f in ("subtotal", "tax_amount", "total_amount"):
        out[f] = money(val(f))
        record(f, val(f), str(out[f]) if out[f] is not None else None)

    lines = []
    for i, li in enumerate(extracted.get("line_items") or [], start=1):
        lines.append({
            "line_no": i,
            "description": (li.get("description") or "").strip(),
            "qty": float(li["qty"]) if li.get("qty") is not None else None,
            "uom": (li.get("uom") or "").upper() or None,
            "unit_price": money(li.get("unit_price")),
            "line_total": money(li.get("line_total")),
            "qty_inferred": bool(li.get("qty_inferred")),
            "confidence": li.get("confidence", 0.8),
        })
    out["line_items"] = lines

    line_sum = None
    if lines and all(li["line_total"] is not None for li in lines):
        line_sum = sum((li["line_total"] for li in lines), Decimal("0"))
    out["line_total_sum"] = line_sum

    posture, why = tax_posture(line_sum, out["subtotal"], out["total_amount"])
    out["tax_posture"] = posture
    out["tax_posture_reason"] = why
    record("tax_posture", "-", posture, why)

    out["trail"] = trail
    return out
