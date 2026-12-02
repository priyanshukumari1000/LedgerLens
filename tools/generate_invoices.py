"""
Generate the LedgerLens test invoice corpus.

Eight PDFs from four genuinely different vendor templates, plus one image-only
scan. Run from the project root:

    python tools/generate_invoices.py

Everything downstream depends on this script, so it is the first thing built
and the first thing to run on a fresh clone.
"""
from __future__ import annotations

import io
import os
import random
import sys

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "samples")

W, H = A4


# --------------------------------------------------------------------------
# low level drawing helpers
# --------------------------------------------------------------------------
def _money(v: float) -> str:
    return f"{v:,.2f}"


def _rule(c, y, x0=18 * mm, x1=W - 18 * mm, width=0.6, grey=0.55):
    c.setStrokeGray(grey)
    c.setLineWidth(width)
    c.line(x0, y, x1, y)


class Template:
    """Base template. Subclasses vary labels, order and layout."""

    title = "TAX INVOICE"
    inv_label = "Invoice No."
    date_label = "Invoice Date"
    po_label = "PO Reference"
    tax_label = "GST @ 18%"
    font = "Helvetica"

    def __init__(self, vendor, address, tax_id):
        self.vendor = vendor
        self.address = address
        self.tax_id = tax_id

    # each subclass renders its own body
    def render(self, c, inv):
        raise NotImplementedError


class NorthlineTemplate(Template):
    """Left-aligned header, boxed meta block top right, classic line table."""

    title = "TAX INVOICE"
    inv_label = "Invoice No."
    date_label = "Invoice Date"
    po_label = "Purchase Order"

    def render(self, c, inv):
        y = H - 24 * mm
        c.setFont("Helvetica-Bold", 17)
        c.drawString(18 * mm, y, self.vendor)
        y -= 6 * mm
        c.setFont("Helvetica", 8.5)
        for line in self.address:
            c.drawString(18 * mm, y, line)
            y -= 4.2 * mm
        c.drawString(18 * mm, y, f"GSTIN: {self.tax_id}")

        # meta box, top right
        bx, by = W - 92 * mm, H - 46 * mm
        c.setStrokeGray(0.4)
        c.setLineWidth(0.8)
        c.rect(bx, by, 74 * mm, 28 * mm)
        c.setFont("Helvetica-Bold", 13)
        c.drawString(bx + 4 * mm, by + 21 * mm, self.title)
        c.setFont("Helvetica", 9)
        c.drawString(bx + 4 * mm, by + 14.5 * mm, f"{self.inv_label}: {inv['number']}")
        c.drawString(bx + 4 * mm, by + 9.5 * mm, f"{self.date_label}: {inv['date']}")
        c.drawString(bx + 4 * mm, by + 4.5 * mm, f"{self.po_label}: {inv['po']}")

        y = H - 62 * mm
        c.setFont("Helvetica-Bold", 9)
        c.drawString(18 * mm, y, "Bill To:")
        c.setFont("Helvetica", 9)
        c.drawString(34 * mm, y, "Meridian Industries Pvt Ltd, Plot 14, MIDC Bhosari, Pune 411026")

        y -= 12 * mm
        _rule(c, y + 4 * mm)
        c.setFont("Helvetica-Bold", 8.5)
        c.drawString(18 * mm, y, "#")
        c.drawString(26 * mm, y, "Description")
        c.drawRightString(118 * mm, y, "Qty")
        c.drawString(124 * mm, y, "UOM")
        c.drawRightString(162 * mm, y, "Rate")
        c.drawRightString(W - 18 * mm, y, "Amount")
        _rule(c, y - 2 * mm)

        y -= 8 * mm
        c.setFont("Helvetica", 9)
        for i, li in enumerate(inv["lines"], start=1):
            c.drawString(18 * mm, y, str(i))
            c.drawString(26 * mm, y, li["description"])
            c.drawRightString(118 * mm, y, f"{li['qty']:g}")
            c.drawString(124 * mm, y, li["uom"])
            c.drawRightString(162 * mm, y, _money(li["unit_price"]))
            c.drawRightString(W - 18 * mm, y, _money(li["qty"] * li["unit_price"]))
            y -= 6.5 * mm

        y -= 2 * mm
        _rule(c, y + 2 * mm)
        y -= 4 * mm
        c.setFont("Helvetica", 9.5)
        for label, val in (
            ("Subtotal", inv["subtotal"]),
            (self.tax_label, inv["tax"]),
        ):
            c.drawRightString(162 * mm, y, label)
            c.drawRightString(W - 18 * mm, y, _money(val))
            y -= 6 * mm
        _rule(c, y + 2.5 * mm, x0=120 * mm)
        c.setFont("Helvetica-Bold", 11)
        c.drawRightString(162 * mm, y - 1 * mm, "Total Payable")
        c.drawRightString(W - 18 * mm, y - 1 * mm, f"INR {_money(inv['total'])}")

        c.setFont("Helvetica", 8)
        c.setFillGray(0.35)
        c.drawString(18 * mm, 24 * mm, "Payment terms: NET30. Remit to Northline Logistics, A/C ending 4417, IFSC HDFC0001882.")
        c.drawString(18 * mm, 19 * mm, "This is a computer generated invoice.")
        c.setFillGray(0)


class VertexTemplate(Template):
    """Centred masthead, meta as a label run under the title, tax summary block."""

    title = "BILL"
    inv_label = "Bill #"
    date_label = "Dated"
    po_label = "Against PO"

    def __init__(self, *a, jitter: float = 0.0, **kw):
        super().__init__(*a, **kw)
        self.jitter = jitter

    def render(self, c, inv):
        j = self.jitter
        y = H - 22 * mm - j
        c.setFont("Helvetica-Bold", 19)
        c.drawCentredString(W / 2, y, self.vendor)
        y -= 6 * mm
        c.setFont("Helvetica", 8.5)
        c.drawCentredString(W / 2, y, " | ".join(self.address))
        y -= 4.5 * mm
        c.drawCentredString(W / 2, y, f"GST Registration {self.tax_id}")

        y -= 11 * mm
        c.setFillGray(0.92)
        c.rect(18 * mm, y - 3 * mm, W - 36 * mm, 11 * mm, stroke=0, fill=1)
        c.setFillGray(0)
        c.setFont("Helvetica-Bold", 12)
        c.drawString(21 * mm, y + 0.5 * mm, self.title)
        c.setFont("Helvetica", 9)
        c.drawRightString(
            W - 21 * mm,
            y + 0.5 * mm,
            f"{self.inv_label} {inv['number']}    {self.date_label} {inv['date']}",
        )

        y -= 14 * mm
        c.setFont("Helvetica", 9)
        c.drawString(18 * mm, y, f"{self.po_label}: {inv['po']}")
        y -= 5 * mm
        c.drawString(18 * mm, y, "Customer: Meridian Industries Pvt Ltd, Pune")

        y -= 12 * mm
        c.setFont("Helvetica-Bold", 8.5)
        c.drawString(18 * mm, y, "Particulars")
        c.drawRightString(126 * mm, y, "Quantity")
        c.drawString(132 * mm, y, "Unit")
        c.drawRightString(166 * mm, y, "Price")
        c.drawRightString(W - 18 * mm, y, "Value")
        _rule(c, y - 2.5 * mm)
        y -= 9 * mm
        c.setFont("Helvetica", 9)
        for li in inv["lines"]:
            c.drawString(18 * mm, y, li["description"])
            c.drawRightString(126 * mm, y, f"{li['qty']:g}")
            c.drawString(132 * mm, y, li["uom"])
            c.drawRightString(166 * mm, y, _money(li["unit_price"]))
            c.drawRightString(W - 18 * mm, y, _money(li["qty"] * li["unit_price"]))
            y -= 6.5 * mm

        y -= 6 * mm
        c.setStrokeGray(0.4)
        c.rect(110 * mm, y - 20 * mm, W - 128 * mm, 26 * mm)
        c.setFont("Helvetica", 9)
        c.drawString(113 * mm, y, "Taxable value")
        c.drawRightString(W - 21 * mm, y, _money(inv["subtotal"]))
        c.drawString(113 * mm, y - 6 * mm, "CGST 9%")
        c.drawRightString(W - 21 * mm, y - 6 * mm, _money(inv["tax"] / 2))
        c.drawString(113 * mm, y - 12 * mm, "SGST 9%")
        c.drawRightString(W - 21 * mm, y - 12 * mm, _money(inv["tax"] / 2))
        c.setFont("Helvetica-Bold", 10.5)
        c.drawString(113 * mm, y - 18 * mm, "Invoice Total")
        c.drawRightString(W - 21 * mm, y - 18 * mm, _money(inv["total"]))

        c.setFont("Helvetica", 8)
        c.setFillGray(0.35)
        c.drawString(18 * mm, 24 * mm, "Terms NET45. Bank: Vertex Office Supply LLP, A/C ending 2290, IFSC ICIC0004410.")
        c.setFillGray(0)


class HarbourTemplate(Template):
    """Dense utilitarian layout, meta in a single run of label/value pairs."""

    title = "INVOICE"
    inv_label = "Document Number"
    date_label = "Issued"
    po_label = "Customer Order Ref"

    def render(self, c, inv):
        y = H - 20 * mm
        c.setFont("Helvetica-Bold", 15)
        c.drawString(18 * mm, y, self.vendor.upper())
        c.setFont("Helvetica", 12)
        c.drawRightString(W - 18 * mm, y, self.title)
        y -= 5 * mm
        _rule(c, y, width=1.1, grey=0.2)

        y -= 7 * mm
        c.setFont("Helvetica", 8.5)
        for line in self.address:
            c.drawString(18 * mm, y, line)
            y -= 4 * mm
        c.drawString(18 * mm, y, f"TAX ID {self.tax_id}")

        y2 = H - 32 * mm
        c.setFont("Helvetica", 9)
        for label, value in (
            (self.inv_label, inv["number"]),
            (self.date_label, inv["date"]),
            (self.po_label, inv["po"]),
            ("Terms", "NET30"),
        ):
            c.drawString(118 * mm, y2, f"{label}")
            c.drawRightString(W - 18 * mm, y2, str(value))
            y2 -= 5 * mm

        y = H - 72 * mm
        c.setFillGray(0.15)
        c.rect(18 * mm, y - 1 * mm, W - 36 * mm, 7 * mm, stroke=0, fill=1)
        c.setFillGray(1)
        c.setFont("Helvetica-Bold", 8.5)
        c.drawString(20 * mm, y + 1 * mm, "SERVICE DESCRIPTION")
        c.drawRightString(132 * mm, y + 1 * mm, "QTY")
        c.drawRightString(166 * mm, y + 1 * mm, "RATE")
        c.drawRightString(W - 20 * mm, y + 1 * mm, "EXTENDED")
        c.setFillGray(0)

        y -= 9 * mm
        c.setFont("Helvetica", 9)
        for li in inv["lines"]:
            c.drawString(20 * mm, y, f"{li['description']} ({li['uom']})")
            c.drawRightString(132 * mm, y, f"{li['qty']:g}")
            c.drawRightString(166 * mm, y, _money(li["unit_price"]))
            c.drawRightString(W - 20 * mm, y, _money(li["qty"] * li["unit_price"]))
            y -= 6.5 * mm

        y -= 4 * mm
        _rule(c, y + 3 * mm)
        c.setFont("Helvetica", 9.5)
        c.drawRightString(166 * mm, y - 1 * mm, "Net amount")
        c.drawRightString(W - 20 * mm, y - 1 * mm, _money(inv["subtotal"]))
        c.drawRightString(166 * mm, y - 7 * mm, "GST 18%")
        c.drawRightString(W - 20 * mm, y - 7 * mm, _money(inv["tax"]))
        c.setFont("Helvetica-Bold", 11.5)
        c.drawRightString(166 * mm, y - 15 * mm, "AMOUNT DUE")
        c.drawRightString(W - 20 * mm, y - 15 * mm, f"INR {_money(inv['total'])}")

        c.setFont("Helvetica", 8)
        c.setFillGray(0.35)
        c.drawString(18 * mm, 22 * mm, "Remittance: Harbour Freight Co, A/C ending 7731, IFSC AXIS0000912.")
        c.setFillGray(0)


class QadriTemplate(Template):
    """Services invoice. Carries a 'Ref' line rather than a numbered field."""

    title = "SERVICE INVOICE"
    date_label = "Period Ending"
    po_label = "Order Ref"

    def render(self, c, inv):
        y = H - 24 * mm
        c.setFont("Helvetica-Bold", 16)
        c.drawString(18 * mm, y, self.vendor)
        y -= 5.5 * mm
        c.setFont("Helvetica-Oblique", 9)
        c.drawString(18 * mm, y, "Annual maintenance and technical support")
        y -= 6 * mm
        c.setFont("Helvetica", 8.5)
        for line in self.address:
            c.drawString(18 * mm, y, line)
            y -= 4.2 * mm
        c.drawString(18 * mm, y, f"GSTIN {self.tax_id}")

        y -= 12 * mm
        c.setFont("Helvetica-Bold", 13)
        c.drawString(18 * mm, y, self.title)
        y -= 8 * mm
        c.setFont("Helvetica", 9)
        # Deliberately no invoice-number field on this template when number is None
        if inv.get("number"):
            c.drawString(18 * mm, y, f"Invoice Ref: {inv['number']}")
            y -= 5 * mm
        c.drawString(18 * mm, y, f"{self.date_label}: {inv['date']}")
        y -= 5 * mm
        c.drawString(18 * mm, y, f"{self.po_label}: {inv['po']}")
        y -= 5 * mm
        c.drawString(18 * mm, y, "Client: Meridian Industries Pvt Ltd, Pune")

        y -= 14 * mm
        _rule(c, y + 5 * mm)
        c.setFont("Helvetica-Bold", 8.5)
        c.drawString(18 * mm, y, "Service")
        c.drawRightString(130 * mm, y, "Units")
        c.drawRightString(166 * mm, y, "Rate")
        c.drawRightString(W - 18 * mm, y, "Amount")
        _rule(c, y - 2.5 * mm)
        y -= 9 * mm
        c.setFont("Helvetica", 9)
        for li in inv["lines"]:
            c.drawString(18 * mm, y, li["description"])
            c.drawRightString(130 * mm, y, f"{li['qty']:g} {li['uom']}")
            c.drawRightString(166 * mm, y, _money(li["unit_price"]))
            c.drawRightString(W - 18 * mm, y, _money(li["qty"] * li["unit_price"]))
            y -= 6.5 * mm

        y -= 6 * mm
        c.setFont("Helvetica", 9.5)
        c.drawRightString(166 * mm, y, "Sub total")
        c.drawRightString(W - 18 * mm, y, _money(inv["subtotal"]))
        c.drawRightString(166 * mm, y - 6 * mm, "GST @ 18%")
        c.drawRightString(W - 18 * mm, y - 6 * mm, _money(inv["tax"]))
        _rule(c, y - 9.5 * mm, x0=120 * mm)
        c.setFont("Helvetica-Bold", 11)
        c.drawRightString(166 * mm, y - 14 * mm, "Grand Total")
        c.drawRightString(W - 18 * mm, y - 14 * mm, f"INR {_money(inv['total'])}")

        c.setFont("Helvetica", 8)
        c.setFillGray(0.35)
        c.drawString(18 * mm, 22 * mm, "Kindly remit within 30 days. A/C ending 5504, IFSC SBIN0012345.")
        c.setFillGray(0)


# --------------------------------------------------------------------------
# corpus definition
# --------------------------------------------------------------------------
NORTHLINE = NorthlineTemplate(
    "Northline Logistics Pvt Ltd",
    ["Gat 221, Chakan MIDC Phase II", "Pune 410501, Maharashtra"],
    "27AABCN1234M1Z5",
)
VERTEX = VertexTemplate(
    "Vertex Office Supply LLP",
    ["No 8, Hosur Road", "Bengaluru 560068"],
    "29AACCV5678P1Z2",
)
VERTEX_REISSUE = VertexTemplate(
    "Vertex Office Supply LLP",
    ["No 8, Hosur Road", "Bengaluru 560068"],
    "29AACCV5678P1Z2",
    jitter=3.5 * mm,
)
HARBOUR = HarbourTemplate(
    "Harbour Freight Co",
    ["Unit 42, JNPT Logistics Park", "Navi Mumbai 400707"],
    "24AADCH9012Q1Z8",
)
QADRI = QadriTemplate(
    "Qadri Technical Services",
    ["301 Vasant Chambers, Andheri East", "Mumbai 400069"],
    "07AAECQ3456R1Z1",
)


def _totals(lines, rate=18.0):
    sub = round(sum(li["qty"] * li["unit_price"] for li in lines), 2)
    tax = round(sub * rate / 100.0, 2)
    return sub, tax, round(sub + tax, 2)


def build_corpus():
    corpus = []

    # --- INV-A: happy path, partial bill against PO-2026-0041 ---------------
    lines = [
        {"description": "LTL freight Pune to Nashik", "qty": 12, "uom": "TRIP", "unit_price": 4150.00},
        {"description": "Fuel surcharge", "qty": 1, "uom": "LOT", "unit_price": 6200.00},
    ]
    sub, tax, tot = _totals(lines)
    corpus.append(("INV-A-clean.pdf", NORTHLINE, {
        "number": "NL-4471", "date": "14/03/2026", "po": "PO-2026-0041",
        "lines": lines, "subtotal": sub, "tax": tax, "total": tot}))

    # --- INV-B: second happy path, exact match ------------------------------
    lines = [
        {"description": "A4 copier paper 80gsm", "qty": 200, "uom": "REAM", "unit_price": 285.00},
    ]
    sub, tax, tot = _totals(lines)
    inv_b = {"number": "VX-9920", "date": "Mar 18 2026", "po": "PO-2026-0047",
             "lines": lines, "subtotal": sub, "tax": tax, "total": tot}
    corpus.append(("INV-B-bundled.pdf", VERTEX, inv_b))

    # --- INV-C: becomes the scanned document --------------------------------
    lines = [
        {"description": "Container drayage JNPT to Bhiwandi", "qty": 6, "uom": "TRIP", "unit_price": 8750.00},
        {"description": "Dock handling charges", "qty": 6, "uom": "TRIP", "unit_price": 1200.00},
    ]
    sub, tax, tot = _totals(lines)
    corpus.append(("INV-C-scanned.pdf", HARBOUR, {
        "number": "HF-2211", "date": "2026-03-21", "po": "PO-2026-0058",
        "lines": lines, "subtotal": sub, "tax": tax, "total": tot}))

    # --- INV-D: the rest of PO-2026-0041, no sign it is partial -------------
    lines = [
        {"description": "Warehouse handling labour", "qty": 40, "uom": "HR", "unit_price": 350.00},
    ]
    sub, tax, tot = _totals(lines)
    corpus.append(("INV-D-partial.pdf", NORTHLINE, {
        "number": "NL-4489", "date": "28/03/2026", "po": "PO-2026-0041",
        "lines": lines, "subtotal": sub, "tax": tax, "total": tot}))

    # --- INV-E: same invoice number as B, different bytes -------------------
    corpus.append(("INV-E-duplicate.pdf", VERTEX_REISSUE, dict(inv_b)))

    # --- INV-F: no invoice number, unreadable date --------------------------
    lines = [
        {"description": "AMC server maintenance Q1", "qty": 1, "uom": "LOT", "unit_price": 48000.00},
    ]
    sub, tax, tot = _totals(lines)
    corpus.append(("INV-F-missing.pdf", QADRI, {
        "number": None, "date": "1?/0?/202?", "po": "PO-2026-0052",
        "lines": lines, "subtotal": sub, "tax": tax, "total": tot}))

    # --- INV-G: 7.4% over the agreed unit price -----------------------------
    lines = [
        {"description": "Container drayage JNPT to Panvel", "qty": 4, "uom": "TRIP", "unit_price": 9400.00},
    ]
    sub, tax, tot = _totals(lines)
    corpus.append(("INV-G-overtol.pdf", HARBOUR, {
        "number": "HF-2240", "date": "2026-04-02", "po": "PO-2026-0061",
        "lines": lines, "subtotal": sub, "tax": tax, "total": tot}))

    # --- INV-H: vendor not in the registry at all ---------------------------
    solace = NorthlineTemplate(
        "Solace Interiors",
        ["12 Linking Road, Bandra West", "Mumbai 400050"],
        "27AAGCS2211L1Z9",
    )
    lines = [
        {"description": "Workstation refurbishment phase 1", "qty": 1, "uom": "LOT", "unit_price": 125000.00},
    ]
    sub, tax, tot = _totals(lines)
    corpus.append(("INV-H-newvendor.pdf", solace, {
        "number": "SI-0031", "date": "05/04/2026", "po": "PO-2026-0070",
        "lines": lines, "subtotal": sub, "tax": tax, "total": tot}))

    return corpus


def render_pdf(path, template, inv):
    c = rl_canvas.Canvas(path, pagesize=A4)
    c.setTitle(os.path.basename(path))
    template.render(c, inv)
    c.showPage()
    c.save()


def scannify(path):
    """Rasterise, skew and add noise, then re-wrap as an image-only PDF."""
    import fitz
    from PIL import Image, ImageFilter

    doc = fitz.open(path)
    page = doc[0]
    pix = page.get_pixmap(dpi=200)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    doc.close()

    img = img.rotate(-1.4, expand=True, fillcolor=(255, 255, 255), resample=Image.BICUBIC)
    img = img.filter(ImageFilter.GaussianBlur(radius=0.4))

    random.seed(7)
    px = img.load()
    w, h = img.size
    for _ in range(int(w * h * 0.004)):
        x, y = random.randrange(w), random.randrange(h)
        v = random.randint(140, 205)
        px[x, y] = (v, v, v)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=72)
    buf.seek(0)

    out = fitz.open()
    pg = out.new_page(width=595, height=842)
    pg.insert_image(fitz.Rect(0, 0, 595, 842), stream=buf.read())
    out.save(path, deflate=True)
    out.close()


def main():
    os.makedirs(OUT, exist_ok=True)
    corpus = build_corpus()
    for name, template, inv in corpus:
        path = os.path.join(OUT, name)
        render_pdf(path, template, inv)
        if name == "INV-C-scanned.pdf":
            scannify(path)
            note = "image-only scan, 200 dpi, skewed"
        else:
            note = "text PDF"
        size = os.path.getsize(path)
        print(f"  {name:<24} {size/1024:6.1f} KB  {note}")
    print(f"\n{len(corpus)} invoices written to {OUT}")


if __name__ == "__main__":
    sys.exit(main())
