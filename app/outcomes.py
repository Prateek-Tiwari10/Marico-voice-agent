"""Writes everything a call produces as JSON files under outputs/, one folder per type.

Files are the system of record for the prototype: easy to open, diff and hand to the
team. Each record has a unique ID so a retried write never creates a duplicate.
"""

import json
import logging
import uuid
from datetime import datetime
from pathlib import Path

from app import config

logger = logging.getLogger(__name__)

KINDS = ("orders", "callbacks", "tickets", "samples", "do_not_call", "insights", "calls")
ID_FIELDS = {
    "orders": "order_id", "callbacks": "callback_id", "tickets": "ticket_id", "samples": "sample_id",
    "do_not_call": "request_id", "insights": "insight_id", "calls": "call_id",
}
ID_PREFIXES = {
    "orders": "ORD", "callbacks": "CB", "tickets": "TKT", "samples": "SMP", "do_not_call": "DNC", "insights": "INS", "calls": "CALL",
}


def new_id(kind: str) -> str:
    return f"{ID_PREFIXES[kind]}-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6].upper()}"


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _folder(kind: str) -> Path:
    if kind not in KINDS:
        raise ValueError(f"Unknown outcome type: {kind}")
    return Path(config.OUTPUT_DIR) / kind


def save(kind: str, record: dict) -> dict:
    """Writes one record; an existing file with the same ID is overwritten, never duplicated."""
    id_field = ID_FIELDS[kind]
    if not record.get(id_field):
        record[id_field] = new_id(kind)
    record.setdefault("created_at", now_iso())
    folder = _folder(kind)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{record[id_field]}.json"
    # Written to a temporary file first so a reader never sees half a record.
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)
    logger.info("Saved %s %s", kind, record[id_field])
    return record


def load(kind: str, record_id: str) -> dict | None:
    path = _folder(kind) / f"{record_id}.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def list_outcomes(kind: str, retailer_id: str | None = None) -> list[dict]:
    """Returns records of one type, newest first, optionally for one retailer."""
    folder = _folder(kind)
    if not folder.is_dir():
        return []
    records = []
    for path in folder.glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Skipping unreadable outcome file %s", path)
            continue
        if retailer_id is None or record.get("retailer_id") == retailer_id:
            records.append(record)
    return sorted(records, key=lambda r: r.get("created_at", ""), reverse=True)


def all_outcomes() -> dict[str, list[dict]]:
    return {kind: list_outcomes(kind) for kind in KINDS}


def summary() -> dict:
    """Counts for the dashboard tiles."""
    outcomes = all_outcomes()
    orders = [o for o in outcomes["orders"] if o.get("status") == "confirmed"]
    tickets = outcomes["tickets"]
    return {
        "calls_done": len(outcomes["calls"]),
        "orders": len(orders),
        "order_value": sum(o.get("order_value", 0) for o in orders),
        "callbacks": sum(1 for c in outcomes["callbacks"] if c.get("status") == "pending"),
        "escalations": sum(1 for t in tickets if t.get("kind") != "complaint"),
        "complaints": sum(1 for t in tickets if t.get("kind") == "complaint"),
        "samples": len(outcomes["samples"]),
        "do_not_call": len(outcomes["do_not_call"]),
        "insights": len(outcomes["insights"]),
        "needs_review": sum(1 for c in outcomes["calls"] if c.get("review_needed")),
    }
