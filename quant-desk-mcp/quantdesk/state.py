"""Desk state in SQLite: kill switch, tickets, approvals, equity marks.

The MCP server and the operator CLI are separate processes. They share this
file, so a human can halt, resume or approve while the agent is running.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS control (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS marks (day TEXT PRIMARY KEY, sod_equity REAL);
CREATE TABLE IF NOT EXISTS tickets (
    id TEXT PRIMARY KEY, created REAL, expires REAL, status TEXT,
    order_json TEXT, preview_json TEXT, decided_by TEXT, broker_order_id TEXT
);
CREATE TABLE IF NOT EXISTS sent (ts REAL, symbol TEXT, side TEXT, qty REAL);
"""

# previewed -> submitted
# previewed -> pending_approval -> approved -> submitted
#                               -> rejected
# any open state -> expired
OPEN = ("previewed", "pending_approval", "approved")


class DeskState:
    def __init__(self, state_dir: str | Path, clock=time.time):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self.db = sqlite3.connect(self.dir / "desk.db", timeout=10, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    # control -----------------------------------------------------------
    def get(self, key: str, default: str | None = None) -> str | None:
        row = self.db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()
        return default if row is None else row[0]

    def put(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO control VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def halted(self) -> dict[str, Any] | None:
        raw = self.get("halt")
        return json.loads(raw) if raw else None

    def halt(self, reason: str, by: str) -> dict[str, Any]:
        info = {"reason": reason, "by": by, "at": self.clock()}
        self.put("halt", json.dumps(info))
        return info

    def resume(self) -> None:
        self.db.execute("DELETE FROM control WHERE key='halt'")

    # marks -------------------------------------------------------------
    def sod_equity(self, day: str, equity_now: float) -> float:
        self.db.execute("INSERT OR IGNORE INTO marks VALUES (?,?)", (day, equity_now))
        return self.db.execute("SELECT sod_equity FROM marks WHERE day=?", (day,)).fetchone()[0]

    def peak_equity(self, equity_now: float) -> float:
        peak = max(float(self.get("peak", "0") or 0), equity_now)
        self.put("peak", repr(peak))
        return peak

    # tickets -----------------------------------------------------------
    def new_ticket(self, order: dict, preview: dict, status: str, ttl: float) -> str:
        tid = "T" + uuid.uuid4().hex[:8].upper()
        now = self.clock()
        self.db.execute(
            "INSERT INTO tickets VALUES (?,?,?,?,?,?,?,?)",
            (tid, now, now + ttl, status, json.dumps(order), json.dumps(preview, default=str), None, None),
        )
        return tid

    def ticket(self, tid: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
        if row is None:
            return None
        keys = ("id", "created", "expires", "status", "order", "preview", "decided_by", "broker_order_id")
        t = dict(zip(keys, row))
        t["order"], t["preview"] = json.loads(t["order"]), json.loads(t["preview"])
        if t["status"] in OPEN and self.clock() > t["expires"]:
            self.set_ticket(tid, status="expired")
            t["status"] = "expired"
        return t

    def set_ticket(self, tid: str, **fields: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE tickets SET {cols} WHERE id=?", (*fields.values(), tid))

    def claim_for_submit(self, tid: str, from_status: str) -> bool:
        """Atomic compare and set, so one ticket can never be sent twice."""
        cur = self.db.execute(
            "UPDATE tickets SET status='submitting' WHERE id=? AND status=?", (tid, from_status)
        )
        return cur.rowcount == 1

    def pending(self) -> list[dict[str, Any]]:
        ids = [r[0] for r in self.db.execute("SELECT id FROM tickets WHERE status='pending_approval' ORDER BY created")]
        return [t for t in (self.ticket(i) for i in ids) if t and t["status"] == "pending_approval"]

    # order flow --------------------------------------------------------
    def record_sent(self, symbol: str, side: str, qty: float) -> None:
        self.db.execute("INSERT INTO sent VALUES (?,?,?,?)", (self.clock(), symbol, side, qty))

    def sent_since(self, seconds: float) -> list[tuple]:
        return self.db.execute("SELECT ts, symbol, side, qty FROM sent WHERE ts>=?", (self.clock() - seconds,)).fetchall()
