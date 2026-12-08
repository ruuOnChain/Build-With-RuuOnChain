"""Paper broker on a simulated market. Fills at the touch, tracks cash, positions and P&L."""

from __future__ import annotations

import csv
import uuid
from pathlib import Path
from typing import Any

import numpy as np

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
                 seed: int = 7, spread_bps: float = 2.0):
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

    def quote(self, symbol: str) -> Quote:
        if symbol not in self.last:
            raise BrokerError(f"no market data for {symbol}")
        mid = self.last[symbol]
        half = mid * self.spread_bps / 2e4
        return Quote(symbol, round(mid - half, 4), round(mid + half, 4))

    def history(self, symbol: str, days: int) -> Bars:
        if symbol not in self.closes:
            raise BrokerError(f"no history for {symbol}")
        return Bars(self.closes[symbol][-(days + 1):], self.volumes[symbol][-(days + 1):])

    def move(self, pct: dict[str, float]) -> None:
        """Move live prices, e.g. {"TECH_A": -0.06}. Use it to rehearse a shock."""
        for s, p in pct.items():
            self.last[s] *= 1.0 + p


class CsvMarket(SyntheticMarket):
    """Your own data: one CSV per symbol with columns date, close, volume (oldest first)."""

    def __init__(self, folder: str | Path, spread_bps: float = 2.0):
        self.spread_bps = spread_bps
        self.closes, self.volumes = {}, {}
        for p in sorted(Path(folder).glob("*.csv")):
            with open(p) as f:
                rows = list(csv.DictReader(f))
            self.closes[p.stem.upper()] = np.array([float(r["close"]) for r in rows])
            self.volumes[p.stem.upper()] = np.array([float(r.get("volume") or 0) for r in rows])
        self.symbols = list(self.closes)
        self.last = {s: float(c[-1]) for s, c in self.closes.items()}


class PaperBroker:
    name = "paper"

    def __init__(self, market: SyntheticMarket | None = None, cash: float = 250_000.0):
        self.market = market or SyntheticMarket()
        self.cash = cash
        self.pos: dict[str, list[float]] = {}         # symbol -> [qty, avg_price]
        self.orders: dict[str, dict[str, Any]] = {}
        self.by_client_id: dict[str, str] = {}

    # reads -------------------------------------------------------------
    def quote(self, symbol: str) -> Quote:
        return self.market.quote(symbol)

    def history(self, symbol: str, days: int) -> Bars:
        return self.market.history(symbol, days)

    def positions(self) -> dict[str, Position]:
        return {s: Position(s, q, a, self.market.last[s]) for s, (q, a) in self.pos.items() if q != 0}

    def account(self) -> Account:
        self._match()
        equity = self.cash + sum(p.notional for p in self.positions().values())
        return Account(equity=equity, cash=self.cash)

    def open_orders(self) -> list[dict[str, Any]]:
        self._match()
        return [o for o in self.orders.values() if o["status"] == "open"]

    # writes ------------------------------------------------------------
    def submit(self, order: OrderRequest) -> OrderResult:
        if order.client_order_id and order.client_order_id in self.by_client_id:   # idempotent retry
            o = self.orders[self.by_client_id[order.client_order_id]]
            return OrderResult(o["id"], o["status"], o["filled_qty"], o["avg_fill_price"], o)
        oid = uuid.uuid4().hex[:12]
        o = {"id": oid, "symbol": order.symbol, "side": order.side, "qty": order.qty, "type": order.type,
             "limit_price": order.limit_price, "status": "open", "filled_qty": 0.0, "avg_fill_price": None,
             "client_order_id": order.client_order_id}
        self.orders[oid] = o
        if order.client_order_id:
            self.by_client_id[order.client_order_id] = oid
        self._try_fill(o)
        return OrderResult(oid, o["status"], o["filled_qty"], o["avg_fill_price"], o)

    def cancel(self, order_id: str) -> bool:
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
        signed = o["qty"] if o["side"] == "buy" else -o["qty"]
        qty, avg = self.pos.get(o["symbol"], [0.0, 0.0])
        new = qty + signed
        if qty == 0 or np.sign(qty) == np.sign(signed):
            avg = (abs(qty) * avg + abs(signed) * px) / abs(new)
        elif np.sign(new) != np.sign(qty) and new != 0:
            avg = px                                   # flipped through zero
        self.pos[o["symbol"]] = [new, avg if new != 0 else 0.0]
        self.cash -= signed * px
        o.update(status="filled", filled_qty=o["qty"], avg_fill_price=px)
