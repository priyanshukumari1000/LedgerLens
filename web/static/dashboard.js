/* LedgerLens dashboard: KPI strip, run table with per-rule markers, PO state. */

const $ = (s) => document.querySelector(s);
const esc = (s) =>
  String(s === null || s === undefined ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v) =>
  v === null || v === undefined || v === "" || v === "None"
    ? "—"
    : Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const LABEL = {
  auto_approve: "Auto-approve",
  approve_with_note: "Approve with note",
  hold_for_review: "Hold for review",
  reject: "Reject",
};

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("on");
  setTimeout(() => t.classList.remove("on"), 2600);
}

function when(iso) {
  if (!iso) return "—";
  // the API returns offset-aware ISO strings; only add Z when there is no offset
  const hasTz = /(Z|[+-]\d{2}:?\d{2})$/.test(iso);
  const d = new Date(hasTz ? iso : iso + "Z");
  if (isNaN(d)) return iso;
  const today = new Date();
  const same = d.toDateString() === today.toDateString();
  return same
    ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })
    : d.toLocaleDateString() + " " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

async function loadKpis() {
  const s = await (await fetch("/api/stats")).json();
  $("#backend").textContent = "extraction: " + s.backend;
  const c = s.counts;
  const tiles = [
    { l: "Runs recorded", v: s.total_runs, s: "all time", f: "" },
    { l: "Auto-approved", v: s.automation_rate + "%", s: `${c.auto_approve} invoice(s) with no human`, f: "auto_approve", big: true },
    { l: "Approved with note", v: c.approve_with_note, s: "posted, flagged", f: "approve_with_note" },
    { l: "Held for review", v: c.hold_for_review, s: "the human workload", f: "hold_for_review" },
    { l: "Rejected", v: c.reject, s: "money not spent", f: "reject" },
    { l: "Value auto-approved", v: "₹" + money(s.value_auto_approved), s: "straight through", f: "auto_approve" },
    { l: "Median run time", v: s.median_seconds + "s", s: "received to decision", f: "" },
  ];
  $("#kpis").innerHTML = tiles
    .map(
      (t) => `<div class="kpi ${t.big ? "big" : ""}" data-f="${t.f}">
        <div class="l">${esc(t.l)}</div><div class="v">${esc(t.v)}</div>
        <div class="s">${esc(t.s)}</div></div>`
    )
    .join("");
  document.querySelectorAll(".kpi").forEach((k) =>
    k.addEventListener("click", () => {
      $("#fdecision").value = k.dataset.f || "";
      loadRuns();
    })
  );
}

async function loadRuns() {
  const q = $("#q").value.trim();
  const d = $("#fdecision").value;
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (d) params.set("decision", d);
  const runs = await (await fetch("/api/runs?" + params)).json();

  $("#count").textContent = `${runs.length} run${runs.length === 1 ? "" : "s"}`;
  $("#empty").style.display = runs.length ? "none" : "";
  $("#rows").innerHTML = runs
    .map((r) => {
      const strip = (r.rules || [])
        .map((x) => `<i class="${x.result}" title="${x.code}: ${x.result}"></i>`)
        .join("");
      const ec = Math.round((r.extraction_confidence || 0) * 100);
      const mc = Math.round((r.match_confidence || 0) * 100);
      return `<tr>
        <td><a href="/?run=${esc(r.id)}" style="font-family:var(--mono);font-size:11.5px">${esc(r.id)}</a></td>
        <td style="white-space:nowrap">${esc(when(r.created_at))}</td>
        <td>${esc(r.filename)}<div style="color:var(--faint);font-size:11px">${esc(r.doc_type || "")}</div></td>
        <td>${r.vendor_name
            ? esc(r.vendor_name)
            : '<span style="color:var(--warn)">unknown</span>'}</td>
        <td style="font-family:var(--mono);font-size:11.5px">${r.invoice_number
            ? esc(r.invoice_number)
            : '<em style="color:var(--faint)">—</em>'}</td>
        <td class="num">${money(r.total_amount)}</td>
        <td style="white-space:nowrap">${r.po_number ? esc(r.po_number) : "—"}
            ${r.match_strategy && r.match_strategy !== "none"
              ? `<div style="color:var(--faint);font-size:10.5px">${esc(r.match_strategy.replace("inferred_", "inf. "))}</div>`
              : ""}</td>
        <td><span class="rulestrip">${strip}</span></td>
        <td><span class="vchip ${esc(r.decision || "")}">${esc(LABEL[r.decision] || r.status)}</span></td>
        <td><div class="microbars" title="extraction ${ec}% / match ${mc}%">
              <i><b style="width:${ec}%"></b></i><i><b style="width:${mc}%"></b></i></div></td>
        <td class="num">${((r.duration_ms || 0) / 1000).toFixed(1)}s</td>
      </tr>`;
    })
    .join("");
}

async function loadPos() {
  const rows = await (await fetch("/api/pos")).json();
  $("#pos").innerHTML = rows
    .map((p) => {
      const remaining = (p.qty_ordered - p.qty_invoiced_to_date) * p.unit_price;
      const consumed = p.qty_invoiced_to_date > 0;
      return `<tr class="${p.po_status !== "open" ? "muted" : ""}">
        <td style="font-family:var(--mono);font-size:11.5px">${esc(p.po_number)}</td>
        <td>${esc(p.vendor_name)}</td>
        <td class="num">${p.line_no}</td>
        <td>${esc(p.description)}</td>
        <td class="num">${p.qty_ordered}</td>
        <td class="num">${p.qty_received}</td>
        <td class="num" style="${consumed ? "font-weight:600" : ""}">${p.qty_invoiced_to_date}</td>
        <td class="num">${money(p.unit_price)}</td>
        <td class="num">${money(remaining)}</td>
        <td>${esc(p.po_status)}</td>
      </tr>`;
    })
    .join("");
}

function refresh() {
  loadKpis();
  loadRuns();
  loadPos();
}

$("#q").addEventListener("input", () => loadRuns());
$("#fdecision").addEventListener("change", () => loadRuns());
$("#clear").addEventListener("click", () => {
  $("#q").value = "";
  $("#fdecision").value = "";
  loadRuns();
});
$("#reset").addEventListener("click", async () => {
  if (!confirm("Clear every run and restore the PO master to its seeded state?")) return;
  await fetch("/api/demo/reset", { method: "POST" });
  toast("Demo data reset. Purchase orders are back to their opening balances.");
  refresh();
});

refresh();
