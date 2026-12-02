"""Paths and the editable rule configuration."""
from __future__ import annotations

import json
import os
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DATA_DIR = os.path.join(ROOT, "data")
SAMPLES_DIR = os.path.join(ROOT, "samples")
STORAGE_DIR = os.environ.get("STORAGE_DIR", os.path.join(ROOT, "storage"))
INBOX_DIR = os.environ.get("INBOX_DIR", os.path.join(ROOT, "inbox"))
WEB_DIR = os.path.join(ROOT, "web")
CONFIG_PATH = os.path.join(ROOT, "config", "rules.json")
DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(STORAGE_DIR, "ledgerlens.db"))

for _d in (STORAGE_DIR, INBOX_DIR, os.path.join(STORAGE_DIR, "invoices")):
    os.makedirs(_d, exist_ok=True)

_lock = threading.Lock()

DEFAULTS = {
    "global_tolerance_pct": 2.0,
    "absolute_tolerance_floor": 500.0,
    "auto_approve_ceiling": 100000.0,
    "extraction_confidence_threshold": 0.70,
    "match_confidence_threshold": 0.80,
    "vendor_fuzzy_threshold": 92,
    "line_fuzzy_threshold": 80,
    "ocr_confidence_floor": 70.0,
    "near_duplicate_amount_pct": 0.5,
    "near_duplicate_date_days": 7,
}


def load_rules() -> dict:
    with _lock:
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
                cfg = json.load(fh)
        except (OSError, ValueError):
            cfg = {}
    merged = dict(DEFAULTS)
    merged.update({k: v for k, v in cfg.items() if k in DEFAULTS})
    return merged


def save_rules(cfg: dict) -> dict:
    merged = load_rules()
    for key, value in cfg.items():
        if key in DEFAULTS:
            merged[key] = float(value) if isinstance(value, (int, float, str)) else value
    with _lock:
        with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
            json.dump(merged, fh, indent=2)
    return merged


# Which extraction backend to use. "heuristic" needs no API key and is the
# default so the process runs on a clean machine. "claude" is used when
# ANTHROPIC_API_KEY is present and EXTRACTION_BACKEND is not forced.
def extraction_backend() -> str:
    forced = os.environ.get("EXTRACTION_BACKEND", "").strip().lower()
    if forced in ("heuristic", "claude"):
        return forced
    return "claude" if os.environ.get("ANTHROPIC_API_KEY") else "heuristic"
