"""Append only, hash chained audit log.

Every line commits to the line before it. Change one byte anywhere and
`verify` points at the first record that no longer matches.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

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


class AuditLog:
    def __init__(self, path: str | Path, clock=time.time):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)
        self.clock = clock

    def append(self, event: str, data: dict[str, Any], actor: str = "desk") -> dict[str, Any]:
        with open(self.path, "a+b") as f:
            fcntl.flock(f, fcntl.LOCK_EX)          # safe with the operator CLI writing too
            try:
                last = _last_line(f)
                prev, seq = (GENESIS, 0) if last is None else (json.loads(last)["hash"], json.loads(last)["seq"] + 1)
                body = {"seq": seq, "ts": round(self.clock(), 3), "actor": actor, "event": event, "data": data}
                rec = {**body, "prev": prev, "hash": _digest(prev, body)}
                f.seek(0, os.SEEK_END)
                f.write((_canon(rec) + "\n").encode())
                f.flush()
                os.fsync(f.fileno())
                return rec
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def tail(self, n: int = 20) -> list[dict[str, Any]]:
        lines = self.path.read_text().splitlines()
        return [json.loads(x) for x in lines[-n:]]

    def verify(self) -> dict[str, Any]:
        prev = GENESIS
        n = 0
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
            n += 1
        return {"ok": True, "records": n, "head": prev}
