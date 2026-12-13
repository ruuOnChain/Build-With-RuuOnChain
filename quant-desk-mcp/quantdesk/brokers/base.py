"""The broker interface. Implement `Broker` and the desk can stand in front of it.

Seven methods are required. `find_order` is optional and strongly advised: it is
how the desk finds out what happened to an order whose reply never arrived.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np


@dataclass
class Quote:
    symbol: str
    bid: float
    ask: float
    ts: float | None = None       # exchange time of the quote, unix seconds, when known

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
    dates: list[str] | None = None    # ISO dates, oldest first, when the source knows them

    @property
    def adv(self) -> float:
        v = self.volumes[-20:]
        return float(np.mean(v)) if len(v) else 0.0


@dataclass
class OrderRequest:
    symbol: str
    side: str                 # buy | sell
    qty: float
    type: str = "market"      # market | limit | stop
    limit_price: float | None = None
    stop_price: float | None = None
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


@dataclass
class WorkingOrder:
    """An order resting at the broker. The desk counts it as if it will fill."""

    id: str
    symbol: str
    side: str
    remaining: float
    price: float | None = None
    client_order_id: str | None = None

    @property
    def signed(self) -> float:
        return self.remaining if self.side == "buy" else -self.remaining

    @classmethod
    def parse(cls, row: dict[str, Any]) -> WorkingOrder:
        if row.get("qty") is None:
            raise BrokerError(f"open order {row.get('id')} has no quantity, so its risk cannot be counted")
        left = float(row["qty"]) - float(row.get("filled_qty") or 0)
        px = row.get("limit_price") or row.get("stop_price")
        return cls(str(row["id"]), row["symbol"], row["side"], max(left, 0.0), float(px) if px else None,
                   row.get("client_order_id"))


class BrokerError(RuntimeError):
    """The broker said no. Nothing was executed."""


class BrokerUncertain(BrokerError):
    """No clear answer: the order may or may not be live. Never resend on this one."""


class Broker(Protocol):
    name: str

    def account(self) -> Account: ...
    def positions(self) -> dict[str, Position]: ...
    def quote(self, symbol: str) -> Quote: ...
    def history(self, symbol: str, days: int) -> Bars: ...
    def submit(self, order: OrderRequest) -> OrderResult: ...
    def cancel(self, order_id: str) -> bool: ...
    def open_orders(self) -> list[dict[str, Any]]: ...
