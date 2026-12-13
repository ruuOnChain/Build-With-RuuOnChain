"""Alpaca adapter over the REST API (paper by default).

Endpoints used
  trading  GET /v2/account, GET /v2/positions, POST /v2/orders,
           GET /v2/orders?status=open, DELETE /v2/orders/{id},
           GET /v2/orders:by_client_order_id
  data     GET /v2/stocks/quotes/latest, GET /v2/stocks/bars (daily, split adjusted)

The parse_* functions are shared with the MCP upstream adapter, because
Alpaca's MCP server returns the same JSON as the REST API.
"""

from __future__ import annotations

import datetime as dt
import os
import re
from typing import Any

import httpx
import numpy as np

from .base import Account, Bars, BrokerError, BrokerUncertain, OrderRequest, OrderResult, Position, Quote

TRADING = {"paper": "https://paper-api.alpaca.markets", "live": "https://api.alpaca.markets"}
DATA = "https://data.alpaca.markets"


# parsers -----------------------------------------------------------------
def parse_account(j: dict[str, Any]) -> Account:
    sod = j.get("last_equity")
    return Account(equity=float(j["equity"]), cash=float(j["cash"]), sod_equity=float(sod) if sod else None)


def parse_positions(rows: list[dict[str, Any]]) -> dict[str, Position]:
    out = {}
    for r in rows:
        q = abs(float(r["qty"])) * (-1.0 if r.get("side") == "short" else 1.0)
        price = float(r.get("current_price") or float(r["market_value"]) / q)
        out[r["symbol"]] = Position(r["symbol"], q, float(r["avg_entry_price"]), price)
    return out


def parse_quote(j: dict[str, Any], symbol: str) -> Quote:
    q = (j.get("quotes") or {}).get(symbol)
    if not q or not q.get("bp") or not q.get("ap"):
        raise BrokerError(f"no two sided quote for {symbol}")
    ts = dt.datetime.fromisoformat(_iso(q["t"])).timestamp() if q.get("t") else None
    return Quote(symbol, float(q["bp"]), float(q["ap"]), ts)


def _iso(t: str) -> str:
    """Alpaca sends nanoseconds, Python reads microseconds."""
    return re.sub(r"(\.\d{6})\d+", r"\1", t).replace("Z", "+00:00")


def parse_bars(pages: list[dict[str, Any]], symbol: str) -> Bars:
    bars = [b for p in pages for b in (p.get("bars") or {}).get(symbol, [])]
    if not bars:
        raise BrokerError(f"no bars for {symbol}")
    return Bars(np.array([b["c"] for b in bars], float), np.array([b["v"] for b in bars], float),
                [b["t"][:10] for b in bars] if all("t" in b for b in bars) else None)


def tail_bars(b: Bars, days: int) -> Bars:
    n = days + 1
    return Bars(b.closes[-n:], b.volumes[-n:], b.dates[-n:] if b.dates else None)


def parse_order(j: dict[str, Any]) -> OrderResult:
    px = j.get("filled_avg_price")
    return OrderResult(j["id"], j["status"], float(j.get("filled_qty") or 0), float(px) if px else None, j)


def _price(x: float) -> str:
    return f"{x:.2f}" if x >= 1 else f"{x:.4f}"                # sub dollar prices quote in hundredths of a cent


def order_payload(o: OrderRequest) -> dict[str, Any]:
    body = {"symbol": o.symbol, "qty": f"{o.qty:.9f}".rstrip("0").rstrip("."), "side": o.side, "type": o.type, "time_in_force": o.tif}
    if o.type == "limit":
        body["limit_price"] = _price(o.limit_price)
    if o.type == "stop":
        body["stop_price"] = _price(o.stop_price)
    if o.client_order_id:
        body["client_order_id"] = o.client_order_id      # Alpaca rejects duplicates, so retries are safe
    return body


# adapter -----------------------------------------------------------------
class AlpacaBroker:
    name = "alpaca"

    def __init__(self, key_id: str | None = None, secret_key: str | None = None, paper: bool = True,
                 feed: str = "iex", http: httpx.Client | None = None):
        key_id = key_id or os.environ.get("ALPACA_API_KEY", "")
        secret_key = secret_key or os.environ.get("ALPACA_SECRET_KEY", "")
        if not key_id or not secret_key:
            raise BrokerError("set ALPACA_API_KEY and ALPACA_SECRET_KEY")
        self.base = TRADING["paper" if paper else "live"]
        self.feed = feed
        self.http = http or httpx.Client(timeout=10.0)
        self.headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret_key}

    def _call(self, method: str, url: str, **kw) -> Any:
        try:
            r = self.http.request(method, url, headers=self.headers, **kw)
        except httpx.ConnectError as e:
            raise BrokerError(f"alpaca is unreachable: {e}") from e       # never left this machine
        except httpx.HTTPError as e:
            kind = BrokerUncertain if method == "POST" else BrokerError
            raise kind(f"alpaca gave no answer: {type(e).__name__}") from e
        if r.status_code >= 400:
            kind = BrokerUncertain if method == "POST" and r.status_code >= 500 else BrokerError
            raise kind(f"alpaca {r.status_code}: {r.text[:300]}")
        return None if r.status_code == 204 or not r.content else r.json()

    def account(self) -> Account:
        return parse_account(self._call("GET", f"{self.base}/v2/account"))

    def positions(self) -> dict[str, Position]:
        return parse_positions(self._call("GET", f"{self.base}/v2/positions"))

    def quote(self, symbol: str) -> Quote:
        j = self._call("GET", f"{DATA}/v2/stocks/quotes/latest", params={"symbols": symbol, "feed": self.feed})
        return parse_quote(j, symbol)

    def history(self, symbol: str, days: int) -> Bars:
        start = (dt.date.today() - dt.timedelta(days=int(days * 1.5) + 10)).isoformat()
        params = {"symbols": symbol, "timeframe": "1Day", "start": start, "adjustment": "all",
                  "feed": self.feed, "limit": 10000}
        pages = []
        while True:
            j = self._call("GET", f"{DATA}/v2/stocks/bars", params=params)
            pages.append(j)
            token = j.get("next_page_token")
            if not token:
                break
            params["page_token"] = token
        return tail_bars(parse_bars(pages, symbol), days)

    def submit(self, order: OrderRequest) -> OrderResult:
        return parse_order(self._call("POST", f"{self.base}/v2/orders", json=order_payload(order)))

    def cancel(self, order_id: str) -> bool:
        self._call("DELETE", f"{self.base}/v2/orders/{order_id}")
        return True

    def open_orders(self) -> list[dict[str, Any]]:
        return self._call("GET", f"{self.base}/v2/orders", params={"status": "open", "limit": 500})

    def find_order(self, client_order_id: str) -> OrderResult | None:
        try:
            return parse_order(self._call("GET", f"{self.base}/v2/orders:by_client_order_id",
                                          params={"client_order_id": client_order_id}))
        except BrokerError as e:
            if str(e).startswith("alpaca 404"):
                return None
            raise
