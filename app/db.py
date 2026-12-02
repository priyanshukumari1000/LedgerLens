"""SQLite persistence. Stdlib only, one file, inspectable live during a demo."""
from __future__ import annotations

import csv
import json
import os
import sqlite3
import threading
from typing import Any, Iterable

from .config import DATA_DIR, DB_PATH

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    filename TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    page_count INTEGER,
    doc_type TEXT,
    status TEXT NOT NULL,
    decision TEXT,
    extraction_confidence REAL,
    match_confidence REAL,
    duration_ms INTEGER,
    invoice_number TEXT,
    invoice_date TEXT,
    vendor_id TEXT,
    vendor_name TEXT,
    po_number TEXT,
    match_strategy TEXT,
    currency TEXT,
    total_amount TEXT
);

CREATE TABLE IF NOT EXISTS stages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    name TEXT NOT NULL,
    label TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    duration_ms INTEGER,
    summary TEXT,
    payload_json TEXT
);

CREATE TABLE IF NOT EXISTS extractions (
    run_id TEXT NOT NULL,
    field TEXT NOT NULL,
    raw_value TEXT,
    normalised_value TEXT,
    confidence REAL,
    source_quote TEXT,
    verified INTEGER
);

CREATE TABLE IF NOT EXISTS matches (
    run_id TEXT NOT NULL,
    po_number TEXT,
    strategy TEXT,
    expected_amount TEXT,
    invoice_line_no INTEGER,
    po_line_no INTEGER,
    similarity REAL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS rule_results (
    run_id TEXT NOT NULL,
    rule_code TEXT NOT NULL,
    title TEXT,
    result TEXT NOT NULL,
    reason TEXT,
    observed TEXT,
    threshold TEXT
);

CREATE TABLE IF NOT EXISTS decisions (
    run_id TEXT PRIMARY KEY,
    verdict TEXT NOT NULL,
    memo_md TEXT,
    reason_chain_json TEXT,
    next_action TEXT,
    notification_json TEXT,
    decided_at TEXT,
    overridden_by TEXT,
    override_note TEXT,
    override_verdict TEXT
);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    at TEXT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS vendors (
    vendor_id TEXT PRIMARY KEY,
    legal_name TEXT,
    aliases TEXT,
    tax_id TEXT,
    is_approved INTEGER,
    payment_terms TEXT,
    tolerance_pct_override REAL,
    default_currency TEXT,
    buyer_email TEXT
);

CREATE TABLE IF NOT EXISTS po_lines (
    po_number TEXT NOT NULL,
    vendor_id TEXT,
    vendor_name TEXT,
    line_no INTEGER,
    description TEXT,
    qty_ordered REAL,
    uom TEXT,
    unit_price REAL,
    line_total REAL,
    currency TEXT,
    qty_received REAL,
    qty_invoiced_to_date REAL,
    amount_invoiced_to_date REAL,
    tax_rate_pct REAL,
    po_status TEXT,
    buyer_email TEXT,
    PRIMARY KEY (po_number, line_no)
);

CREATE INDEX IF NOT EXISTS idx_stages_run ON stages(run_id, seq);
CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at DESC);
"""


def connect() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _local.conn = conn
    return conn


def query(sql: str, params: Iterable = ()) -> list[dict]:
    cur = connect().execute(sql, tuple(params))
    return [dict(r) for r in cur.fetchall()]


def one(sql: str, params: Iterable = ()) -> dict | None:
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: Iterable = ()) -> None:
    conn = connect()
    conn.execute(sql, tuple(params))
    conn.commit()


def executemany(sql: str, rows: Iterable[Iterable]) -> None:
    conn = connect()
    conn.executemany(sql, [tuple(r) for r in rows])
    conn.commit()


def audit(run_id: str, event: str, detail: Any = None) -> None:
    from datetime import datetime, timezone
    execute(
        "INSERT INTO audit (run_id, at, event, detail) VALUES (?,?,?,?)",
        (run_id, datetime.now(timezone.utc).isoformat(timespec="seconds"), event,
         json.dumps(detail, default=str) if detail is not None else None),
    )


def _truthy(v: str) -> int:
    return 1 if str(v).strip().lower() in ("1", "true", "yes", "y") else 0


def seed_masters(force: bool = False) -> None:
    """Load vendors and PO lines from CSV. Resets mutable PO state."""
    conn = connect()
    if force:
        conn.execute("DELETE FROM vendors")
        conn.execute("DELETE FROM po_lines")
    existing = conn.execute("SELECT COUNT(*) AS n FROM vendors").fetchone()["n"]
    if existing and not force:
        return

    with open(os.path.join(DATA_DIR, "vendors.csv"), newline="", encoding="utf-8") as fh:
        rows = []
        for r in csv.DictReader(fh):
            rows.append((
                r["vendor_id"], r["legal_name"], r["aliases"], r["tax_id"],
                _truthy(r["is_approved"]), r["payment_terms"],
                float(r["tolerance_pct_override"]) if r["tolerance_pct_override"] else None,
                r["default_currency"], r["buyer_email"],
            ))
        conn.executemany(
            "INSERT OR REPLACE INTO vendors VALUES (?,?,?,?,?,?,?,?,?)", rows)

    with open(os.path.join(DATA_DIR, "po_master.csv"), newline="", encoding="utf-8") as fh:
        rows = []
        for r in csv.DictReader(fh):
            rows.append((
                r["po_number"], r["vendor_id"], r["vendor_name"], int(r["line_no"]),
                r["description"], float(r["qty_ordered"]), r["uom"],
                float(r["unit_price"]), float(r["line_total"]), r["currency"],
                float(r["qty_received"]), float(r["qty_invoiced_to_date"]),
                float(r["amount_invoiced_to_date"]), float(r["tax_rate_pct"]),
                r["po_status"], r["buyer_email"],
            ))
        conn.executemany(
            "INSERT OR REPLACE INTO po_lines VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()


def init(reset: bool = False) -> None:
    conn = connect()
    conn.executescript(SCHEMA)
    conn.commit()
    if reset:
        for t in ("runs", "stages", "extractions", "matches",
                  "rule_results", "decisions", "audit"):
            conn.execute(f"DELETE FROM {t}")
        conn.commit()
    seed_masters(force=reset)
