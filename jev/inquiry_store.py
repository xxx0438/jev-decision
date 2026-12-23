"""InquiryOS inquiry store inside Jev: SQLite database, import, listing, search and filters.

Pure standard library (``sqlite3``), so it runs without third-party packages.

- ``inquiries`` keeps the imported record and the original input payload unchanged.
- ``classifications`` is append-only: every Jev run (``inquiry_triage`` and
  ``inquiry_classification``) is stored with the full original output envelope, the
  backend, and whether probabilities were available. Re-running adds a new version.
- Nothing here connects to email or HubSpot.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .backends.heuristic import _flatten_text, _normalize_inquiry_payload
from .batch import load_batch_records_with_locations
from .engine import JevEngine
from .validation import JevValidationError, validate_input

DEFAULT_DB_PATH = os.environ.get("JEV_DB_PATH", "data/inquiryos.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS inquiries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content_hash TEXT NOT NULL UNIQUE,
    source_type TEXT NOT NULL,
    source_name TEXT,
    source_location TEXT,
    is_demo INTEGER NOT NULL DEFAULT 0,
    demo_label TEXT,
    sender TEXT,
    subject TEXT,
    body TEXT,
    company TEXT,
    crm_industry TEXT,
    crm_stage TEXT,
    received_at TEXT,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS classifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inquiry_id INTEGER NOT NULL REFERENCES inquiries(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    is_latest INTEGER NOT NULL DEFAULT 1,
    scenario TEXT NOT NULL,
    backend TEXT NOT NULL,
    mode TEXT NOT NULL,
    model TEXT,
    decision_json TEXT NOT NULL,
    envelope_json TEXT NOT NULL,
    probabilities_available INTEGER NOT NULL DEFAULT 0,
    inquiry_type TEXT,
    customer_type TEXT,
    industry TEXT,
    product_category TEXT,
    buying_stage TEXT,
    purchase_intent_score INTEGER,
    urgency_score INTEGER,
    is_spam INTEGER,
    triage_inquiry_type TEXT,
    triage_next_branch TEXT,
    triage_priority TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (inquiry_id, scenario, version)
);
CREATE INDEX IF NOT EXISTS idx_classifications_latest
    ON classifications (inquiry_id, scenario, is_latest);
"""

FILTER_FIELDS = (
    "inquiry_type",
    "customer_type",
    "industry",
    "product_category",
    "buying_stage",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    path = Path(db_path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    return conn


def _content_hash(payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def classify_and_store(
    conn: sqlite3.Connection, inquiry_id: int, engine: JevEngine
) -> Dict[str, Any]:
    row = conn.execute("SELECT payload_json FROM inquiries WHERE id = ?", (inquiry_id,)).fetchone()
    if row is None:
        raise KeyError(f"inquiry {inquiry_id} not found")
    payload = json.loads(row["payload_json"])
    stored: Dict[str, Any] = {}
    for scenario in ("inquiry_triage", "inquiry_classification"):
        envelope = engine.decide(scenario, payload)
        decision = envelope["decision"]
        prev = conn.execute(
            "SELECT MAX(version) AS v FROM classifications WHERE inquiry_id = ? AND scenario = ?",
            (inquiry_id, scenario),
        ).fetchone()["v"]
        version = (prev or 0) + 1
        conn.execute(
            "UPDATE classifications SET is_latest = 0 WHERE inquiry_id = ? AND scenario = ?",
            (inquiry_id, scenario),
        )
        is_cls = scenario == "inquiry_classification"
        conn.execute(
            """INSERT INTO classifications (
                inquiry_id, version, is_latest, scenario, backend, mode, model,
                decision_json, envelope_json, probabilities_available,
                inquiry_type, customer_type, industry, product_category, buying_stage,
                purchase_intent_score, urgency_score, is_spam,
                triage_inquiry_type, triage_next_branch, triage_priority, created_at
            ) VALUES (?,?,1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                inquiry_id,
                version,
                scenario,
                envelope["engine"]["backend"],
                envelope["engine"]["mode"],
                envelope["engine"]["model"],
                json.dumps(decision, ensure_ascii=False),
                json.dumps(envelope, ensure_ascii=False),
                1 if decision.get("probabilities_available") else 0,
                decision.get("inquiry_type") if is_cls else None,
                decision.get("customer_type"),
                decision.get("industry"),
                decision.get("product_category"),
                decision.get("buying_stage"),
                decision.get("purchase_intent_score"),
                decision.get("urgency_score"),
                (1 if decision.get("is_spam") else 0) if is_cls else None,
                decision.get("triage_inquiry_type") if is_cls else decision.get("inquiry_type"),
                decision.get("triage_next_branch") if is_cls else decision.get("next_branch"),
                decision.get("triage_priority") if is_cls else decision.get("priority"),
                _now(),
            ),
        )
        stored[scenario] = envelope
    return stored


def import_records(
    conn: sqlite3.Connection,
    records: List[Tuple[Dict[str, Any], str]],
    *,
    source_type: str,
    source_name: Optional[str] = None,
    is_demo: bool = False,
    demo_label: Optional[str] = None,
    backend: str = "heuristic",
) -> Dict[str, Any]:
    """Import (payload, location) records, skipping duplicates and reporting invalid rows."""
    engine = JevEngine(backend=backend)
    imported = 0
    duplicates = 0
    invalid: List[Dict[str, str]] = []
    ids: List[int] = []
    for payload, location in records:
        try:
            validate_input("inquiry_classification", payload)
        except JevValidationError as exc:
            invalid.append({"location": location, "message": str(exc)})
            continue
        digest = _content_hash(payload)
        if conn.execute("SELECT 1 FROM inquiries WHERE content_hash = ?", (digest,)).fetchone():
            duplicates += 1
            continue
        email, crm = _normalize_inquiry_payload(payload)
        cur = conn.execute(
            """INSERT INTO inquiries (
                content_hash, source_type, source_name, source_location, is_demo, demo_label,
                sender, subject, body, company, crm_industry, crm_stage, received_at,
                payload_json, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                digest,
                source_type,
                source_name,
                location,
                1 if (is_demo or payload.get("example") is True) else 0,
                (demo_label or payload.get("note")) if (is_demo or payload.get("example") is True) else None,
                _flatten_text(email.get("sender", "")) or None,
                _flatten_text(email.get("subject", "")) or None,
                _flatten_text(email.get("body", "")) or None,
                _flatten_text(crm.get("company", "")) or None,
                _flatten_text(crm.get("industry", "")) or None,
                _flatten_text(crm.get("stage", "")) or None,
                _flatten_text(email.get("received_at", "")) or None,
                json.dumps(payload, ensure_ascii=False),
                _now(),
            ),
        )
        inquiry_id = int(cur.lastrowid)
        classify_and_store(conn, inquiry_id, engine)
        ids.append(inquiry_id)
        imported += 1
    conn.commit()
    return {
        "imported": imported,
        "duplicates_skipped": duplicates,
        "invalid": invalid,
        "ids": ids,
    }


def import_file(
    conn: sqlite3.Connection,
    input_path: str | Path,
    *,
    is_demo: bool = False,
    demo_label: Optional[str] = None,
    backend: str = "heuristic",
) -> Dict[str, Any]:
    path = Path(input_path)
    records = load_batch_records_with_locations(path, scenario="inquiry_classification")
    result = import_records(
        conn,
        [(r.payload, r.location) for r in records],
        source_type=path.suffix.lower().lstrip(".") or "file",
        source_name=path.name,
        is_demo=is_demo,
        demo_label=demo_label,
        backend=backend,
    )
    result["records_in_file"] = len(records)
    return result


_LIST_SELECT = """
SELECT i.id, i.is_demo, i.demo_label, i.subject, i.sender, i.company, i.received_at, i.source_type,
       c.inquiry_type, c.customer_type, c.industry, c.product_category, c.buying_stage,
       c.purchase_intent_score, c.urgency_score, c.is_spam, c.probabilities_available,
       c.triage_inquiry_type, c.triage_next_branch, c.triage_priority, c.backend, c.version
FROM inquiries i
LEFT JOIN classifications c
  ON c.inquiry_id = i.id AND c.scenario = 'inquiry_classification' AND c.is_latest = 1
"""


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_inquiries(
    conn: sqlite3.Connection,
    *,
    q: Optional[str] = None,
    filters: Optional[Dict[str, str]] = None,
    is_spam: Optional[bool] = None,
    is_demo: Optional[bool] = None,
    min_intent: Optional[int] = None,
    min_urgency: Optional[int] = None,
    sort: str = "id",
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    where: List[str] = []
    params: List[Any] = []
    if q and q.strip():
        like = f"%{_escape_like(q.strip())}%"
        where.append(
            "(i.subject LIKE ? ESCAPE '\\' OR i.body LIKE ? ESCAPE '\\' OR i.company LIKE ? ESCAPE '\\' "
            "OR i.sender LIKE ? ESCAPE '\\' OR i.payload_json LIKE ? ESCAPE '\\')"
        )
        params.extend([like] * 5)
    for field, value in (filters or {}).items():
        if field not in FILTER_FIELDS:
            raise ValueError(f"Unknown filter '{field}'. Allowed: {', '.join(FILTER_FIELDS)}")
        if value:
            where.append(f"c.{field} = ?")
            params.append(value)
    if is_spam is not None:
        where.append("c.is_spam = ?")
        params.append(1 if is_spam else 0)
    if is_demo is not None:
        where.append("i.is_demo = ?")
        params.append(1 if is_demo else 0)
    if min_intent is not None:
        where.append("c.purchase_intent_score >= ?")
        params.append(int(min_intent))
    if min_urgency is not None:
        where.append("c.urgency_score >= ?")
        params.append(int(min_urgency))
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    order = {
        "id": "i.id ASC",
        "newest": "i.id DESC",
        "intent": "c.purchase_intent_score DESC, i.id ASC",
        "urgency": "c.urgency_score DESC, i.id ASC",
    }.get(sort)
    if order is None:
        raise ValueError("Unknown sort. Use id, newest, intent, or urgency.")
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    total = conn.execute(
        "SELECT COUNT(*) AS n FROM inquiries i LEFT JOIN classifications c "
        "ON c.inquiry_id = i.id AND c.scenario = 'inquiry_classification' AND c.is_latest = 1" + where_sql,
        params,
    ).fetchone()["n"]
    rows = conn.execute(
        _LIST_SELECT + where_sql + f" ORDER BY {order} LIMIT ? OFFSET ?", params + [limit, offset]
    ).fetchall()
    return {"total": total, "limit": limit, "offset": offset, "items": [dict(r) for r in rows]}


def get_inquiry(conn: sqlite3.Connection, inquiry_id: int) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT * FROM inquiries WHERE id = ?", (inquiry_id,)).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["is_demo"] = bool(item["is_demo"])
    item["payload"] = json.loads(item.pop("payload_json"))
    history = conn.execute(
        "SELECT scenario, version, is_latest, envelope_json FROM classifications "
        "WHERE inquiry_id = ? ORDER BY scenario, version",
        (inquiry_id,),
    ).fetchall()
    item["classifications"] = [
        {
            "scenario": h["scenario"],
            "version": h["version"],
            "is_latest": bool(h["is_latest"]),
            "original_output": json.loads(h["envelope_json"]),
        }
        for h in history
    ]
    return item


def summary(conn: sqlite3.Connection) -> Dict[str, Any]:
    total = conn.execute("SELECT COUNT(*) AS n FROM inquiries").fetchone()["n"]
    demo = conn.execute("SELECT COUNT(*) AS n FROM inquiries WHERE is_demo = 1").fetchone()["n"]
    by_type = {
        r["inquiry_type"]: r["n"]
        for r in conn.execute(
            "SELECT inquiry_type, COUNT(*) AS n FROM classifications "
            "WHERE scenario = 'inquiry_classification' AND is_latest = 1 GROUP BY inquiry_type ORDER BY n DESC"
        )
    }
    return {"total": total, "demo": demo, "by_inquiry_type": by_type}
