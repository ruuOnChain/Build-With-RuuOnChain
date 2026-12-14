"""Paper broker. Fills at the touch, tracks cash, positions and P&L.

Prices come from a simulated market, your own CSVs, or live public data
(see kraken.py). Give it a path and the account survives restarts and is shared
by the MCP server, the dashboard and the CLI.
"""

from __future__ import annotations

import csv
import json
import math
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np

from .._lock import file_lock
from .base import Account, Bars, BrokerError, OrderRequest, OrderResult, Position, Quote

# Illustrative symbols for the simulated market. Not real tickers, not real prices.
DEFAULT_UNIVERSE = {
    #  symbol    price  annual vol  avg daily volume
    "TECH_A": (180.0, 0.32, 40e6),
    "TECH_B": (420.0, 0.26, 20e6),
    "CHIP_A": (130.0, 0.48, 60e6),
    "BANK_A": (240.0, 0.22, 9e6),
    "BOND_A": (90.0, 0.13, 25e6),
    "GOLD_A": (250.0, 0.16, 8e6),
}


def _default_corr(symbols: list[str]) -> np.ndarray:
    group = {"TECH": "eq", "CHIP": "eq", "BANK": "eq", "BOND": "bond", "GOLD": "gold"}
    pair = {("eq", "eq"): 0.60, ("eq", "bond"): -0.20, ("eq", "gold"): 0.10, ("bond", "gold"): 0.25}
    n = len(symbols)
    C = np.eye(n)
    for i in range(n):
        for j in range(i + 1, n):
            gi, gj = group.get(symbols[i][:4], "eq"), group.get(symbols[j][:4], "eq")
            C[i, j] = C[j, i] = pair.get((gi, gj), pair.get((gj, gi), 0.3))
    return C


class SyntheticMarket:
    """Correlated daily history plus a live price you can move to rehearse a bad day."""

    def __init__(self, universe: dict[str, tuple[float, float, float]] | None = None, days: int = 300,
                 seed: int = 7, spread_bps: float = 2.0, ticking: bool = False):
        self.universe = universe or DEFAULT_UNIVERSE
        self.symbols = list(self.universe)
        self.spread_bps = spread_bps
        rng = np.random.default_rng(seed)
        vols = np.array([v[1] for v in self.universe.values()]) / np.sqrt(252)
        L = np.linalg.cholesky(_default_corr(self.symbols))
        shocks = rng.standard_normal((days, len(self.symbols))) @ L.T * vols - 0.5 * vols**2
        start = np.array([v[0] for v in self.universe.values()])
        walk = np.cumsum(shocks, axis=0)
        paths = start * np.exp(walk - walk[-1])          # history that ends at today's price
        self.closes = {s: paths[:, i] for i, s in enumerate(self.symbols)}
        adv = np.array([v[2] for v in self.universe.values()])
        self.volumes = {s: adv[i] * rng.lognormal(0, 0.25, days) for i, s in enumerate(self.symbols)}
        self.last = {s: float(self.closes[s][-1]) for s in self.symbols}
        self.dates = _business_days(days)
        # ticking: a smooth wobble of about a third of a day's vol. It depends only on the
        # clock and the seed, so every process that shares this desk sees the same price.
        self.ticking = ticking
        self._phase = {s: rng.uniform(0, 2 * np.pi, 3) for s in self.symbols}
        self._vol = dict(zip(self.symbols, vols))

    def price(self, symbol: str) -> float:
        if symbol not in self.last:
            raise BrokerError(f"no market data for {symbol}")
        p = self.last[symbol]
        if self.ticking:
            t = time.time()
            wave = sum(math.sin(2 * math.pi * t / period + ph) for period, ph in zip((900, 3700, 14300), self._phase[symbol]))
            p *= math.exp(self._vol[symbol] / 3 * wave / 1.5)
        return p

    def quote(self, symbol: str) -> Quote:
        mid = self.price(symbol)
        half = mid * self.spread_bps / 2e4
        return Quote(symbol, round(mid - half, 4), round(mid + half, 4))

    def history(self, symbol: str, days: int) -> Bars:
        if symbol not in self.closes:
            raise BrokerError(f"no history for {symbol}")
        dates = self.dates.get(symbol) if isinstance(self.dates, dict) else self.dates
        n = days + 1
        return Bars(self.closes[symbol][-n:], self.volumes[symbol][-n:], dates[-n:] if dates else None)

    def move(self, pct: dict[str, float]) -> None:
        """Move live prices, e.g. {"TECH_A": -0.06}. Use it to rehearse a shock."""
        for s, p in pct.items():
            self.last[s] *= 1.0 + p


def _business_days(n: int, end: str = "2026-12-08") -> list[str]:
    """Labels for simulated history. Fixed, so every run of a simulated backtest is identical."""
    last = np.datetime64(end)
    return [str(np.busday_offset(last, -i, roll="backward")) for i in range(n - 1, -1, -1)]


class CsvMarket(SyntheticMarket):
    """Your own data: one CSV per symbol with columns date, close, volume (oldest first)."""

    def __init__(self, folder: str | Path, spread_bps: float = 2.0):
        self.spread_bps = spread_bps
        self.closes, self.volumes, self.dates, self.ticking = {}, {}, {}, False
        for p in sorted(Path(folder).glob("*.csv")):
            with open(p, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            if not rows:
                raise ValueError(f"{p.name} has no rows")
            if rows[0].get("date"):
                self.dates[p.stem.upper()] = d = [r["date"] for r in rows]
                if d != sorted(d):
                    raise ValueError(f"{p.name} must be sorted oldest first")
            self.closes[p.stem.upper()] = np.array([float(r["close"]) for r in rows])
            self.volumes[p.stem.upper()] = np.array([float(r.get("volume") or 0) for r in rows])
        if not self.closes:
            raise ValueError(f"no CSV files in {folder}")
        self.symbols = list(self.closes)
        self.last = {s: float(c[-1]) for s, c in self.closes.items()}


class PaperBroker:
    name = "paper"

    def __init__(self, market: SyntheticMarket | None = None, cash: float = 250_000.0,
                 path: str | Path | None = None):
        self.market = market or SyntheticMarket()
        self.cash = cash
        self.pos: dict[str, list[float]] = {}         # symbol -> [qty, avg_price]
        self.orders: dict[str, dict[str, Any]] = {}
        self.by_client_id: dict[str, str] = {}
        self.path = Path(path) if path else None
        self._depth = 0
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _txn(self):
        """Load, change and save the shared account under one lock. A no op when it lives in memory."""
        if self.path is None or self._depth:
            yield
            return
        with file_lock(self.path.with_suffix(".lock")):
            if self.path.exists():
                j = json.loads(self.path.read_text())
                self.cash, self.pos, self.orders, self.by_client_id = j["cash"], j["pos"], j["orders"], j["by_client_id"]
            self._depth = 1
            try:
                yield
            finally:
                self._depth = 0
            new = json.dumps({"cash": self.cash, "pos": self.pos, "orders": self.orders, "by_client_id": self.by_client_id})
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(new)
            os.replace(tmp, self.path)

    # reads -------------------------------------------------------------
    def quote(self, symbol: str) -> Quote:
        return self.market.quote(symbol)

    def history(self, symbol: str, days: int) -> Bars:
        return self.market.history(symbol, days)

    def positions(self) -> dict[str, Position]:
        with self._txn():
            return {s: Position(s, q, a, self.market.price(s)) for s, (q, a) in self.pos.items() if q != 0}

    def account(self) -> Account:
        with self._txn():
            self._match()
            equity = self.cash + sum(p.notional for p in self.positions().values())
            return Account(equity=equity, cash=self.cash)

    def open_orders(self) -> list[dict[str, Any]]:
        with self._txn():
            self._match()
            return [dict(o) for o in self.orders.values() if o["status"] == "open"]

    def find_order(self, client_order_id: str) -> OrderResult | None:
        with self._txn():
            self._match()
            oid = self.by_client_id.get(client_order_id)
            return self._result(self.orders[oid]) if oid else None

    @staticmethod
    def _result(o: dict[str, Any]) -> OrderResult:
        return OrderResult(o["id"], o["status"], o["filled_qty"], o["avg_fill_price"], dict(o))

    # writes ------------------------------------------------------------
    def submit(self, order: OrderRequest) -> OrderResult:
        with self._txn():
            return self._submit(order)

    def _submit(self, order: OrderRequest) -> OrderResult:
        if order.client_order_id and order.client_order_id in self.by_client_id:   # idempotent retry
            return self._result(self.orders[self.by_client_id[order.client_order_id]])
        oid = uuid.uuid4().hex[:12]
        o = {"id": oid, "symbol": order.symbol, "side": order.side, "qty": order.qty, "type": order.type,
             "limit_price": order.limit_price, "stop_price": order.stop_price, "status": "open", "filled_qty": 0.0, "avg_fill_price": None,
             "client_order_id": order.client_order_id}
        self.orders[oid] = o
        if order.client_order_id:
            self.by_client_id[order.client_order_id] = oid
        self._try_fill(o)
        return self._result(o)

    def cancel(self, order_id: str) -> bool:
        with self._txn():
            o = self.orders.get(order_id)
            if not o or o["status"] != "open":
                return False
            o["status"] = "canceled"
            return True

    # fills -------------------------------------------------------------
    def _match(self) -> None:
        for o in self.orders.values():
            if o["status"] == "open":
                self._try_fill(o)

    def _try_fill(self, o: dict[str, Any]) -> None:
        q = self.market.quote(o["symbol"])
        px = q.ask if o["side"] == "buy" else q.bid
        if o["type"] == "limit":
            lim = o["limit_price"]
            if (o["side"] == "buy" and px > lim) or (o["side"] == "sell" and px < lim):
                return                                  # rests until the market comes to it
        if o["type"] == "stop" and (px > o["stop_price"] if o["side"] == "sell" else px < o["stop_price"]):
            return                                      # waits for the trigger, then fills at the touch
        signed = o["qty"] if o["side"] == "buy" else -o["qty"]
        qty, avg = self.pos.get(o["symbol"], [0.0, 0.0])
        new = round(qty + signed, 10)
        if qty == 0 or np.sign(qty) == np.sign(signed):
            avg = (abs(qty) * avg + abs(signed) * px) / abs(new)
        elif np.sign(new) != np.sign(qty) and new != 0:
            avg = px                                   # flipped through zero
        self.pos[o["symbol"]] = [new, avg if new != 0 else 0.0]
        self.cash -= signed * px
        o.update(status="filled", filled_qty=o["qty"], avg_fill_price=px)
