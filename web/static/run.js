/* LedgerLens live run view: the conveyor. */

const STAGES = [
  ["ingest", "Ingest"],
  ["classify", "Classify document"],
  ["ocr", "OCR"],
  ["extract", "Extract to schema"],
  ["normalise", "Normalise"],
  ["vendor", "Resolve vendor"],
  ["match_po", "Match purchase order"],
  ["validate", "Validate"],
  ["decide", "Decide and persist"],
];

const $ = (s) => document.querySelector(s);
const el = (tag, cls, html) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (html !== undefined) n.innerHTML = html;
  return n;
};
const esc = (s) =>
  String(s === null || s === undefined ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v) =>
  v === null || v === undefined || v === "" || v === "None"
    ? "—"
    : Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

let elapsedTimer = null;
let runStart = 0;

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("on");
  setTimeout(() => t.classList.remove("on"), 2600);
}

/* ------------------------------------------------------------------ */
/* shell                                                               */
/* ------------------------------------------------------------------ */
function resetBoard(runId, filename) {
  $("#empty").style.display = "none";
  $("#runhead-card").style.display = "";
  $("#rid").textContent = runId;
  $("#rfile").textContent = filename;
  $("#verdict").innerHTML = "";

  const rail = $("#rail");
  rail.innerHTML = "";
  STAGES.forEach(() => rail.appendChild(el("i")));

  const box = $("#stages");
  box.innerHTML = "";
  STAGES.forEach(([name, label], i) => {
    const card = el("div", "stage queued");
    card.id = "stage-" + name;
    card.innerHTML = `
      <div class="st-head">
        <span class="st-seq">${i + 1}</span>
        <span class="st-name">${esc(label)}</span>
        <span class="chip queued" data-chip>queued</span>
        <span class="st-ms" data-ms></span>
      </div>
      <div class="st-sum" data-sum>waiting</div>
      <div class="st-body hide" data-body></div>`;
    card.querySelector(".st-head").addEventListener("click", () => {
      const body = card.querySelector("[data-body]");
      if (body.innerHTML.trim()) body.classList.toggle("hide");
    });
    box.appendChild(card);
  });

  runStart = Date.now();
  clearInterval(elapsedTimer);
  elapsedTimer = setInterval(() => {
    $("#relapsed").textContent = ((Date.now() - runStart) / 1000).toFixed(1) + "s elapsed";
  }, 100);
}

function markStage(seq, name, status, summary, ms) {
  const card = document.getElementById("stage-" + name);
  if (!card) return;
  card.className = "stage " + status;
  const chip = card.querySelector("[data-chip]");
  chip.className = "chip " + status;
  chip.innerHTML = status === "running" ? '<span class="dot"></span>running' : esc(status);
  if (ms !== undefined) card.querySelector("[data-ms]").textContent = ms + " ms";
  if (summary !== undefined) card.querySelector("[data-sum]").innerHTML = esc(summary);
  $("#rail").children[seq - 1].className = status;
  $("#rprog").textContent = `${seq} of ${STAGES.length}`;
  if (status === "running") card.scrollIntoView({ behavior: "smooth", block: "center" });
}

/* ------------------------------------------------------------------ */
/* per-stage detail renderers                                          */
/* ------------------------------------------------------------------ */
function kv(pairs) {
  return (
    '<dl class="kv">' +
    pairs.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("") +
    "</dl>"
  );
}

const RENDER = {
  ingest: (p) =>
    kv([
      ["file", p.filename],
      ["source", p.source],
      ["size", (p.bytes / 1024).toFixed(1) + " KB"],
      ["pages", p.pages],
      ["sha-256", p.sha256],
    ]),

  classify: (p) =>
    kv([
      ["document type", p.doc_type],
      ["extractable characters", (p.chars || 0).toLocaleString()],
      ["per page", p.chars_per_page],
      ["money values present", p.has_money_values ? "yes" : "no"],
      ["decision", p.reason],
    ]),

  ocr: (p) =>
    kv([
      ["engine", p.engine],
      ["mean confidence", p.mean_confidence + "%"],
      ["confidence floor", p.floor + "%"],
      ["below floor", p.below_floor ? "yes — blocks auto-approval" : "no"],
      ["text rows recovered", p.rows],
    ]) +
    (p.sample && p.sample.length
      ? `<h2 class="sec" style="margin:14px 0 6px">Reconstructed rows</h2>
         <table class="t"><tbody>${p.sample
           .map((r) => `<tr><td style="font-family:var(--mono);font-size:11.5px">${esc(r)}</td></tr>`)
           .join("")}</tbody></table>`
      : ""),

  extract: (p) => {
    const f = p.fields || {};
    const order = [
      "invoice_number", "invoice_date", "vendor_name", "vendor_tax_id",
      "po_reference", "currency", "subtotal", "tax_amount", "total_amount",
    ];
    const cards = order
      .map((k) => {
        const n = f[k] || {};
        const c = Number(n.confidence || 0);
        const none = n.value === null || n.value === undefined || n.value === "";
        const cls = none ? "null" : c < 0.7 ? "low" : "";
        const bar = none ? "zero" : c < 0.7 ? "low" : "";
        return `<div class="field ${cls}">
          <div class="fl">${esc(k.replace(/_/g, " "))}</div>
          <div class="fv ${none ? "none" : ""}">${none ? "not found" : esc(n.value)}</div>
          <div class="meter"><i class="${bar}" style="width:${Math.round(c * 100)}%"></i></div>
          <div class="quote">${none ? esc(n.source || "no value to quote") : "“" + esc(n.source_quote) + "”"}</div>
        </div>`;
      })
      .join("");

    const items = (f.line_items || [])
      .map(
        (li, i) => `<tr${li.qty_inferred ? ' class="flag"' : ""}>
          <td class="num">${i + 1}</td><td>${esc(li.description)}</td>
          <td class="num">${li.qty === null ? "—" : li.qty}${li.qty_inferred ? " *" : ""}</td>
          <td>${esc(li.uom || "—")}</td>
          <td class="num">${money(li.unit_price)}</td>
          <td class="num">${money(li.line_total)}</td></tr>`
      )
      .join("");

    return (
      `<div style="font-size:12.5px;color:var(--muted);margin-bottom:10px">
         backend <b style="font-family:var(--mono)">${esc(p.backend)}</b> ·
         every value carries the literal text it was read from; anything that
         cannot be found in the document is discarded rather than kept.
         ${p.discarded && p.discarded.length
           ? `<br><span style="color:var(--fail)">discarded as unverified: ${esc(p.discarded.join(", "))}</span>`
           : ""}
       </div>
       <div class="fieldgrid">${cards}</div>` +
      (items
        ? `<h2 class="sec" style="margin:16px 0 6px">Line items</h2>
           <table class="t"><thead><tr><th class="num">#</th><th>Description</th>
           <th class="num">Qty</th><th>UOM</th><th class="num">Unit price</th>
           <th class="num">Line total</th></tr></thead><tbody>${items}</tbody></table>
           ${(f.line_items || []).some((li) => li.qty_inferred)
             ? `<div style="font-size:11.5px;color:var(--faint);margin-top:6px">
                  * quantity derived from amount ÷ rate because it was not legible on the document</div>`
             : ""}`
        : `<div style="color:var(--faint);font-size:12.5px;margin-top:12px">No line items were recovered.</div>`)
    );
  },

  normalise: (p) => {
    const rows = (p.trail || [])
      .map(
        (t) =>
          `<tr${t.field === "tax_posture" ? ' class="flag"' : ""}>
             <td>${esc(t.field.replace(/_/g, " "))}</td>
             <td style="font-family:var(--mono);font-size:11.5px">${esc(t.raw)}</td>
             <td style="font-family:var(--mono);font-size:11.5px">${esc(t.normalised)}</td>
             <td style="color:var(--muted)">${esc(t.note || "")}</td></tr>`
      )
      .join("");
    return `<table class="t"><thead><tr><th>Field</th><th>Raw</th>
      <th>Normalised</th><th>Note</th></tr></thead><tbody>${rows}</tbody></table>`;
  },

  vendor: (p) =>
    kv([
      ["strategy", p.strategy],
      ["score", p.score],
      ["reason", p.reason],
      ["vendor id", p.vendor ? p.vendor.vendor_id : "—"],
      ["approved", p.vendor ? (p.vendor.is_approved ? "yes" : "no") : "—"],
      ["payment terms", p.vendor ? p.vendor.payment_terms : "—"],
      ["tolerance override", p.vendor && p.vendor.tolerance_pct_override ? p.vendor.tolerance_pct_override + "%" : "none"],
    ]),

  match_po: (p) => {
    const strip = kv([
      ["strategy", p.strategy],
      ["purchase order", p.po_number || "none"],
      ["reason", p.reason],
      ["invoice value, tax-exclusive", money(p.ex_tax_amount) + "  (" + esc(p.ex_tax_basis) + ")"],
      ["expected (remaining on PO)", money(p.expected_amount)],
      ["match confidence", p.confidence],
    ]);

    const pairs = (p.pairs || [])
      .map((pr) => {
        const i = pr.invoice, po = pr.po;
        return `<tr${po ? "" : ' class="bad"'}>
          <td>${esc(i.description)}<div style="color:var(--faint);font-size:11px">
              ${i.qty === null ? "—" : i.qty} ${esc(i.uom || "")} × ${money(i.unit_price)} = ${money(i.line_total)}</div></td>
          <td class="num">${po ? pr.similarity : "—"}</td>
          <td>${po
            ? esc(po.description) +
              `<div style="color:var(--faint);font-size:11px">ordered ${po.qty_ordered} ${esc(po.uom)} × ${money(po.unit_price)}
                 · received ${po.qty_received} · invoiced to date ${po.qty_invoiced_to_date}</div>`
            : '<span style="color:var(--fail)">no PO line matched</span>'}</td></tr>`;
      })
      .join("");

    const unbilled = (p.unbilled_on_po || [])
      .map(
        (u) =>
          `<tr class="muted"><td colspan="3">PO line ${u.line_no} not billed on this invoice —
             ${esc(u.description)} (${u.qty_ordered} ${esc(u.uom)} × ${money(u.unit_price)})</td></tr>`
      )
      .join("");

    const cands = (p.candidates || []).length
      ? `<h2 class="sec" style="margin:14px 0 6px">Candidates considered</h2>
         <table class="t"><thead><tr><th>PO</th><th class="num">Balance</th>
         <th class="num">Amount score</th><th class="num">Content score</th></tr></thead><tbody>
         ${p.candidates
           .map(
             (c) =>
               `<tr><td>${esc(c.po_number)}</td><td class="num">${money(c.balance)}</td>
                <td class="num">${c.amount_score}</td><td class="num">${c.content_score}</td></tr>`
           )
           .join("")}</tbody></table>`
      : "";

    return (
      strip +
      (pairs
        ? `<h2 class="sec" style="margin:14px 0 6px">Line alignment</h2>
           <table class="t"><thead><tr><th>Invoice line</th><th class="num">Score</th>
           <th>PO line</th></tr></thead><tbody>${pairs}${unbilled}</tbody></table>`
        : "") +
      cands
    );
  },

  validate: (p) => {
    const rules = p.rules || [];
    const box = el("div", "rulelist");
    rules.forEach((r, i) => {
      const node = el("div", "rule");
      node.style.animationDelay = i * 45 + "ms";
      node.innerHTML = `
        <span class="rc">${esc(r.code)}</span>
        <span class="chip ${r.result}">${esc(r.result)}</span>
        <div style="flex:1">
          <div class="rt">${esc(r.title)}</div>
          <div class="rr">${esc(r.reason)}</div>
          ${r.observed && r.observed !== "None"
            ? `<div class="rn">observed ${esc(r.observed)} · threshold ${esc(r.threshold)}</div>`
            : ""}
        </div>`;
      box.appendChild(node);
    });
    return box.outerHTML;
  },

  decide: (p) =>
    kv([
      ["verdict", p.verdict],
      ["note", p.note || "—"],
      ["next action", p.next_action],
      ["extraction confidence", p.extraction_confidence],
      ["match confidence", p.match_confidence],
      ["PO lines consumed", (p.po_consumed || []).length
        ? p.po_consumed.map((c) => `line ${c.po_line} +${c.qty} (now ${c.qty_invoiced_to_date})`).join("; ")
        : "none — balances untouched"],
      ["PO closed", p.po_closed || "no"],
    ]),
};

function renderBody(name, payload) {
  const card = document.getElementById("stage-" + name);
  if (!card) return;
  const body = card.querySelector("[data-body]");
  if (!payload || !Object.keys(payload).length) {
    body.innerHTML = "";
    return;
  }
  try {
    body.innerHTML = (RENDER[name] || ((p) => `<pre style="font:11.5px var(--mono);white-space:pre-wrap">${esc(JSON.stringify(p, null, 2))}</pre>`))(payload);
  } catch (e) {
    body.innerHTML = `<pre style="font:11.5px var(--mono);white-space:pre-wrap">${esc(JSON.stringify(payload, null, 2))}</pre>`;
  }
  // validate and extract carry the reasoning, so open them automatically
  if (name === "validate" || name === "extract") body.classList.remove("hide");
}

/* ------------------------------------------------------------------ */
/* decision banner                                                     */
/* ------------------------------------------------------------------ */
function renderVerdict(ev, runId) {
  if (ev.status === "failed") {
    $("#verdict").innerHTML = `<div class="verdict reject"><h3>Run failed</h3>
      <div class="sub">${esc(ev.summary || "")}</div></div>`;
    return;
  }
  const v = ev.decision;
  const chain = (ev.reason_chain || []).map((r) => `<li>${esc(r)}</li>`).join("");
  const mail = ev.notification
    ? `<div class="mail"><div class="mh">Notification drafted — shown, not sent</div>
       <div style="font-size:12.5px;margin-bottom:6px"><b>To:</b> ${esc(ev.notification.to)} &nbsp;
       <b>Subject:</b> ${esc(ev.notification.subject)}</div>
       <pre>${esc(ev.notification.body)}</pre></div>`
    : "";

  $("#verdict").innerHTML = `
    <div class="verdict ${v}">
      <h3>${esc(ev.verdict_label || v)}</h3>
      <div class="sub">${esc(ev.note || "")}</div>
      <ol>${chain}</ol>
      <div class="confrow">
        <span>extraction confidence <b>${(ev.extraction_confidence ?? 0).toFixed(2)}</b></span>
        <span>match confidence <b>${(ev.match_confidence ?? 0).toFixed(2)}</b></span>
        <span>total time <b>${((ev.duration_ms || 0) / 1000).toFixed(1)}s</b></span>
      </div>
      <div class="actions">
        <a class="btn" href="/api/runs/${runId}/export">Download decision JSON</a>
        <a class="btn" href="/api/runs/${runId}/document" target="_blank">View the invoice</a>
        <button class="btn" id="btn-override">Override</button>
        <a class="btn" href="/dashboard">Open dashboard</a>
      </div>
      <div class="memo"><h4>Decision memo</h4>${mdToHtml(ev.memo_md || "")}</div>
      ${mail}
    </div>`;

  $("#btn-override").addEventListener("click", () => overrideFlow(runId));
}

function mdToHtml(md) {
  // Italic markers only count at a word boundary, otherwise run_ids and
  // snake_case verdict names get chewed into <em> tags.
  return esc(md)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])_([^_\n]+)_(?=[\s).,]|$)/g, "$1<em>$2</em>")
    .replace(/\n\n/g, "</p><p>")
    .replace(/^/, "<p>")
    .replace(/$/, "</p>");
}

async function overrideFlow(runId) {
  const verdict = prompt(
    "Override to which verdict?\n\nauto_approve / approve_with_note / hold_for_review / reject");
  if (!verdict) return;
  const note = prompt("Reason for the override (required, recorded in the audit trail):");
  if (!note) return;
  const res = await fetch(`/api/runs/${runId}/override`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ verdict: verdict.trim(), note, by: "reviewer" }),
  });
  toast(res.ok
    ? "Override recorded as a new audit event; the original decision is kept."
    : "Override rejected — check the verdict name.");
}

/* ------------------------------------------------------------------ */
/* driving a run                                                       */
/* ------------------------------------------------------------------ */
function watch(runId, filename) {
  resetBoard(runId, filename);
  const src = new EventSource(`/api/runs/${runId}/stream`);
  src.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.event === "stage_started") {
      markStage(ev.seq, ev.name, "running");
    } else if (ev.event === "stage_completed") {
      markStage(ev.seq, ev.name, ev.status, ev.summary, ev.duration_ms);
      renderBody(ev.name, ev.payload);
    } else if (ev.event === "run_completed") {
      clearInterval(elapsedTimer);
      $("#relapsed").textContent = ((ev.duration_ms || 0) / 1000).toFixed(1) + "s total";
      renderVerdict(ev, runId);
      src.close();
      loadBackend();
    }
  };
  src.onerror = () => src.close();
}

async function runSample(file, label) {
  const res = await fetch(`/api/samples/${encodeURIComponent(file)}`, { method: "POST" });
  if (!res.ok) { toast("Could not start: " + (await res.text()).slice(0, 120)); return; }
  const { run_id } = await res.json();
  watch(run_id, file);
}

async function upload(f) {
  if (!f) return;
  const fd = new FormData();
  fd.append("file", f);
  const res = await fetch("/api/runs", { method: "POST", body: fd });
  if (!res.ok) { toast("Upload refused: " + (await res.text()).slice(0, 120)); return; }
  const { run_id } = await res.json();
  watch(run_id, f.name);
}

async function loadSamples() {
  const list = await (await fetch("/api/samples")).json();
  const box = $("#samples");
  box.innerHTML = "";
  if (!list.length) {
    box.innerHTML = `<div style="font-size:12.5px;color:var(--faint)">
      No samples yet — run <code>python tools/generate_invoices.py</code>.</div>`;
    return;
  }
  list.forEach((s) => {
    const b = el("button", "sample");
    b.innerHTML = `<b>${esc(s.label)}</b><em>${esc(s.kind)}</em>`;
    b.title = s.file;
    b.addEventListener("click", () => runSample(s.file, s.label));
    box.appendChild(b);
  });
}

async function loadBackend() {
  try {
    const s = await (await fetch("/api/stats")).json();
    $("#backend").textContent = "extraction: " + s.backend;
  } catch (e) { /* ignore */ }
}

/* drop zone */
const drop = $("#drop"), fileInput = $("#file");
drop.addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", (e) => upload(e.target.files[0]));
["dragenter", "dragover"].forEach((t) =>
  drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("hot"); }));
["dragleave", "drop"].forEach((t) =>
  drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("hot"); }));
drop.addEventListener("drop", (e) => upload(e.dataTransfer.files[0]));

loadSamples();
loadBackend();

/* deep link: /?run=run_xxxx replays a finished run */
const qp = new URLSearchParams(location.search);
if (qp.get("run")) {
  fetch(`/api/runs/${qp.get("run")}`)
    .then((r) => r.json())
    .then((r) => watch(r.id, r.filename))
    .catch(() => {});
}
