"""The MCP server the agent connects to. Twelve tools, no broker tools.

The agent can read the book, size, cost, preview, submit, cancel, halt and
flatten. It cannot resume after a halt and cannot approve its own orders.
Those two actions exist only in the operator CLI.
"""

from __future__ import annotations

import json
from functools import wraps
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .brokers.base import BrokerError
from .desk import Desk

INSTRUCTIONS = """You are trading through a quant desk. Every order goes through it.
Workflow:
1. desk_status and risk_report to see the book, P&L, exposure and VaR.
2. size_position to get a volatility targeted size that already fits the limits.
3. preview_order runs 19 pre trade checks and returns a ticket if they pass.
4. submit_order sends a previewed ticket. Checks run again on fresh prices.
Large orders wait for a human approval. If trading is halted, only orders that
reduce a position are accepted. You can halt or flatten at any time; only a
human can resume. If a check fails, read its detail and resize rather than retry."""

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)
STOP = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=True)


def _safe(fn):
    @wraps(fn)
    def inner(*a, **kw) -> dict[str, Any]:
        try:
            return fn(*a, **kw)
        except BrokerError as e:
            return {"ok": False, "error": f"broker: {e}"}
        except (ValueError, KeyError) as e:
            return {"ok": False, "error": str(e)}
    return inner


def build_server(desk: Desk) -> MCPServer:
    srv = MCPServer("quant-desk", title="Quant Desk", instructions=INSTRUCTIONS, version="1.0.0")

    @srv.tool(annotations=READ)
    @_safe
    def desk_status() -> dict[str, Any]:
        """Equity, day P&L, drawdown, exposure, VaR, limit headroom, positions and halt state."""
        return desk.status()

    @srv.tool(annotations=READ)
    @_safe
    def risk_report() -> dict[str, Any]:
        """Portfolio risk: one day sigma, VaR99 and ES97.5 (parametric and historical),
        risk contribution of every position, gross and net exposure."""
        return desk.risk_report()

    @srv.tool(annotations=READ)
    @_safe
    def get_quote(symbol: str) -> dict[str, Any]:
        """Latest bid, ask, mid and spread for a symbol."""
        q = desk.broker.quote(symbol.upper())
        return {"symbol": q.symbol, "bid": q.bid, "ask": q.ask, "mid": round(q.mid, 4),
                "spread_bps": round(q.spread_bps, 2)}

    @srv.tool(annotations=READ)
    @_safe
    def size_position(symbol: str, side: str = "buy", risk_budget_pct: float | None = None) -> dict[str, Any]:
        """Volatility targeted size: shares whose one day vol equals risk_budget_pct of equity
        (default from policy), capped by every desk limit. Returns the suggested quantity."""
        return desk.size_position(symbol, side, risk_budget_pct)

    @srv.tool(annotations=READ)
    @_safe
    def estimate_cost(symbol: str, qty: float) -> dict[str, Any]:
        """Expected trading cost: half spread plus square root market impact, in bps and dollars."""
        return desk.cost(symbol.upper(), qty)

    @srv.tool(annotations=READ)
    @_safe
    def preview_order(symbol: str, side: str, qty: float, order_type: str = "market",
                      limit_price: float | None = None) -> dict[str, Any]:
        """Run all pre trade checks and pro forma risk for an order. Sends nothing.
        Returns a ticket_id when every check passes."""
        return desk.preview(symbol, side, qty, order_type, limit_price)

    @srv.tool(annotations=WRITE)
    @_safe
    def submit_order(ticket_id: str) -> dict[str, Any]:
        """Send a previewed ticket to the broker. Checks run again first. Safe to retry."""
        return desk.submit(ticket_id)

    @srv.tool(annotations=READ)
    @_safe
    def ticket_status(ticket_id: str) -> dict[str, Any]:
        """Status of a ticket: previewed, pending_approval, approved, submitted, rejected or expired."""
        return desk.ticket(ticket_id)

    @srv.tool(annotations=READ)
    @_safe
    def list_orders() -> dict[str, Any]:
        """Open orders at the broker."""
        return {"orders": desk.broker.open_orders()}

    @srv.tool(annotations=WRITE)
    @_safe
    def cancel_order(order_id: str) -> dict[str, Any]:
        """Cancel an open order by broker order id."""
        return desk.cancel(order_id)

    @srv.tool(annotations=STOP)
    @_safe
    def halt_trading(reason: str) -> dict[str, Any]:
        """Engage the kill switch. New risk is blocked; reducing orders still pass. Only a human can resume."""
        return desk.halt(reason, by="agent")

    @srv.tool(annotations=STOP)
    @_safe
    def flatten_all(reason: str) -> dict[str, Any]:
        """Engage the kill switch and close every position with market orders."""
        return desk.flatten(reason, by="agent")

    @srv.resource("desk://policy", mime_type="application/json")
    def policy() -> str:
        """The limits this desk enforces."""
        return json.dumps(desk.policy.to_dict(), indent=2)

    @srv.resource("desk://audit/tail", mime_type="application/json")
    def audit_tail() -> str:
        """The last 50 audit records."""
        return json.dumps(desk.audit.tail(50), indent=2)

    return srv
