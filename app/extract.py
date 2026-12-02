"""
Stage 4 extraction.

Two backends behind one interface:

  heuristic  label-driven regex extraction over reconstructed text lines.
             No API key, fully deterministic, runs on a clean machine.
  claude     Anthropic tool-use call with a strict JSON schema. Used when
             ANTHROPIC_API_KEY is set, or when EXTRACTION_BACKEND=claude.

Both return the same shape. Every field carries a confidence and a
`source_quote` - the literal substring the value was read from. Stage 4
verifies that quote against the source text and discards anything it cannot
find, which is how a hallucinated value is caught in code rather than trusted.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

# Money must carry decimals. Without that, a GSTIN or a postcode reads as an amount.
MONEY = r"(?:\d{1,3}(?:,\d{3})*|\d+)\.\d{2}"

FIELDS = [
    "invoice_number", "invoice_date", "vendor_name", "vendor_tax_id",
    "po_reference", "currency", "subtotal", "tax_amount", "total_amount",
]

TOTAL_WORDS = ("SUBTOTAL", "TOTAL", "GST", "CGST", "SGST", "TAX", "NETAMOUNT",
               "AMOUNTDUE", "TAXABLEVALUE", "GRANDTOTAL", "BALANCE")


def squash(s: str) -> str:
    return re.sub(r"\s+", "", s or "").upper()


def _field(value, confidence, quote, source="pattern"):
    return {"value": value, "confidence": round(float(confidence), 3),
            "source_quote": quote, "source": source}


def _empty(reason="not found"):
    return {"value": None, "confidence": 0.0, "source_quote": None, "source": reason}


def _num(s: str):
    if s is None:
        return None
    t = str(s).strip().replace(",", "").replace("₹", "")
    t = re.sub(r"[^\d.\-]", "", t)
    if t in ("", "-", "."):
        return None
    try:
        return float(t)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# heuristic backend
# ---------------------------------------------------------------------------
LABELS = {
    "invoice_number": [
        (("INVOICENO", "INVOICENUMBER", "INVOICE#", "DOCUMENTNUMBER", "BILL#",
          "BILLNO", "INVOICEREF"), 0.95),
        (("INVOICE", "BILL", "REF"), 0.72),
    ],
    "invoice_date": [
        (("INVOICEDATE", "DATEDLABEL", "ISSUED", "PERIODENDING", "DATED"), 0.95),
        (("DATE",), 0.75),
    ],
    "po_reference": [
        (("PURCHASEORDER", "POREFERENCE", "PONUMBER", "AGAINSTPO",
          "CUSTOMERORDERREF", "ORDERREF", "PONO"), 0.95),
        (("PO", "ORDER"), 0.7),
    ],
    "vendor_tax_id": [
        (("GSTIN", "GSTREGISTRATION", "TAXID", "GST"), 0.93),
    ],
    "subtotal": [
        (("SUBTOTAL", "TAXABLEVALUE", "NETAMOUNT"), 0.95),
    ],
    "tax_amount": [
        (("GST@18%", "GST18%", "GSTAMOUNT", "TOTALGST"), 0.95),
        (("GST", "VAT", "TAX"), 0.9),
    ],
    "total_amount": [
        (("TOTALPAYABLE", "INVOICETOTAL", "AMOUNTDUE", "GRANDTOTAL",
          "TOTALDUE"), 0.95),
        (("TOTAL",), 0.8),
    ],
}

DOC_ID_RE = re.compile(r"\b([A-Z]{2,5}[-/ ]?\d{3,7})\b")
PO_RE = re.compile(r"\bP\.?O\.?[-\s]?(\d{4})[-\s]?(\d{3,5})\b", re.I)
# No leading \b: OCR frequently glues the label to the value ("TAXID24AABC...").
GSTIN_RE = re.compile(r"(\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]{0,3})")
DATE_RES = [
    (re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"), 0.97),
    (re.compile(r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{4})\b"), 0.95),
    (re.compile(r"\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4})\b", re.I), 0.95),
    (re.compile(r"\b(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4})\b", re.I), 0.93),
]

LINE_WITH_UOM = re.compile(
    r"^(?:\d{1,2}\s+)?(?P<desc>.+?)\s+(?P<qty>\d+(?:\.\d+)?)\.?\s+"
    r"(?P<uom>[A-Za-z]{2,6})\s+(?P<rate>" + MONEY + r")\s+(?P<amt>" + MONEY + r")$"
)
LINE_NO_UOM = re.compile(
    r"^(?:\d{1,2}\s+)?(?P<desc>.+?)\s+(?P<qty>\d+(?:\.\d+)?)\.?\s+"
    r"(?P<rate>" + MONEY + r")\s+(?P<amt>" + MONEY + r")$"
)
LINE_NO_QTY = re.compile(
    r"^(?:\d{1,2}\s+)?(?P<desc>.+?)\s+(?P<rate>" + MONEY + r")\s+(?P<amt>" + MONEY + r")$"
)
UOM_IN_DESC = re.compile(r"\(([A-Za-z]{2,6})\)\s*$")


ID_LINE = ("GSTIN", "TAXID", "GSTREGISTRATION", "IFSC", "A/CENDING", "ACENDING")


def _money_tail(line: str):
    """Right-most money token on a line, with its literal text."""
    if any(tok in squash(line) for tok in ID_LINE):
        return None, None
    matches = list(re.finditer(MONEY, line))
    if not matches:
        return None, None
    m = matches[-1]
    return _num(m.group(0)), m.group(0)


def _find_labelled(lines: list[str], field: str):
    """Scan lines for a labelled value, preferring high-confidence labels."""
    for tokens, base_conf in LABELS.get(field, []):
        for raw in lines:
            sq = squash(raw)
            if not any(tok in sq for tok in tokens):
                continue
            hit = _value_for(field, raw, base_conf)
            if hit:
                return hit
    return None


def _value_for(field: str, raw: str, base_conf: float):
    if field == "invoice_number":
        tail = re.split(r"[:#]", raw)[-1] if (":" in raw or "#" in raw) else raw
        for cand in (tail, raw):
            for m in DOC_ID_RE.finditer(cand):
                token = m.group(1)
                if token.upper().startswith("PO") or PO_RE.search(token):
                    continue
                if re.fullmatch(r"\d+", token.replace("-", "")):
                    continue
                return _field(token.replace(" ", "-"), base_conf, m.group(0))
        return None

    if field == "invoice_date":
        for rx, conf in DATE_RES:
            m = rx.search(raw)
            if m:
                return _field(m.group(1), min(base_conf, conf), m.group(1))
        return None

    if field == "po_reference":
        m = PO_RE.search(raw)
        if m:
            return _field(f"PO-{m.group(1)}-{m.group(2)}", base_conf, m.group(0))
        return None

    if field == "vendor_tax_id":
        m = GSTIN_RE.search(raw.replace(" ", ""))
        if m:
            return _field(m.group(1), base_conf, m.group(1))
        return None

    if field in ("subtotal", "tax_amount", "total_amount"):
        val, lit = _money_tail(raw)
        if val is None:
            return None
        return _field(val, base_conf, lit)

    return None


def _tax_from_components(lines: list[str]):
    """CGST + SGST presented separately."""
    parts, quotes = [], []
    for raw in lines:
        sq = squash(raw)
        if sq.startswith("CGST") or sq.startswith("SGST") or sq.startswith("IGST"):
            val, lit = _money_tail(raw)
            if val is not None:
                parts.append(val)
                quotes.append(lit)
    if len(parts) >= 2:
        return _field(round(sum(parts), 2), 0.9, quotes[0], source="summed components")
    return None


def _parse_lines(lines: list[str]) -> list[dict]:
    items = []
    for raw in lines:
        sq = squash(raw)
        if any(sq.startswith(w) for w in TOTAL_WORDS):
            continue
        if len(re.findall(MONEY, raw)) < 2:
            continue

        m = LINE_WITH_UOM.match(raw.strip())
        qty_inferred = False
        if m:
            desc, qty = m.group("desc"), _num(m.group("qty"))
            uom = m.group("uom").upper()
            rate, amt = _num(m.group("rate")), _num(m.group("amt"))
        else:
            m = LINE_NO_UOM.match(raw.strip())
            if m:
                desc, qty = m.group("desc"), _num(m.group("qty"))
                rate, amt = _num(m.group("rate")), _num(m.group("amt"))
                uom = None
            else:
                m = LINE_NO_QTY.match(raw.strip())
                if not m:
                    continue
                desc = m.group("desc")
                rate, amt = _num(m.group("rate")), _num(m.group("amt"))
                if not rate:
                    continue
                qty = round(amt / rate, 4) if amt else None
                qty_inferred = True
                uom = None

        if desc is None or rate is None or amt is None:
            continue
        desc = desc.strip(" .:|")
        if len(desc) < 3 or re.fullmatch(r"[\d\s,.%-]+", desc):
            continue
        if uom is None:
            um = UOM_IN_DESC.search(desc)
            if um:
                uom = um.group(1).upper()
                desc = UOM_IN_DESC.sub("", desc).strip()
        # reject rows whose arithmetic is nowhere near consistent
        if qty and rate and amt and abs(qty * rate - amt) > max(2.0, amt * 0.02):
            continue

        items.append({
            "description": desc,
            "qty": qty,
            "uom": uom,
            "unit_price": rate,
            "line_total": amt,
            "confidence": 0.72 if qty_inferred else 0.92,
            "qty_inferred": qty_inferred,
            "source_quote": raw.strip()[:160],
        })
    return items


def extract_heuristic(lines: list[str]) -> dict:
    out: dict[str, Any] = {}

    for field in ("invoice_number", "invoice_date", "po_reference",
                  "vendor_tax_id", "subtotal", "total_amount"):
        hit = _find_labelled(lines, field)
        out[field] = hit or _empty()

    tax = _tax_from_components(lines) or _find_labelled(lines, "tax_amount")
    out["tax_amount"] = tax or _empty()

    # vendor name: the first substantial line of the document
    out["vendor_name"] = _empty()
    for raw in lines[:4]:
        t = raw.strip()
        if len(t) >= 6 and not re.search(r"\d{3}", t) and squash(t) not in ("INVOICE", "TAXINVOICE", "BILL"):
            cleaned = re.split(r"\s{2,}|\s\|\s", t)[0].strip()
            cleaned = re.sub(r"\b(TAX\s+)?INVOICE\b", "", cleaned, flags=re.I).strip()
            if len(cleaned) >= 6:
                out["vendor_name"] = _field(cleaned, 0.88, t[:120])
                break

    joined = " ".join(lines)
    if "INR" in joined.upper() or "₹" in joined or "GST" in joined.upper():
        out["currency"] = _field("INR", 0.9, "INR")
    else:
        out["currency"] = _empty("no currency marker")

    out["line_items"] = _parse_lines(lines)
    return out


# ---------------------------------------------------------------------------
# claude backend
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """You are an invoice extraction engine, not an assistant. You return data only.

Rules you must follow exactly:
1. For every value you return, also return `source_quote`: the literal substring of the supplied document text that the value was read from. Copy it character for character.
2. If a field is not present in the document, return null for its value, 0 for its confidence and null for its source_quote. Never invent a value. Never substitute a plausible-looking placeholder.
3. confidence is your calibrated certainty between 0 and 1.
4. Amounts are numbers, not strings with currency symbols. Dates are returned exactly as printed.
5. Return every line item of the invoice in order."""

TOOL_SCHEMA = {
    "name": "record_invoice",
    "description": "Record the fields extracted from one vendor invoice.",
    "input_schema": {
        "type": "object",
        "properties": {
            **{
                f: {
                    "type": "object",
                    "properties": {
                        "value": {"type": ["string", "number", "null"]},
                        "confidence": {"type": "number"},
                        "source_quote": {"type": ["string", "null"]},
                    },
                    "required": ["value", "confidence", "source_quote"],
                }
                for f in FIELDS
            },
            "line_items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "description": {"type": "string"},
                        "qty": {"type": ["number", "null"]},
                        "uom": {"type": ["string", "null"]},
                        "unit_price": {"type": ["number", "null"]},
                        "line_total": {"type": ["number", "null"]},
                        "confidence": {"type": "number"},
                        "source_quote": {"type": ["string", "null"]},
                    },
                    "required": ["description", "line_total", "confidence"],
                },
            },
        },
        "required": FIELDS + ["line_items"],
    },
}


def extract_claude(lines: list[str], page_images: list[bytes] | None = None) -> dict:
    import anthropic  # imported lazily so the heuristic path needs no SDK

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    content: list[dict] = []
    for img in (page_images or [])[:4]:
        import base64
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png",
                       "data": base64.b64encode(img).decode()},
        })
    content.append({
        "type": "text",
        "text": "[DOCUMENT TEXT]\n" + "\n".join(lines),
    })

    msg = client.messages.create(
        model=os.environ.get("EXTRACTION_MODEL", "claude-sonnet-4-5"),
        max_tokens=3000,
        temperature=0,
        system=SYSTEM_PROMPT,
        tools=[TOOL_SCHEMA],
        tool_choice={"type": "tool", "name": "record_invoice"},
        messages=[{"role": "user", "content": content}],
    )
    for block in msg.content:
        if getattr(block, "type", None) == "tool_use":
            data = block.input
            break
    else:
        raise RuntimeError("model returned no structured output")

    out: dict[str, Any] = {}
    for f in FIELDS:
        node = data.get(f) or {}
        if node.get("value") in (None, ""):
            out[f] = _empty()
        else:
            out[f] = _field(node["value"], node.get("confidence", 0.5),
                            node.get("source_quote"), source="claude")
    items = []
    for li in data.get("line_items", []):
        items.append({
            "description": li.get("description"),
            "qty": li.get("qty"),
            "uom": li.get("uom"),
            "unit_price": li.get("unit_price"),
            "line_total": li.get("line_total"),
            "confidence": li.get("confidence", 0.8),
            "qty_inferred": li.get("qty") is None,
            "source_quote": li.get("source_quote"),
        })
    out["line_items"] = items
    return out


def verify_against_source(extracted: dict, source_text: str) -> list[str]:
    """
    Drop any field whose source_quote is not actually present in the document.
    Returns the list of field names that were discarded.
    """
    flat = re.sub(r"\s+", "", source_text).upper()
    discarded = []
    for field in FIELDS:
        node = extracted.get(field)
        if not node or node.get("value") in (None, ""):
            continue
        quote = node.get("source_quote")
        if not quote:
            node.update(_empty("no source quote"))
            discarded.append(field)
            continue
        if re.sub(r"\s+", "", str(quote)).upper() not in flat:
            node.update(_empty("quote not found in document"))
            discarded.append(field)
    return discarded
