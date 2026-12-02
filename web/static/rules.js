/* LedgerLens rules editor: the thresholds are data, and this writes them. */

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const META = {
  global_tolerance_pct: ["Global tolerance", "Percent variance allowed between the invoice and the PO's remaining balance"],
  absolute_tolerance_floor: ["Absolute tolerance floor", "Minimum currency amount of variance always allowed, so rounding never trips a rule"],
  auto_approve_ceiling: ["Auto-approve ceiling", "A clean invoice above this value still goes to a human"],
  extraction_confidence_threshold: ["Extraction confidence threshold", "Below this, the invoice is held however well the numbers line up"],
  match_confidence_threshold: ["Match confidence threshold", "1.00 is an explicit PO reference, 0.80 inferred by amount, 0.65 by line content"],
  vendor_fuzzy_threshold: ["Vendor fuzzy-match threshold", "Token-set similarity required to accept a vendor name match"],
  line_fuzzy_threshold: ["Line fuzzy-match threshold", "Similarity required to align an invoice line to a PO line"],
  ocr_confidence_floor: ["OCR confidence floor", "Mean OCR confidence below this blocks auto-approval"],
  near_duplicate_amount_pct: ["Near-duplicate amount window", "Percent difference within which two invoices look like the same one"],
  near_duplicate_date_days: ["Near-duplicate date window", "Days apart within which two similar invoices are flagged"],
};

let original = {};

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("on");
  setTimeout(() => t.classList.remove("on"), 2600);
}

async function load() {
  const cfg = await (await fetch("/api/rules")).json();
  original = { ...cfg };
  $("#form").innerHTML = Object.keys(META)
    .map((k) => {
      const [label, help] = META[k];
      return `<label for="f-${k}">${esc(label)}<small>${esc(help)}</small></label>
              <input id="f-${k}" data-k="${k}" type="number" step="any" value="${esc(cfg[k])}">`;
    })
    .join("");
  try {
    const s = await (await fetch("/api/stats")).json();
    $("#backend").textContent = "extraction: " + s.backend;
  } catch (e) { /* ignore */ }
}

$("#save").addEventListener("click", async () => {
  const body = {};
  document.querySelectorAll("#form input").forEach((i) => {
    body[i.dataset.k] = parseFloat(i.value);
  });
  const res = await fetch("/api/rules", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (res.ok) {
    original = await res.json();
    toast("Saved to config/rules.json — the next run uses these values.");
  } else {
    toast("Save failed.");
  }
});

$("#revert").addEventListener("click", () => {
  document.querySelectorAll("#form input").forEach((i) => {
    i.value = original[i.dataset.k];
  });
  toast("Reverted to the last saved values.");
});

load();
