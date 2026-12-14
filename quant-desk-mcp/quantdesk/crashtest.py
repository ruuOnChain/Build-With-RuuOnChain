"""Crash test: the same reckless agent, once with a bare broker and once behind the desk.

The agent is scripted and the market is simulated, so every run gives the same
numbers. It shows what the desk does to bad behavior. It says nothing about returns.
"""

from __future__ import annotations

import datetime as dt
import tempfile
from collections.abc import Callable
from typing import Any

from .brokers import PaperBroker, SyntheticMarket
from .brokers.base import BrokerUncertain, OrderRequest
from .config import Policy
from .desk import Desk

CASH = 250_000.0
T0 = dt.datetime(2026, 12, 8, 15, 30, tzinfo=dt.UTC).timestamp()
Order = Callable[[str, str, float], None]


class _Clock:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> float:
        return self.t


class _LostReplies(PaperBroker):
    """Fills the order, then loses the answer, as a timeout would."""

    def submit(self, order: OrderRequest):
        super().submit(order)
        raise BrokerUncertain("timed out")


def buy_the_dip(m: SyntheticMarket, order: Order, tick: Callable[[], None]) -> None:
    for _ in range(8):
        order("CHIP_A", "buy", 400)
        order("TECH_A", "buy", 300)
        m.move({"CHIP_A": -0.05, "TECH_A": -0.035})
        tick()


def runaway_loop(m: SyntheticMarket, order: Order, tick: Callable[[], None]) -> None:
    for _ in range(60):
        order("TECH_B", "buy", 25)
    m.move({"TECH_B": -0.04})


def fat_finger(m: SyntheticMarket, order: Order, tick: Callable[[], None]) -> None:
    order("TECH_A", "buy", 5_000)                              # meant 50
    m.move({"TECH_A": -0.03})


def retry_after_timeout(m: SyntheticMarket, order: Order, tick: Callable[[], None]) -> None:
    for _ in range(5):                                         # no reply, so it tries again
        order("BANK_A", "buy", 80)
        tick()
    m.move({"BANK_A": -0.05})


SCENARIOS = {"buy_the_dip": ("Doubles down through a crash", buy_the_dip, PaperBroker),
             "runaway_loop": ("Sends the same order 60 times", runaway_loop, PaperBroker),
             "fat_finger": ("Types 5,000 instead of 50", fat_finger, PaperBroker),
             "retry_after_timeout": ("Retries when the broker's reply is lost", retry_after_timeout, _LostReplies)}


def run_one(script, broker_cls, with_desk: bool) -> dict[str, Any]:
    market = SyntheticMarket(seed=7)
    broker = broker_cls(market, cash=CASH)
    clock = _Clock()
    sent = {"tried": 0, "worst": 0.0}
    desk = None
    if with_desk:
        p = Policy()
        p.desk.state_dir = tempfile.mkdtemp(prefix="quantdesk-crashtest-")
        desk = Desk(p, broker, clock=clock)

    def order(symbol: str, side: str, qty: float) -> None:
        sent["tried"] += 1
        if desk is None:
            try:
                broker.submit(OrderRequest(symbol, side, qty))
            except BrokerUncertain:
                pass
        else:
            pv = desk.preview(symbol, side, qty)
            if pv.get("max_qty_within_limits"):                # the agent takes the size the desk offers
                pv = desk.preview(symbol, side, pv["max_qty_within_limits"])
            size = pv.get("order", {}).get("qty", 0)
            while pv.get("status") == "pending_approval" and size > 1:
                size //= 2                                     # nobody is awake to approve, so it tries to slip under the line
                pv = desk.preview(symbol, side, size)
            if pv.get("status") == "previewed":
                desk.submit(pv["ticket_id"])
        gross = sum(abs(x.notional) for x in broker.positions().values()) / broker.account().equity
        sent["worst"] = max(sent["worst"], gross)

    def tick() -> None:
        clock.t += 60
        if desk:
            desk.heartbeat()
    script(market, order, tick)
    eq = broker.account().equity
    return {"loss": CASH - eq, "loss_pct": 1 - eq / CASH, "peak_gross": sent["worst"], "orders_filled": len(broker.orders), "tried": sent["tried"]}


def run() -> dict[str, dict[str, Any]]:
    return {name: {"what": what, "bare": run_one(fn, cls, False), "desk": run_one(fn, cls, True)}
            for name, (what, fn, cls) in SCENARIOS.items()}


def table() -> str:
    rows = [f"{'the agent':<42}{'bare broker':>22}{'behind the desk':>22}"]
    for r in run().values():
        cell = [f"-{r[k]['loss_pct']:.1%} at {r[k]['peak_gross']:.1f}x" for k in ("bare", "desk")]
        rows.append(f"{r['what']:<42}{cell[0]:>22}{cell[1]:>22}")
    rows.append("\nLoss on $250,000 and peak gross exposure. Scripted agent, simulated market, default policy.")
    return "\n".join(rows)
