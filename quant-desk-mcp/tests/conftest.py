import datetime as dt

import pytest

from quantdesk import Desk, Policy
from quantdesk.brokers import PaperBroker, SyntheticMarket

# Tuesday 10:30 in New York
T0 = dt.datetime(2026, 12, 8, 15, 30, tzinfo=dt.timezone.utc).timestamp()


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def policy(tmp_path):
    p = Policy()
    p.desk.state_dir = str(tmp_path / "state")
    return p


@pytest.fixture
def market():
    return SyntheticMarket(seed=7)


@pytest.fixture
def broker(market):
    return PaperBroker(market, cash=250_000)


@pytest.fixture
def desk(policy, broker, clock):
    return Desk(policy, broker, clock=clock)


def fill(desk, symbol, side, qty, approver="ops"):
    """Preview, approve if needed, submit. Returns the submit result."""
    pv = desk.preview(symbol, side, qty)
    assert pv["ok"], pv
    if pv["status"] == "pending_approval":
        desk.decide(pv["ticket_id"], True, approver)
    r = desk.submit(pv["ticket_id"])
    assert r["ok"], r
    desk.clock.advance(31)          # step past the duplicate window
    return r
