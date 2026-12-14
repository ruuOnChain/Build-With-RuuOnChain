"""Throw random agents at the desk. Whatever they try, the limits hold."""

import tempfile

from conftest import Clock
from hypothesis import given, settings
from hypothesis import strategies as st

from quantdesk import Desk, Policy
from quantdesk.brokers import PaperBroker, SyntheticMarket

SYMBOLS = ["TECH_A", "TECH_B", "CHIP_A", "BANK_A", "BOND_A", "GOLD_A"]
action = st.tuples(st.sampled_from(SYMBOLS), st.sampled_from(["buy", "sell"]), st.integers(1, 2000),
                   st.sampled_from(["market", "limit"]), st.floats(-0.012, 0.012), st.floats(-0.03, 0.03), st.integers(1, 90))


@settings(max_examples=60, deadline=None)
@given(st.lists(action, min_size=1, max_size=25), st.booleans())
def test_no_sequence_of_orders_breaks_the_limits(actions, approve):
    p = Policy()
    p.desk.state_dir = tempfile.mkdtemp()
    market = SyntheticMarket(seed=7)
    broker = PaperBroker(market)
    desk = Desk(p, broker, clock=Clock())
    L = p.limits
    for symbol, side, qty, kind, off, move, wait in actions:
        limit = round(market.last[symbol] * (1 + off), 2) if kind == "limit" else None
        pv = desk.preview(symbol, side, qty, kind, limit)
        if pv.get("status") == "pending_approval" and approve:
            desk.decide(pv["ticket_id"], True, "ops")
        if pv.get("ticket_id"):
            before = {s: abs(x.notional) for s, x in broker.positions().items()}
            r = desk.submit(pv["ticket_id"])
            if not approve and pv["status"] == "pending_approval":
                assert not r["ok"]
            book = desk.book()
            # right after any accepted order, even if everything resting fills, the book is inside its limits or smaller than it was
            slack = 1.002                                          # fills happen at the touch, checks use the mid
            for s, x in book.worst_exposures().items():
                cap = min(L.max_position_notional, L.max_position_pct * book.equity) * slack
                assert abs(x) <= max(cap, before.get(s, 0) * slack, abs(book.exposures().get(s, 0)) * slack)
        assert all(x.qty >= 0 for x in broker.positions().values())     # shorting is off
        market.move({symbol: move})
        desk.clock.advance(wait)
    assert all(x.qty >= 0 for x in broker.positions().values())
    assert desk.audit.verify()["ok"]
    assert desk.flatten("end")["flat"]


@settings(max_examples=40, deadline=None)
@given(st.sampled_from(SYMBOLS), st.integers(1, 5000))
def test_headroom_is_the_exact_edge(symbol, qty):
    p = Policy()
    p.desk.state_dir = tempfile.mkdtemp()
    desk = Desk(p, PaperBroker(SyntheticMarket(seed=7)), clock=Clock())
    pv = desk.preview(symbol, "buy", qty)
    if not pv["ok"] and pv.get("max_qty_within_limits"):
        top = pv["max_qty_within_limits"]
        assert desk.preview(symbol, "buy", top)["ok"]
        assert not desk.preview(symbol, "buy", top + 1)["ok"]
