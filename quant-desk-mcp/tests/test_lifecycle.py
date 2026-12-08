from conftest import fill


def test_ticket_expires(desk, clock):
    pv = desk.preview("BOND_A", "buy", 10)
    clock.advance(121)
    r = desk.submit(pv["ticket_id"])
    assert not r["ok"] and r["status"] == "expired"


def test_submit_is_idempotent(desk, broker):
    tid = desk.preview("BOND_A", "buy", 10)["ticket_id"]
    first, second = desk.submit(tid), desk.submit(tid)
    assert first["ok"] and second["note"] == "already sent"
    assert len(broker.orders) == 1 and broker.positions()["BOND_A"].qty == 10


def test_ticket_id_is_the_broker_idempotency_key(desk, broker):
    tid = desk.preview("BOND_A", "buy", 10)["ticket_id"]
    desk.submit(tid)
    assert next(iter(broker.orders.values()))["client_order_id"] == tid


def test_approval_flow(desk, broker):
    pv = desk.preview("TECH_A", "buy", 130)            # about $23k, above the $20k line
    assert pv["status"] == "pending_approval"
    assert desk.submit(pv["ticket_id"])["status"] == "pending_approval"
    assert broker.orders == {}                         # nothing reached the broker
    assert desk.decide(pv["ticket_id"], True, "ops")["status"] == "approved"
    r = desk.submit(pv["ticket_id"])
    assert r["ok"] and r["filled_qty"] == 130


def test_rejected_ticket_never_trades(desk, broker):
    pv = desk.preview("TECH_A", "buy", 130)
    desk.decide(pv["ticket_id"], False, "ops")
    assert desk.submit(pv["ticket_id"])["status"] == "rejected" and broker.orders == {}


def test_checks_run_again_at_submit(desk):
    pv = desk.preview("BOND_A", "buy", 10)
    desk.halt("news", by="agent")
    r = desk.submit(pv["ticket_id"])
    assert r["status"] == "blocked_on_recheck" and r["failed"][0]["name"] == "kill_switch"


def test_daily_loss_breaker_halts_and_allows_only_reductions(desk, market):
    fill(desk, "TECH_A", "buy", 130)
    fill(desk, "CHIP_A", "buy", 180)
    fill(desk, "TECH_B", "buy", 55)
    market.move({"TECH_A": -0.08, "CHIP_A": -0.08, "TECH_B": -0.08})
    s = desk.status()
    assert s["halted"]["by"] == "breaker" and "daily loss" in s["halted"]["reason"]
    blocked = desk.preview("BANK_A", "buy", 10)
    assert {c["name"] for c in blocked["failed"]} >= {"kill_switch", "daily_loss"}
    out = desk.preview("CHIP_A", "sell", 90)
    assert out["ok"] and out["pro_forma"]["reducing"]
    assert desk.submit(out["ticket_id"])["ok"]


def test_drawdown_breaker(desk, market, policy, clock):
    policy.limits.max_daily_loss_pct = 1.0             # isolate the drawdown stop
    fill(desk, "CHIP_A", "buy", 190)
    market.move({"CHIP_A": 0.10})
    desk.status()                                      # sets the peak
    clock.advance(86_400)                              # next day, new start of day mark
    market.move({"CHIP_A": -0.75})
    s = desk.status()
    assert s["halted"]["by"] == "breaker" and "drawdown" in s["halted"]["reason"]


def test_flatten_closes_everything_and_stays_halted(desk):
    fill(desk, "TECH_A", "buy", 50)
    fill(desk, "BOND_A", "buy", 100)
    r = desk.flatten("end of test")
    assert r["halted"] and all(o["ok"] for o in r["orders"])
    s = desk.status()
    assert s["positions"] == {} and s["halted"]
    assert desk.resume("ops")["resumed"] and desk.status()["halted"] is None
