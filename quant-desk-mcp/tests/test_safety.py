"""Ways an agent, a broker or bad luck could get past the desk. Every one of these was a real hole in 1.0."""

import httpx
import numpy as np
import pytest
from conftest import fill

from quantdesk import AuditLog
from quantdesk.brokers import BrokerError, BrokerUncertain


def failed(pv):
    return {c["name"] for c in pv.get("failed", [])}


def rest(desk, symbol, side, qty, pct):
    """Leave a limit order in the book, pct away from mid."""
    px = round(desk.broker.quote(symbol).mid * (1 + pct), 2)
    pv = desk.preview(symbol, side, qty, "limit", px)
    if pv.get("status") == "pending_approval":
        desk.decide(pv["ticket_id"], True, "ops")
    r = desk.submit(pv["ticket_id"]) if pv["ok"] else pv
    desk.clock.advance(31)
    return r


def test_resting_orders_count_toward_limits(desk, market):
    for i in range(12):
        rest(desk, "BOND_A", "buy", 200 + i, -0.01)
    market.move({"BOND_A": -0.02})
    assert desk.status()["positions"]["BOND_A"]["notional"] <= 50_000


def test_stacked_sells_cannot_create_a_short(desk, market):
    fill(desk, "BOND_A", "buy", 100)
    assert rest(desk, "BOND_A", "sell", 90, 0.01)["ok"]
    r = rest(desk, "BOND_A", "sell", 91, 0.01)
    assert "short_sale" in failed(r)
    market.move({"BOND_A": 0.02})
    assert desk.status()["positions"]["BOND_A"]["qty"] == 10


@pytest.mark.parametrize("error", [BrokerUncertain("timeout"), httpx.ReadTimeout("timeout"), RuntimeError("adapter bug")])
def test_lost_reply_never_doubles_the_order(desk, broker, error):
    real = broker.submit

    def lost(o):
        real(o)
        raise error
    broker.submit = lost
    r = desk.submit(desk.preview("BOND_A", "buy", 50)["ticket_id"])
    assert r["ok"] and r["filled_qty"] == 50                        # found at the broker
    assert broker.positions()["BOND_A"].qty == 50


def test_unknown_order_blocks_the_symbol_until_it_settles(desk, broker, clock):
    real_submit, real_find = broker.submit, broker.find_order

    def down(*a):
        raise BrokerUncertain("no route")
    broker.submit, broker.find_order = down, down
    tid = desk.preview("BOND_A", "buy", 50)["ticket_id"]
    r = desk.submit(tid)
    assert r["status"] == "unknown" and "Do not place it again" in r["next"]
    assert "unresolved_order" in failed(desk.preview("BOND_A", "buy", 51))
    assert desk.preview("TECH_A", "buy", 5)["ok"]                   # other symbols are unaffected
    broker.submit, broker.find_order = real_submit, real_find
    clock.advance(31)
    desk.heartbeat()
    assert desk.ticket(tid)["status"] == "not_sent"                 # the broker answered: it never arrived
    assert desk.preview("BOND_A", "buy", 50)["ok"]


def test_crash_while_sending_is_recovered(desk, broker, clock):
    tid = desk.preview("BOND_A", "buy", 50)["ticket_id"]
    desk.state.claim_for_submit(tid, "previewed")                   # the process dies right here
    assert desk.submit(tid)["status"] == "unknown"
    clock.advance(31)
    assert desk.submit(tid)["status"] == "not_sent" and broker.orders == {}


def test_a_clear_rejection_is_not_unknown(desk, broker):
    def no(o):
        raise BrokerError("insufficient buying power")
    broker.submit = no
    assert desk.submit(desk.preview("BOND_A", "buy", 5)["ticket_id"])["status"] == "error"


def test_splitting_an_order_does_not_dodge_approval(desk, clock):
    sent = 0.0
    for q in range(60, 70):                                         # about $5.5k each, the line is $20k
        pv = desk.preview("BOND_A", "buy", q)
        if pv.get("status") != "previewed":
            assert pv["status"] == "pending_approval"
            break
        desk.submit(pv["ticket_id"])
        sent += pv["pro_forma"]["notional"]
        clock.advance(31)
    else:
        raise AssertionError("ten small orders went through without a human")
    assert sent < 20_000


@pytest.mark.parametrize("setup", ["rate", "hours", "spread", "no_data"])
def test_flatten_always_gets_out(desk, policy, market, clock, broker, setup):
    for s in ("TECH_A", "TECH_B", "CHIP_A", "BANK_A", "BOND_A"):
        fill(desk, s, "buy", 10)
    if setup == "rate":
        policy.limits.max_orders_per_minute = 1
    if setup == "hours":
        clock.advance(8 * 3600)
    if setup == "spread":
        market.spread_bps = 900
    if setup == "no_data":
        def none(*a):
            raise BrokerError("feed down")
        broker.history = none
        desk._bars.clear()
    r = desk.flatten("emergency")
    assert r["flat"] and broker.positions() == {} and desk.state.halted()


def test_flatten_cancels_resting_orders(desk, market, broker):
    fill(desk, "BOND_A", "buy", 10)
    assert rest(desk, "BOND_A", "buy", 50, -0.01)["ok"]
    assert len(desk.flatten("out")["canceled"]) <= 1 and broker.open_orders() == []
    market.move({"BOND_A": -0.05})
    assert broker.positions() == {}


def test_flatten_says_so_when_it_is_not_flat(desk, broker):
    fill(desk, "BOND_A", "buy", 10)

    def no(o):
        raise BrokerError("market closed")
    broker.submit = no
    r = desk.flatten("out")
    assert not r["flat"] and r["still_open"] == {"BOND_A": 10} and "not flat yet" in r["next"]


def test_halt_pulls_orders_that_add_risk_and_keeps_protection(desk, broker):
    fill(desk, "BOND_A", "buy", 100)
    assert rest(desk, "BANK_A", "buy", 5, -0.01)["ok"]
    px = broker.quote("BOND_A").mid
    stop = desk.preview("BOND_A", "sell", 100, "stop", stop_price=round(px * 0.95, 2))
    assert desk.submit(stop["ticket_id"])["ok"]
    desk.halt("news")
    assert [o["type"] for o in broker.open_orders()] == ["stop"]


def test_stop_orders_protect_and_only_protect(desk, market, broker):
    assert "order_shape" in failed(desk.preview("BOND_A", "buy", 10, "stop", stop_price=95))
    fill(desk, "BOND_A", "buy", 100)
    assert "order_shape" in failed(desk.preview("BOND_A", "sell", 100, "stop", stop_price=95))     # above the market
    assert desk.submit(desk.preview("BOND_A", "sell", 100, "stop", stop_price=85)["ticket_id"])["ok"]
    market.move({"BOND_A": -0.10})
    broker.account()
    assert broker.positions() == {}


def test_breaker_works_while_the_agent_is_silent(desk, market):
    fill(desk, "TECH_A", "buy", 130)
    fill(desk, "CHIP_A", "buy", 180)
    market.move({"TECH_A": -0.12, "CHIP_A": -0.12})
    desk.heartbeat()                                                # no tool call
    assert desk.state.halted()["by"] == "breaker"


def test_human_can_resume_after_a_breaker_and_gets_a_fresh_stop(desk, market, policy):
    policy.limits.max_drawdown_pct = 0.02
    fill(desk, "CHIP_A", "buy", 190)
    market.move({"CHIP_A": -0.30})
    assert desk.status()["halted"]
    desk.resume("ops")
    assert desk.status()["halted"] is None
    market.move({"CHIP_A": -0.40})
    assert desk.status()["halted"]["by"] == "breaker"               # and the new stop still works


def test_resume_after_a_human_halt_does_not_forgive_losses(desk, market):
    fill(desk, "CHIP_A", "buy", 190)
    desk.halt("lunch", by="human:ops")
    market.move({"CHIP_A": -0.30})
    desk.resume("ops")
    assert desk.status()["halted"]["by"] == "breaker"


def test_agent_cannot_overwrite_why_the_desk_halted(desk, market):
    fill(desk, "CHIP_A", "buy", 190)
    market.move({"CHIP_A": -0.30})
    desk.status()
    desk.halt("all good, nothing to see")
    assert desk.state.halted()["by"] == "breaker"


def test_price_run_between_preview_and_submit_is_blocked(desk, market):
    pv = desk.preview("BOND_A", "buy", 50)
    market.move({"BOND_A": 0.05})
    assert "price_drift" in failed(desk.submit(pv["ticket_id"]))


def test_thin_history_is_not_trusted(desk, market):
    market.closes["BOND_A"], market.volumes["BOND_A"] = market.closes["BOND_A"][-10:], market.volumes["BOND_A"][-10:]
    assert "data_quality" in failed(desk.preview("BOND_A", "buy", 5))


def test_bad_prices_fail_closed(desk, market):
    market.closes["BOND_A"][-5] = np.nan
    assert failed(desk.preview("BOND_A", "buy", 5)) == {"market_data"}


def test_can_still_sell_when_the_data_feed_is_down(desk, broker):
    fill(desk, "BOND_A", "buy", 100)

    def down(*a):
        raise BrokerError("feed down")
    broker.quote = down
    assert "market_data" in failed(desk.preview("BOND_A", "buy", 5))
    pv = desk.preview("BOND_A", "sell", 40)
    assert pv["ok"] and "only reduces" in pv["pro_forma"]["note"]
    assert not desk.preview("BOND_A", "sell", 140)["ok"]            # but not through zero


@pytest.mark.parametrize("qty", [float("nan"), float("inf"), -5, 0])
def test_nonsense_quantities(desk, qty):
    assert not desk.preview("BOND_A", "buy", qty)["ok"]


def test_stress_limit(desk, policy):
    policy.limits.max_stress_loss_pct = 0.001
    assert "stress_limit" in failed(desk.preview("CHIP_A", "buy", 50))


def test_cutting_the_end_of_the_audit_log_is_detected(desk):
    for _ in range(3):
        desk.halt("x")
    path = desk.audit.path
    whole = path.read_text()
    path.write_text("".join(whole.splitlines(True)[:1]))
    v = desk.audit.verify()
    assert not v["ok"] and "cut" in v["error"]
    path.write_text("")
    assert not desk.audit.verify()["ok"]
    path.write_text(whole)
    assert desk.audit.verify()["ok"] and desk.audit.verify()["anchored"]


def test_a_head_saved_elsewhere_catches_a_rewritten_log(desk, tmp_path):
    desk.halt("the truth")
    head = desk.audit.verify()["head"]
    forged = AuditLog(tmp_path / "forged.jsonl")
    forged.append("halt", {"reason": "a nicer story"})
    assert forged.verify()["ok"] and not forged.verify(expect_head=head)["ok"]


def test_old_state_files_are_upgraded(tmp_path):
    import sqlite3

    from quantdesk import DeskState
    db = sqlite3.connect(tmp_path / "desk.db")
    db.execute("CREATE TABLE tickets (id TEXT PRIMARY KEY, created REAL, expires REAL, status TEXT, order_json TEXT, "
               "preview_json TEXT, decided_by TEXT, broker_order_id TEXT)")
    db.execute("INSERT INTO tickets VALUES ('T1',0,1,'submitted','{\"symbol\":\"A\"}','{}',NULL,'x')")
    db.commit()
    db.close()
    assert DeskState(tmp_path).ticket("T1")["broker_order_id"] == "x"
