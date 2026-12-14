"""Append only, hash chained audit log.

Every line commits to the line before it. Change one byte anywhere and
`verify` points at the first record that no longer matches.

A chain alone cannot tell that its newest lines were cut off, because what is
left is still a valid chain. So the head is also anchored outside the file (in
the desk's SQLite state). `verify` fails when the anchored record is missing.
Someone who can rewrite both files can still forge history: to rule that out,
keep the head hash somewhere else and pass it to `verify(expect_head=...)`.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Protocol

from ._lock import file_lock

GENESIS = "0" * 64


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def _digest(prev: str, body: dict[str, Any]) -> str:
    return hashlib.sha256((prev + _canon(body)).encode()).hexdigest()


def _last_line(f) -> str | None:
    f.seek(0, os.SEEK_END)
    end = f.tell()
    if end == 0:
        return None
    pos, chunk, buf = end, 4096, b""
    while pos > 0:
        step = min(chunk, pos)
        pos -= step
        f.seek(pos)
        buf = f.read(step) + buf
        lines = buf.rstrip(b"\n").split(b"\n")
        if len(lines) > 1 or pos == 0:
            return lines[-1].decode()
    return None


class Anchor(Protocol):
    """Anything that can remember one string: the desk's state does."""

    def get(self, key: str, default: str | None = None) -> str | None: ...
    def put(self, key: str, value: str) -> None: ...


class AuditLog:
    def __init__(self, path: str | Path, clock=time.time, anchor: Anchor | None = None):
        self.anchor = anchor
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)
        self.clock = clock

    def append(self, event: str, data: dict[str, Any], actor: str = "desk") -> dict[str, Any]:
        lock = self.path.with_name(self.path.name + ".lock")
        with file_lock(lock), open(self.path, "a+b") as f:   # safe with the operator CLI writing too
            last = _last_line(f)
            prev, seq = (GENESIS, 0) if last is None else (json.loads(last)["hash"], json.loads(last)["seq"] + 1)
            body = {"seq": seq, "ts": round(self.clock(), 3), "actor": actor, "event": event, "data": data}
            rec = {**body, "prev": prev, "hash": _digest(prev, body)}
            f.seek(0, os.SEEK_END)
            f.write((_canon(rec) + "\n").encode())
            f.flush()
            os.fsync(f.fileno())
            if self.anchor is not None:
                self.anchor.put("audit_head", json.dumps({"seq": seq, "hash": rec["hash"]}))
            return rec

    def tail(self, n: int = 20) -> list[dict[str, Any]]:
        lines = self.path.read_text().splitlines()
        return [json.loads(x) for x in lines[-n:]]

    def verify(self, expect_head: str | None = None) -> dict[str, Any]:
        raw = self.anchor.get("audit_head") if self.anchor is not None else None
        anchored = json.loads(raw) if raw else None
        prev = GENESIS
        n = 0
        hashes: list[str] = []
        for i, line in enumerate(self.path.read_text().splitlines()):
            try:
                rec = json.loads(line)
                body = {k: rec[k] for k in ("seq", "ts", "actor", "event", "data")}
                ok = rec["seq"] == i and rec["prev"] == prev and rec["hash"] == _digest(prev, body)
            except Exception:
                ok = False
            if not ok:
                return {"ok": False, "records": n, "first_bad_seq": i}
            prev = rec["hash"]
            hashes.append(prev)
            n += 1
        if anchored and (anchored["seq"] >= n or hashes[anchored["seq"]] != anchored["hash"]):
            return {"ok": False, "records": n, "first_bad_seq": min(n, anchored["seq"]),
                    "error": f"record {anchored['seq']} was written but is missing or replaced: the log was cut"}
        if expect_head and expect_head not in hashes:
            return {"ok": False, "records": n, "error": "the expected head hash is not in this log"}
        out: dict[str, Any] = {"ok": True, "records": n, "head": prev}
        return {**out, "anchored": True} if anchored else out
