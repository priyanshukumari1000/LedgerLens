"""FastAPI application: upload, SSE stage stream, dashboard API, rules editor."""
from __future__ import annotations

import json
import os
import queue
import shutil
import threading
import time
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException, Request, UploadFile, File
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               StreamingResponse)
from fastapi.staticfiles import StaticFiles

from . import db
from .config import (INBOX_DIR, SAMPLES_DIR, STORAGE_DIR, WEB_DIR,
                     extraction_backend, load_rules, save_rules)
from .pipeline import RunContext, run_pipeline
from .rules import VERDICTS, utcnow

app = FastAPI(title="LedgerLens", version="1.0")

_streams: dict[str, queue.Queue] = {}
_streams_lock = threading.Lock()
INVOICE_DIR = os.path.join(STORAGE_DIR, "invoices")


@app.on_event("startup")
def _startup():
    db.init(reset=False)
    threading.Thread(target=_watch_inbox, daemon=True).start()


# ---------------------------------------------------------------------------
# run execution
# ---------------------------------------------------------------------------
def _emit_factory(run_id: str):
    def emit(event: dict):
        with _streams_lock:
            q = _streams.get(run_id)
        if q is not None:
            q.put(event)
    return emit


def _start_run(stored_path: str, filename: str, source: str) -> str:
    run_id = "run_" + uuid.uuid4().hex[:8]
    with _streams_lock:
        _streams[run_id] = queue.Queue()

    ctx = RunContext(run_id=run_id, path=stored_path, filename=filename,
                     source=source, cfg=load_rules())

    def worker():
        try:
            run_pipeline(ctx, _emit_factory(run_id))
        except Exception as exc:  # never leave the client hanging
            _emit_factory(run_id)({"event": "run_completed", "run_id": run_id,
                                   "status": "failed", "summary": str(exc)})
        finally:
            _emit_factory(run_id)({"event": "__close__"})

    threading.Thread(target=worker, daemon=True).start()
    return run_id


def _store_upload(src_path: str, filename: str, run_suffix: str) -> str:
    os.makedirs(INVOICE_DIR, exist_ok=True)
    dest = os.path.join(INVOICE_DIR, f"{run_suffix}_{filename}")
    shutil.copyfile(src_path, dest)
    return dest


@app.post("/api/runs")
async def create_run(file: UploadFile = File(...)):
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF invoices are accepted")
    data = await file.read()
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(400, "File exceeds the 20 MB limit")
    os.makedirs(INVOICE_DIR, exist_ok=True)
    tmp_name = f"{uuid.uuid4().hex[:8]}_{os.path.basename(file.filename)}"
    dest = os.path.join(INVOICE_DIR, tmp_name)
    with open(dest, "wb") as fh:
        fh.write(data)
    run_id = _start_run(dest, os.path.basename(file.filename), "upload")
    return {"run_id": run_id}


@app.post("/api/samples/{name}")
def run_sample(name: str):
    safe = os.path.basename(name)
    src = os.path.join(SAMPLES_DIR, safe)
    if not os.path.exists(src):
        raise HTTPException(404, f"Sample {safe} not found. Run tools/generate_invoices.py first.")
    dest = _store_upload(src, safe, uuid.uuid4().hex[:8])
    run_id = _start_run(dest, safe, "sample")
    return {"run_id": run_id}


@app.get("/api/samples")
def list_samples():
    if not os.path.isdir(SAMPLES_DIR):
        return []
    out = []
    labels = {
        "INV-A-clean.pdf": ("Clean invoice", "happy path"),
        "INV-B-bundled.pdf": ("Bundled lines", "happy path"),
        "INV-C-scanned.pdf": ("Scanned image", "edge case 1"),
        "INV-D-partial.pdf": ("Rest of the PO", "edge case 2"),
        "INV-E-duplicate.pdf": ("Re-sent invoice", "edge case 3"),
        "INV-F-missing.pdf": ("Fields missing", "edge case 4"),
        "INV-G-overtol.pdf": ("Over tolerance", "spare"),
        "INV-H-newvendor.pdf": ("Unknown vendor", "spare"),
    }
    for f in sorted(os.listdir(SAMPLES_DIR)):
        if f.lower().endswith(".pdf"):
            label, kind = labels.get(f, (f, ""))
            out.append({"file": f, "label": label, "kind": kind})
    return out


# ---------------------------------------------------------------------------
# SSE
# ---------------------------------------------------------------------------
def _replay_from_db(run_id: str):
    run = db.one("SELECT * FROM runs WHERE id = ?", (run_id,))
    if not run:
        return
    for st in db.query("SELECT * FROM stages WHERE run_id = ? ORDER BY seq", (run_id,)):
        yield {"event": "stage_completed", "run_id": run_id, "seq": st["seq"],
               "name": st["name"], "label": st["label"], "status": st["status"],
               "duration_ms": st["duration_ms"], "summary": st["summary"],
               "payload": json.loads(st["payload_json"] or "{}")}
    dec = db.one("SELECT * FROM decisions WHERE run_id = ?", (run_id,))
    yield {"event": "run_completed", "run_id": run_id, "status": run["status"],
           "decision": run["decision"],
           "verdict_label": VERDICTS.get(run["decision"] or "", ""),
           "reason_chain": json.loads(dec["reason_chain_json"]) if dec else [],
           "memo_md": dec["memo_md"] if dec else None,
           "notification": json.loads(dec["notification_json"] or "null") if dec else None,
           "extraction_confidence": run["extraction_confidence"],
           "match_confidence": run["match_confidence"],
           "duration_ms": run["duration_ms"]}


@app.get("/api/runs/{run_id}/stream")
def stream(run_id: str):
    def gen():
        with _streams_lock:
            q = _streams.get(run_id)
        if q is None:
            for ev in _replay_from_db(run_id):
                yield f"data: {json.dumps(ev, default=str)}\n\n"
            return
        last = time.time()
        while True:
            try:
                ev = q.get(timeout=1.0)
            except queue.Empty:
                if time.time() - last > 180:
                    break
                yield ": keep-alive\n\n"
                continue
            last = time.time()
            if ev.get("event") == "__close__":
                with _streams_lock:
                    _streams.pop(run_id, None)
                break
            yield f"data: {json.dumps(ev, default=str)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------------------
# reads
# ---------------------------------------------------------------------------
@app.get("/api/runs")
def list_runs(limit: int = 200, decision: str | None = None,
              vendor: str | None = None, q: str | None = None):
    sql = "SELECT * FROM runs WHERE 1=1"
    params: list[Any] = []
    if decision:
        sql += " AND decision = ?"
        params.append(decision)
    if vendor:
        sql += " AND vendor_name = ?"
        params.append(vendor)
    if q:
        sql += " AND (invoice_number LIKE ? OR vendor_name LIKE ? OR filename LIKE ?)"
        params += [f"%{q}%"] * 3
    sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
    params.append(limit)
    runs = db.query(sql, params)

    codes = ["R1", "R2", "R3", "R4", "R5", "R6", "R7"]
    for r in runs:
        rr = db.query("SELECT rule_code, result FROM rule_results WHERE run_id = ?", (r["id"],))
        lookup = {x["rule_code"]: x["result"] for x in rr}
        r["rules"] = [{"code": c, "result": lookup.get(c, "skip")} for c in codes]
    return runs


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    run = db.one("SELECT * FROM runs WHERE id = ?", (run_id,))
    if not run:
        raise HTTPException(404, "run not found")
    run["stages"] = [
        {**s, "payload": json.loads(s["payload_json"] or "{}")}
        for s in db.query("SELECT * FROM stages WHERE run_id = ? ORDER BY seq", (run_id,))
    ]
    run["rule_results"] = db.query(
        "SELECT * FROM rule_results WHERE run_id = ?", (run_id,))
    run["extractions"] = db.query(
        "SELECT * FROM extractions WHERE run_id = ?", (run_id,))
    dec = db.one("SELECT * FROM decisions WHERE run_id = ?", (run_id,))
    if dec:
        dec["reason_chain"] = json.loads(dec["reason_chain_json"] or "[]")
        dec["notification"] = json.loads(dec["notification_json"] or "null")
    run["decision_record"] = dec
    run["audit"] = db.query("SELECT * FROM audit WHERE run_id = ? ORDER BY id", (run_id,))
    return run


@app.get("/api/runs/{run_id}/export")
def export_run(run_id: str):
    run = get_run(run_id)
    dec = run.get("decision_record") or {}
    rules = [{"code": r["rule_code"], "title": r["title"], "result": r["result"],
              "reason": r["reason"], "observed": r["observed"],
              "threshold": r["threshold"]} for r in run["rule_results"]]
    match_stage = next((s for s in run["stages"] if s["name"] == "match_po"), None)
    mp = (match_stage or {}).get("payload", {})
    payload = {
        "run_id": run["id"],
        "decided_at": dec.get("decided_at"),
        "verdict": run["decision"],
        "note": None,
        "invoice": {
            "number": run["invoice_number"],
            "date": run["invoice_date"],
            "vendor": {"id": run["vendor_id"], "name": run["vendor_name"]},
            "currency": run["currency"],
            "total": run["total_amount"],
        },
        "match": {"po_number": run["po_number"], "strategy": run["match_strategy"],
                  "expected_amount": mp.get("expected_amount")},
        "rules": rules,
        "confidence": {"extraction": run["extraction_confidence"],
                       "match": run["match_confidence"]},
        "next_action": dec.get("next_action"),
        "memo": dec.get("memo_md"),
    }
    return JSONResponse(
        payload,
        headers={"Content-Disposition": f'attachment; filename="{run_id}-decision.json"'})


@app.get("/api/runs/{run_id}/document")
def get_document(run_id: str):
    run = db.one("SELECT filename FROM runs WHERE id = ?", (run_id,))
    if not run:
        raise HTTPException(404, "run not found")
    for f in os.listdir(INVOICE_DIR):
        if f.endswith(run["filename"]):
            return FileResponse(os.path.join(INVOICE_DIR, f), media_type="application/pdf")
    raise HTTPException(404, "document not found")


@app.post("/api/runs/{run_id}/override")
async def override(run_id: str, request: Request):
    body = await request.json()
    verdict = body.get("verdict")
    note = (body.get("note") or "").strip()
    if verdict not in VERDICTS:
        raise HTTPException(400, "unknown verdict")
    if not note:
        raise HTTPException(400, "an override must carry a reason")
    db.execute(
        "UPDATE decisions SET overridden_by = ?, override_note = ?, override_verdict = ? "
        "WHERE run_id = ?", (body.get("by") or "reviewer", note, verdict, run_id))
    db.audit(run_id, "human_override",
             {"verdict": verdict, "note": note, "by": body.get("by") or "reviewer"})
    return {"ok": True, "verdict": verdict}


@app.get("/api/stats")
def stats():
    rows = db.query("SELECT decision, total_amount, duration_ms, created_at FROM runs "
                    "WHERE status = 'completed'")
    counts = {k: 0 for k in VERDICTS}
    value_auto = 0.0
    durations = []
    for r in rows:
        if r["decision"] in counts:
            counts[r["decision"]] += 1
        if r["decision"] in ("auto_approve",) and r["total_amount"]:
            try:
                value_auto += float(r["total_amount"])
            except ValueError:
                pass
        if r["duration_ms"]:
            durations.append(r["duration_ms"])
    durations.sort()
    median = durations[len(durations) // 2] / 1000.0 if durations else 0.0
    total = len(rows) or 1
    return {
        "total_runs": len(rows),
        "counts": counts,
        "automation_rate": round(100.0 * counts["auto_approve"] / total, 1),
        "value_auto_approved": round(value_auto, 2),
        "median_seconds": round(median, 1),
        "backend": extraction_backend(),
    }


@app.get("/api/pos")
def list_pos():
    return db.query("SELECT * FROM po_lines ORDER BY po_number, line_no")


@app.get("/api/rules")
def get_rules():
    return load_rules()


@app.put("/api/rules")
async def put_rules(request: Request):
    return save_rules(await request.json())


@app.post("/api/demo/reset")
def demo_reset():
    db.init(reset=True)
    for f in os.listdir(INVOICE_DIR):
        try:
            os.remove(os.path.join(INVOICE_DIR, f))
        except OSError:
            pass
    return {"ok": True, "at": utcnow()}


# ---------------------------------------------------------------------------
# inbox watcher: stands in for an email connector
# ---------------------------------------------------------------------------
def _watch_inbox():
    seen: set[str] = set()
    while True:
        try:
            for f in sorted(os.listdir(INBOX_DIR)):
                if not f.lower().endswith(".pdf") or f in seen:
                    continue
                seen.add(f)
                src = os.path.join(INBOX_DIR, f)
                dest = _store_upload(src, f, uuid.uuid4().hex[:8])
                _start_run(dest, f, "inbox")
                try:
                    os.remove(src)
                except OSError:
                    pass
        except Exception:
            pass
        time.sleep(5)


# ---------------------------------------------------------------------------
# web
# ---------------------------------------------------------------------------
app.mount("/static", StaticFiles(directory=os.path.join(WEB_DIR, "static")), name="static")


def _page(name: str) -> HTMLResponse:
    with open(os.path.join(WEB_DIR, name), encoding="utf-8") as fh:
        return HTMLResponse(fh.read())


@app.get("/favicon.ico")
def favicon():
    # a one-pixel transparent gif, purely so the browser stops asking
    import base64
    from fastapi.responses import Response
    gif = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
    return Response(gif, media_type="image/gif")


@app.get("/", response_class=HTMLResponse)
def index():
    return _page("index.html")


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard():
    return _page("dashboard.html")


@app.get("/rules", response_class=HTMLResponse)
def rules_page():
    return _page("rules.html")
