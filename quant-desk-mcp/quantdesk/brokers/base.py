"""The broker interface. Four adapters ship: paper, Alpaca REST, any MCP broker, and your own."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np


@dataclass
class Quote:
    symbol: str
    bid: float
    ask: float

    @property
    def mid(self) -> float:
        return 0.5 * (self.bid + self.ask)

    @property
    def spread_bps(self) -> float:
        return (self.ask - self.bid) / self.mid * 1e4 if self.mid > 0 else float("inf")


@dataclass
class Position:
    symbol: str
    qty: float
    avg_price: float
    price: float

    @property
    def notional(self) -> float:
        return self.qty * self.price


@dataclass
class Account:
    equity: float
    cash: float
    sod_equity: float | None = None   # start of day equity, when the broker knows it


@dataclass
class Bars:
    closes: np.ndarray
    volumes: np.ndarray

    @property
    def adv(self) -> float:
        v = self.volumes[-20:]
        return float(np.mean(v)) if len(v) else 0.0


@dataclass
class OrderRequest:
    symbol: str
    side: str                 # buy | sell
    qty: float
    type: str = "market"      # market | limit
    limit_price: float | None = None
    tif: str = "day"
    client_order_id: str | None = None

    @property
    def signed_qty(self) -> float:
        return self.qty if self.side == "buy" else -self.qty


@dataclass
class OrderResult:
    id: str
    status: str
    filled_qty: float = 0.0
    avg_fill_price: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class BrokerError(RuntimeError):
    pass


class Broker(Protocol):
    name: str

    def account(self) -> Account: ...
    def positions(self) -> dict[str, Position]: ...
    def quote(self, symbol: str) -> Quote: ...
    def history(self, symbol: str, days: int) -> Bars: ...
    def submit(self, order: OrderRequest) -> OrderResult: ...
    def cancel(self, order_id: str) -> bool: ...
    def open_orders(self) -> list[dict[str, Any]]: ...
