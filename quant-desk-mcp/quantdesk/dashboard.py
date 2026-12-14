"""A local dashboard for the human: book, limits, approvals, kill switch, audit.

It listens on 127.0.0.1 only. It refuses requests whose Host is not local (DNS
rebinding) and writes that do not carry its own header (cross site forms).
Approving and resuming need the operator passphrase once one is set.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import auth
from .brokers.base import BrokerError
from .desk import Desk
from .server import desk_html

LOCAL = {"127.0.0.1", "localhost"}


def make_handler(desk: Desk):
    locked = auth.needs_passphrase

    def needs() -> bool:
        return locked(desk.state, desk.policy.operator.passphrase, desk.policy.broker.get("kind", "paper"))

    def act(path: str, body: dict[str, Any]) -> dict[str, Any]:
        by = str(body.get("by") or "").strip()[:40]
        if not by:
            return {"ok": False, "error": "say who you are"}
        if path == "/api/halt":                                # stopping is always allowed
            return {"ok": True, **desk.halt(str(body.get("reason") or "dashboard")[:200], by=f"human:{by}")}
        if path == "/api/reject":
            return desk.decide(str(body.get("ticket")), False, by)
        if needs():
            auth.verify(desk.state, str(body.get("passphrase") or ""))
        if path == "/api/approve":
            return desk.decide(str(body.get("ticket")), True, by)
        if path == "/api/resume":
            return {"ok": True, **desk.resume(by)}
        return {"ok": False, "error": "unknown action"}

    class Handler(BaseHTTPRequestHandler):
        def _local(self) -> bool:
            return (self.headers.get("Host") or "").rsplit(":", 1)[0] in LOCAL

        def _send(self, code: int, body: bytes, kind: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                                        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, x: Any, code: int = 200) -> None:
            self._send(code, json.dumps(x, default=str).encode(), "application/json")

        def do_GET(self) -> None:
            if not self._local():
                return self._json({"error": "local requests only"}, 403)
            if self.path == "/":
                return self._send(200, desk_html().encode(), "text/html; charset=utf-8")
            if self.path == "/api/state":
                try:
                    return self._json({**desk.snapshot(), "needs_passphrase": needs()})
                except (BrokerError, ValueError) as e:
                    return self._json({"error": str(e)}, 502)
            self._json({"error": "not found"}, 404)

        def do_POST(self) -> None:
            if not self._local() or self.headers.get("X-Quant-Desk") != "1":
                return self._json({"error": "local requests only"}, 403)
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 < size <= 10_000:
                    raise ValueError("bad request size")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("expected a JSON object")
                res = act(self.path, body)
            except auth.OperatorError as e:
                return self._json({"ok": False, "error": str(e)}, 403)
            except (BrokerError, ValueError) as e:
                return self._json({"ok": False, "error": str(e)}, 400)
            self._json(res, 200 if res.get("ok") else 400)

        def log_message(self, *a) -> None:
            pass

    return Handler


def make_dashboard(desk: Desk, port: int = 8765) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(desk))
