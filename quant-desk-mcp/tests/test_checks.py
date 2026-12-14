import datetime as dt
import math

from conftest import fill

from quantdesk.checks import ALL


def failed(pv):
    return {c["name"] for c in pv.get("failed", [])}


def test_clean_order_passes_every_check(desk):
    pv = desk.preview("BOND_A", "buy", 50)
    assert pv["ok"] and pv["checks_passed"] == pv["checks_total"] == len(ALL)
    assert pv["status"] == "previewed" and pv["ticket_id"].startswith("T") and len(pv["ticket_id"]) == 9


def test_universe(desk, policy):
    policy.allow = ["TECH_A"]
    assert failed(desk.preview("BOND_A", "buy", 1)) == {"universe"}
    policy.allow, policy.block = [], ["TECH_A"]
    assert failed(desk.preview("TECH_A", "buy", 1)) == {"universe"}


def test_unknown_symbol_is_a_clean_rejection(desk):
    pv = desk.preview("NOPE", "buy", 1)
    assert not pv["ok"] and failed(pv) == {"market_data"}


def test_order_notional_and_headroom(desk, broker):
    pv = desk.preview("TECH_B", "buy", 100)            # about $42k against a $25k cap
    assert "order_notional" in failed(pv)
    mid = broker.quote("TECH_B").mid
    assert pv["max_qty_within_limits"] == math.floor(25_000 / mid)


def test_position_cap_uses_share_of_equity(desk, policy):
    policy.limits.max_position_pct = 0.05              # 5% of $250k = $12.5k
    pv = desk.preview("BOND_A", "buy", 150)            # about $13.5k
    assert failed(pv) == {"position_limit"}


def test_short_sales(desk, policy):
    assert failed(desk.preview("BANK_A", "sell", 10)) == {"short_sale"}
    policy.limits.allow_short = True
    assert desk.preview("BANK_A", "sell", 10)["ok"]


def test_price_band(desk, broker):
    mid = broker.quote("TECH_A").mid
    assert failed(desk.preview("TECH_A", "buy", 10, "limit", round(mid * 1.05, 2))) == {"price_band"}
    assert desk.preview("TECH_A", "buy", 10, "limit", round(mid * 1.001, 2))["ok"]


def test_limit_order_needs_price(desk):
    assert "order_shape" in failed(desk.preview("TECH_A", "buy", 10, "limit", None))


def test_hours(desk, clock):
    clock.t = dt.datetime(2026, 12, 12, 15, 30, tzinfo=dt.UTC).timestamp()   # Saturday
    assert failed(desk.preview("BOND_A", "buy", 10)) == {"trading_hours"}


def test_overnight_session_wraps_midnight(desk, policy, clock):
    policy.hours.sessions = [["20:00", "04:00"]]
    clock.t = dt.datetime(2026, 12, 8, 7, 0, tzinfo=dt.UTC).timestamp()      # Tue 02:00 NY, opened Mon
    assert desk.preview("BOND_A", "buy", 10)["ok"]
    clock.t = dt.datetime(2026, 12, 7, 7, 0, tzinfo=dt.UTC).timestamp()      # Mon 02:00 NY, opened Sun
    assert failed(desk.preview("BOND_A", "buy", 10)) == {"trading_hours"}


def test_var_limit_blocks_new_risk_but_not_reductions(desk, policy):
    fill(desk, "CHIP_A", "buy", 150)
    policy.limits.max_var99_pct = 0.001                # $250
    assert "var_limit" in failed(desk.preview("TECH_A", "buy", 50))
    assert desk.preview("CHIP_A", "sell", 50)["ok"]


def test_gross_exposure(desk, policy):
    fill(desk, "BOND_A", "buy", 200)
    policy.limits.max_gross_exposure = 0.08
    assert "gross_exposure" in failed(desk.preview("BOND_A", "buy", 50))


def test_liquidity(desk, market):
    market.volumes["BOND_A"][:] = 2_000                # thin name: 50 shares is 2.5% of ADV
    assert failed(desk.preview("BOND_A", "buy", 50)) == {"liquidity"}


def test_quote_quality(desk, market):
    market.spread_bps = 80                             # a wide quote also costs 40 bps to cross
    assert failed(desk.preview("BOND_A", "buy", 10)) == {"quote_quality", "cost_limit"}


def test_cost_limit(desk, market):
    market.volumes["CHIP_A"][:] = 20_000               # 190 shares is about 1% of a thin ADV
    pv = desk.preview("CHIP_A", "buy", 190)
    assert "cost_limit" in failed(pv)                  # 3% daily vol * sqrt(0.0095) is about 29 bps + spread


def test_risk_budget(desk):
    fill(desk, "BOND_A", "buy", 100)
    fill(desk, "BANK_A", "buy", 40)
    pv = desk.preview("CHIP_A", "buy", 190)            # third name, but it would carry most of the risk
    assert failed(pv) == {"risk_budget"}
    assert desk.preview("CHIP_A", "buy", 30)["ok"]


def test_rate_limit_and_duplicates(desk, policy, clock):
    policy.limits.max_orders_per_minute = 3
    for q in (1, 2, 3):
        r = desk.submit(desk.preview("BOND_A", "buy", q)["ticket_id"])
        assert r["ok"]
        clock.advance(1)
    assert failed(desk.preview("BOND_A", "buy", 4)) == {"rate_limit"}
    clock.advance(60)
    assert desk.submit(desk.preview("BOND_A", "buy", 5)["ticket_id"])["ok"]
    assert failed(desk.preview("BOND_A", "buy", 5)) == {"duplicate"}
    assert desk.preview("BOND_A", "buy", 6)["ok"]
