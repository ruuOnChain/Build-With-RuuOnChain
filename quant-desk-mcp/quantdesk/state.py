"""Desk state in SQLite: kill switch, tickets, approvals, equity marks, research ledger.

The MCP server, the dashboard and the operator CLI are separate processes. They
share this file, so a human can halt, resume or approve while the agent runs.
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
CREATE TABLE IF NOT EXISTS equity (minute INTEGER PRIMARY KEY, equity REAL);
CREATE TABLE IF NOT EXISTS notes (ts REAL, author TEXT, symbol TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS strategies (
    id TEXT PRIMARY KEY, name TEXT, spec_json TEXT, stage TEXT, created REAL, stage_since REAL, evidence_json TEXT
);
CREATE TABLE IF NOT EXISTS trials (id TEXT PRIMARY KEY, ts REAL, family TEXT, sharpe REAL, n_obs INTEGER, spec_json TEXT);
"""

# columns added after 1.0, so an existing desk.db keeps working
ADDED = {"sent_at": "REAL", "filled_qty": "REAL", "avg_fill_price": "REAL", "thesis": "TEXT", "strategy_id": "TEXT"}
COLUMNS = ("id", "created", "expires", "status", "order_json", "preview_json", "decided_by", "broker_order_id", *ADDED)

# previewed -> submitting -> submitted
#                         -> unknown -> submitted | not_sent     (the reply was lost)
# previewed -> pending_approval -> approved -> submitting -> ...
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
        have = {r[1] for r in self.db.execute("PRAGMA table_info(tickets)")}
        for col, kind in ADDED.items():
            if col not in have:
                try:
                    self.db.execute(f"ALTER TABLE tickets ADD COLUMN {col} {kind}")
                except sqlite3.OperationalError as e:             # another process got there first
                    if "duplicate column" not in str(e):
                        raise

    # control -----------------------------------------------------------
    def get(self, key: str, default: str | None = None) -> str | None:
        row = self.db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()
        return default if row is None else row[0]

    def put(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO control VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def drop(self, key: str) -> None:
        self.db.execute("DELETE FROM control WHERE key=?", (key,))

    def halted(self) -> dict[str, Any] | None:
        raw = self.get("halt")
        return json.loads(raw) if raw else None

    def halt(self, reason: str, by: str) -> dict[str, Any]:
        """Engage the kill switch. The first reason stays until a human resumes."""
        info = {"reason": reason, "by": by, "at": self.clock()}
        self.db.execute("INSERT OR IGNORE INTO control VALUES ('halt',?)", (json.dumps(info),))
        return self.halted() or info

    def resume(self) -> None:
        self.drop("halt")

    # marks -------------------------------------------------------------
    def sod_equity(self, day: str, equity_now: float) -> float:
        self.db.execute("INSERT OR IGNORE INTO marks VALUES (?,?)", (day, equity_now))
        return self.db.execute("SELECT sod_equity FROM marks WHERE day=?", (day,)).fetchone()[0]

    def peak_equity(self, equity_now: float) -> float:
        peak = max(float(self.get("peak", "0") or 0), equity_now)
        self.put("peak", repr(peak))
        return peak

    def mark_equity(self, equity: float) -> None:
        self.db.execute("INSERT OR REPLACE INTO equity VALUES (?,?)", (int(self.clock() // 60), equity))

    def equity_curve(self, n: int = 500) -> list[tuple[float, float]]:
        rows = self.db.execute("SELECT minute*60.0, equity FROM equity ORDER BY minute DESC LIMIT ?", (n,)).fetchall()
        return rows[::-1]

    # tickets -----------------------------------------------------------
    def new_ticket(self, order: dict, preview: dict, status: str, ttl: float, thesis: str | None = None,
                   strategy_id: str | None = None) -> str:
        tid = "T" + uuid.uuid4().hex[:8].upper()
        now = self.clock()
        self.db.execute(
            "INSERT INTO tickets (id,created,expires,status,order_json,preview_json,thesis,strategy_id,sent_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (tid, now, now + ttl, status, json.dumps(order), json.dumps(preview, default=str), thesis, strategy_id,
             now if status == "submitting" else None),
        )
        return tid

    def _row(self, row: tuple) -> dict[str, Any]:
        t = dict(zip(COLUMNS, row))
        t["order"], t["preview"] = json.loads(t.pop("order_json")), json.loads(t.pop("preview_json"))
        if t["status"] in OPEN and self.clock() > t["expires"]:
            # compare and set: a ticket claimed for sending a moment ago must not be expired
            self.db.execute("UPDATE tickets SET status='expired' WHERE id=? AND status=?", (t["id"], t["status"]))
            t["status"] = "expired"
        return t

    def tickets(self, where: str = "1=1", args: tuple = (), limit: int = 500) -> list[dict[str, Any]]:
        sql = f"SELECT {','.join(COLUMNS)} FROM tickets WHERE {where} ORDER BY created DESC LIMIT ?"
        return [self._row(r) for r in self.db.execute(sql, (*args, limit)).fetchall()][::-1]

    def ticket(self, tid: str) -> dict[str, Any] | None:
        rows = self.tickets("id=?", (tid,))
        return rows[0] if rows else None

    def set_ticket(self, tid: str, **fields: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE tickets SET {cols} WHERE id=?", (*fields.values(), tid))

    def claim_for_submit(self, tid: str, from_status: str) -> bool:
        """Atomic compare and set, so one ticket can never be sent twice."""
        cur = self.db.execute(
            "UPDATE tickets SET status='submitting', sent_at=? WHERE id=? AND status=?", (self.clock(), tid, from_status)
        )
        return cur.rowcount == 1

    def decide(self, tid: str, status: str, by: str, expires: float | None) -> bool:
        cur = self.db.execute(
            "UPDATE tickets SET status=?, decided_by=?, expires=COALESCE(?, expires) WHERE id=? AND status='pending_approval'",
            (status, by, expires, tid))
        return cur.rowcount == 1

    def pending(self) -> list[dict[str, Any]]:
        return [t for t in self.tickets("status='pending_approval'") if t["status"] == "pending_approval"]

    def unresolved(self) -> list[dict[str, Any]]:
        """Orders that may or may not be live at the broker."""
        return self.tickets("status IN ('submitting','unknown')")

    def unapproved_notional(self, symbol: str, side: str, seconds: float) -> float:
        """New risk sent in one direction without a human decision. Catches order splitting."""
        rows = self.tickets("sent_at>=? AND decided_by IS NULL AND status IN ('submitting','unknown','submitted')",
                            (self.clock() - seconds,), limit=10_000)
        return sum(float(t["preview"].get("notional") or 0) for t in rows
                   if t["order"]["symbol"] == symbol and t["order"]["side"] == side and not t["preview"].get("reducing"))

    # order flow --------------------------------------------------------
    def record_sent(self, symbol: str, side: str, qty: float) -> None:
        self.db.execute("INSERT INTO sent VALUES (?,?,?,?)", (self.clock(), symbol, side, qty))

    def sent_since(self, seconds: float) -> list[tuple]:
        return self.db.execute("SELECT ts, symbol, side, qty FROM sent WHERE ts>=?", (self.clock() - seconds,)).fetchall()

    # journal -----------------------------------------------------------
    def add_note(self, text: str, symbol: str | None, author: str) -> None:
        self.db.execute("INSERT INTO notes VALUES (?,?,?,?)", (self.clock(), author, symbol, text))

    def notes(self, symbol: str | None = None, n: int = 20) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT ts,author,symbol,text FROM notes WHERE ? IS NULL OR symbol=? ORDER BY ts DESC LIMIT ?",
                               (symbol, symbol, n)).fetchall()
        return [dict(zip(("ts", "author", "symbol", "text"), r)) for r in rows[::-1]]

    # research ledger ---------------------------------------------------
    def record_trial(self, tid: str, family: str, sharpe: float, n_obs: int, spec: dict) -> None:
        """One row per distinct strategy. Running the same one again tomorrow is not a new try."""
        self.db.execute("INSERT OR REPLACE INTO trials VALUES (?,?,?,?,?,?)",
                        (tid, self.clock(), family, sharpe, n_obs, json.dumps(spec, sort_keys=True)))

    def trials(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT id,ts,family,sharpe,n_obs,spec_json FROM trials ORDER BY ts").fetchall()
        return [{"id": r[0], "ts": r[1], "family": r[2], "sharpe": r[3], "n_obs": r[4], "spec": json.loads(r[5])} for r in rows]

    def save_strategy(self, sid: str, name: str, spec: dict) -> None:
        now = self.clock()
        self.db.execute("INSERT OR IGNORE INTO strategies VALUES (?,?,?,?,?,?,?)",
                        (sid, name, json.dumps(spec, sort_keys=True), "draft", now, now, "{}"))

    def strategy(self, sid: str) -> dict[str, Any] | None:
        return next((s for s in self.strategies() if s["id"] == sid), None)

    def strategies(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT id,name,spec_json,stage,created,stage_since,evidence_json FROM strategies ORDER BY created")
        return [{"id": r[0], "name": r[1], "spec": json.loads(r[2]), "stage": r[3], "created": r[4], "stage_since": r[5],
                 "evidence": json.loads(r[6])} for r in rows.fetchall()]

    def set_stage(self, sid: str, stage: str) -> None:
        self.db.execute("UPDATE strategies SET stage=?, stage_since=? WHERE id=?", (stage, self.clock(), sid))

    def add_evidence(self, sid: str, key: str, value: dict) -> None:
        s = self.strategy(sid)
        if s:
            self.db.execute("UPDATE strategies SET evidence_json=? WHERE id=?",
                            (json.dumps({**s["evidence"], key: value}), sid))
