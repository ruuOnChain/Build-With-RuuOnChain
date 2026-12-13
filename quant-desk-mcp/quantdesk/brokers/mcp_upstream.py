"""Put the desk in front of any broker's MCP server.

The desk launches the broker's MCP server as a child process and talks to it
as an MCP client. The agent never sees the broker's tools. It only sees the
desk's tools, so every order has to pass the checks first.

A preset maps the seven calls the desk needs onto the broker's tool names and
parses the replies. `alpaca` ships with this repo; adding another broker is a
dict and a few parse functions. Run `quantdesk inspect` to list the upstream
tools and their schemas before you write one.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import datetime as dt
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mcp import Client, StdioServerParameters

from . import alpaca as ap
from .base import Account, Bars, BrokerError, BrokerUncertain, OrderRequest, OrderResult, Position, Quote


@dataclass
class Call:
    tool: str
    args: Callable[..., dict[str, Any]]
    parse: Callable[..., Any] = lambda j, **_: j


def _alpaca_bars(j, symbol, days, **_):
    return ap.tail_bars(ap.parse_bars([j], symbol), days)


def _alpaca_find(rows, client_order_id, **_):
    hit = next((r for r in rows or [] if r.get("client_order_id") == client_order_id), None)
    return ap.parse_order(hit) if hit else None


ALPACA = {
    "account": Call("get_account_info", lambda: {}, lambda j, **_: ap.parse_account(j)),
    "positions": Call("get_all_positions", lambda: {}, lambda j, **_: ap.parse_positions(j)),
    "quote": Call("get_stock_latest_quote", lambda symbol: {"symbols": symbol},
                  lambda j, symbol, **_: ap.parse_quote(j, symbol)),
    "history": Call("get_stock_bars",
                    lambda symbol, days: {"symbols": symbol, "timeframe": "1Day", "adjustment": "all",
                                          "start": (dt.date.today() - dt.timedelta(days=int(days * 1.5) + 10)).isoformat(),
                                          "limit": 10000},
                    _alpaca_bars),
    "submit": Call("place_stock_order", lambda order: ap.order_payload(order), lambda j, **_: ap.parse_order(j)),
    "cancel": Call("cancel_order_by_id", lambda order_id: {"order_id": order_id}, lambda j, **_: True),
    "open_orders": Call("get_orders", lambda: {"status": "open"}),
    "find_order": Call("get_orders", lambda client_order_id: {"status": "all", "limit": 500}, _alpaca_find),
}

PRESETS = {"alpaca": ALPACA}


def _payload(result) -> Any:
    if result.is_error:
        text = " ".join(getattr(c, "text", "") for c in result.content)
        raise BrokerError(f"upstream error: {text[:300]}")
    j = result.structured_content
    if j is None:
        text = "".join(getattr(c, "text", "") for c in result.content)
        j = json.loads(text) if text.strip() else None
    if isinstance(j, dict) and set(j) == {"result"}:
        j = j["result"]
    return j


class UpstreamMcpBroker:
    """Synchronous facade over an async MCP client running on its own loop thread."""

    def __init__(self, command: str, args: list[str] | None = None, env: dict[str, str] | None = None,
                 preset: str | dict[str, Call] = "alpaca", name: str | None = None, timeout: float = 20.0):
        self.calls = PRESETS[preset] if isinstance(preset, str) else preset
        self.name = name or f"mcp:{preset if isinstance(preset, str) else 'custom'}"
        self.timeout = timeout
        self._params = StdioServerParameters(command=command, args=args or [], env=env)
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        self._client: Client | None = None
        self._ready = threading.Event()
        self._stop: asyncio.Event | None = None
        self._session = asyncio.run_coroutine_threadsafe(self._hold(), self._loop)
        if not self._ready.wait(self.timeout):
            raise BrokerError("upstream MCP server did not start")
        if self._session.done():
            self._session.result()                       # surface the startup error

    async def _hold(self):
        """Open the client and keep it open in one task until close()."""
        self._stop = asyncio.Event()
        try:
            async with Client(self._params) as c:
                self._client = c
                self._ready.set()
                await self._stop.wait()
        finally:
            self._ready.set()

    def _run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(self.timeout)

    def close(self) -> None:
        if self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        try:
            self._session.result(self.timeout)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)

    def tools(self) -> list[dict[str, Any]]:
        async def go():
            r = await self._client.list_tools()
            return [{"name": t.name, "description": (t.description or "").split("\n")[0],
                     "input_schema": t.input_schema} for t in r.tools]
        return self._run(go())

    def _call(self, key: str, **kw) -> Any:
        c = self.calls[key]
        args = {k: v for k, v in c.args(**kw).items() if v is not None}
        try:
            result = self._run(self._client.call_tool(c.tool, args))
        except concurrent.futures.TimeoutError as e:
            raise BrokerUncertain(f"upstream {c.tool} did not answer in {self.timeout:g}s") from e
        return c.parse(_payload(result), **kw)

    def account(self) -> Account:
        return self._call("account")

    def positions(self) -> dict[str, Position]:
        return self._call("positions")

    def quote(self, symbol: str) -> Quote:
        return self._call("quote", symbol=symbol)

    def history(self, symbol: str, days: int) -> Bars:
        return self._call("history", symbol=symbol, days=days)

    def submit(self, order: OrderRequest) -> OrderResult:
        try:
            return self._call("submit", order=order)
        except BrokerUncertain:
            raise
        except Exception as e:
            # an upstream error can wrap a timeout, so the desk looks the order up before it believes "failed"
            raise BrokerUncertain(str(e)) from e

    def cancel(self, order_id: str) -> bool:
        return self._call("cancel", order_id=order_id)

    def open_orders(self) -> list[dict[str, Any]]:
        return self._call("open_orders")

    def find_order(self, client_order_id: str) -> OrderResult | None:
        if "find_order" not in self.calls:
            raise BrokerError("this preset has no find_order call")
        return self._call("find_order", client_order_id=client_order_id)
