import numpy as np
import pytest
from conftest import fill

from quantdesk import Lab, StrategySpec
from quantdesk import backtest as bt
from quantdesk import portfolio as pf
from quantdesk import riskmath as rm
from quantdesk.brokers import PaperBroker, SyntheticMarket
from quantdesk.strategies import SIGNALS, target_weights

UNI = ["TECH_A", "TECH_B", "CHIP_A", "BANK_A", "BOND_A", "GOLD_A"]


@pytest.fixture
def lab(desk, policy):
    policy.allow = UNI
    desk.broker = PaperBroker(SyntheticMarket(seed=7, days=1000))
    return Lab(desk)


@pytest.fixture
def cov():
    rng = np.random.default_rng(1)
    A = rng.normal(size=(400, 5)) @ rng.normal(size=(5, 5)) * 0.01
    return np.cov(A.T)


# backtest ------------------------------------------------------------------
@pytest.mark.parametrize("name", sorted(SIGNALS))
@pytest.mark.parametrize("weighting", pf.METHODS)
def test_the_future_cannot_change_a_past_decision(lab, name, weighting):
    p = lab.panel(UNI)
    spec = StrategySpec("x", UNI, name, weighting=weighting, rebalance_days=20)
    full = bt.run(spec, p).returns
    cut = 400
    q = bt.Panel(p.symbols, p.closes.copy(), p.adv, p.dates)
    q.closes[cut:] *= np.random.default_rng(0).uniform(0.5, 1.5, q.closes[cut:].shape)
    n = cut - spec.warmup                                          # returns earned before the future was rewritten
    np.testing.assert_array_equal(full[:n], bt.run(spec, q).returns[:n])


def test_trades_one_day_after_the_decision():
    """Flat, then one jump. A backtest that trades on the bar it looks at would catch the jump."""
    T = 200
    c = np.full((T, 1), 100.0) * np.exp(np.random.default_rng(0).normal(0, 1e-4, (T, 1)).cumsum(0))
    c[150:] *= 1.5
    p = bt.Panel(["A"], c, np.full((T, 1), 1e12), [str(i) for i in range(T)])
    spec = StrategySpec("x", ["A"], "breakout", {"lookback": 10}, max_weight=1.0, rebalance_days=1)
    r = bt.run(spec, p, half_spread_bps=0, impact=0)
    i = r.dates.index("150")
    held_before = target_weights(spec, c[:149])[0]                 # decided on day 148, traded on day 149
    assert r.returns[i] == pytest.approx(held_before * (c[150, 0] / c[149, 0] - 1), abs=1e-3)
    assert abs(r.returns[i + 1]) < 0.01                            # bought at the close after the jump, so no jump


def test_buy_and_hold_matches_arithmetic():
    c = np.exp(np.random.default_rng(3).normal(0, 0.01, (300, 1)).cumsum(0)) * 50
    p = bt.Panel(["A"], c, np.full((300, 1), 1e15), [str(i) for i in range(300)])
    spec = StrategySpec("x", ["A"], "buy_and_hold", max_weight=1.0, rebalance_days=1000)
    r = bt.run(spec, p, half_spread_bps=0, impact=0)
    assert np.prod(1 + r.returns) == pytest.approx(c[-1, 0] / c[spec.warmup, 0], rel=1e-9)


def test_costs_reduce_returns(lab):
    p, spec = lab.panel(UNI), StrategySpec("x", UNI, "mean_reversion", rebalance_days=1)
    free, paid = bt.run(spec, p, half_spread_bps=0, impact=0), bt.run(spec, p, half_spread_bps=10)
    assert np.prod(1 + paid.returns) < np.prod(1 + free.returns) and paid.cost > 0


def test_sharpe_statistics():
    r = np.random.default_rng(0).normal(0.001, 0.01, 1000)
    psr = bt.probabilistic_sharpe(r)
    assert 0.9 < psr < 1
    one, h1 = bt.deflated_sharpe(r, [bt.sharpe(r)])
    many, h100 = bt.deflated_sharpe(r, list(np.random.default_rng(1).normal(0, 0.03, 100)))
    assert one == psr and h1 == 0 and h100 > 0.05 and many < one


def test_deflated_sharpe_is_not_fooled_by_luck():
    """Best of 50 random strategies, many times over. It should rarely look real."""
    rng = np.random.default_rng(5)
    naive = honest = 0
    for _ in range(200):
        M = rng.normal(0, 0.01, (500, 50))
        s = [bt.sharpe(c) for c in M.T]
        best = M[:, int(np.argmax(s))]
        naive += bt.probabilistic_sharpe(best) > 0.95
        honest += bt.deflated_sharpe(best, s)[0] > 0.95
    assert naive > 150 and honest < 15


def test_overfit_probability():
    rng = np.random.default_rng(2)
    noise = rng.normal(0, 0.01, (800, 10))
    skill = noise.copy()
    skill[:, 3] += 0.003
    assert bt.overfit_probability(skill) < 0.05 < 0.3 < np.mean([bt.overfit_probability(rng.normal(0, 0.01, (800, 10))) for _ in range(8)])


# gates ---------------------------------------------------------------------
def test_every_backtest_is_counted_once(lab):
    a = lab.create(name="a", universe=UNI)["strategy_id"]
    lab.backtest(a)
    lab.backtest(a)
    assert len(lab.desk.state.trials()) == 1
    assert lab.create(name="another name", universe=UNI)["strategy_id"] == a        # renaming is not a fresh start
    lab.walk_forward(a, {"lookback": [60, 90, 120]})
    assert len(lab.desk.state.trials()) == 3                                        # 120 is the original


def test_noise_does_not_pass_the_gates(lab):
    s = lab.create(name="a", universe=UNI)["strategy_id"]
    lab.backtest(s)
    lab.walk_forward(s, {"lookback": [40, 60, 90, 120, 200]})
    r = lab.promote(s)
    assert not r["ok"] and r["stage"] == "draft"


def test_stages_and_the_human_gate(lab, policy, clock):
    policy.gates.min_dsr, policy.gates.min_oos_sharpe, policy.gates.min_paper_days = 0.0, -9, 5
    policy.gates.require_approved, policy.gates.max_backtest_drawdown = True, 1
    d = lab.desk
    assert "strategy_gate" in {c["name"] for c in d.preview("BOND_A", "buy", 10)["failed"]}
    s = lab.create(name="a", universe=UNI)["strategy_id"]
    assert not lab.promote(s)["ok"]
    lab.backtest(s)
    lab.walk_forward(s, {"lookback": [60, 120]})
    assert not d.preview("BOND_A", "buy", 10, strategy_id=s)["ok"]
    assert lab.promote(s)["stage"] == "paper"
    for q in range(10, 15):
        pv = d.preview("BOND_A", "buy", q, strategy_id=s)
        assert pv["ok"] and d.submit(pv["ticket_id"])["ok"]
        clock.advance(31)
    assert not lab.promote(s, human=True, by="ops")["ok"]                           # too early
    clock.advance(6 * 86_400)
    assert lab.gate(s)["passes"]
    assert not lab.promote(s)["ok"]                                                 # the agent cannot
    assert lab.promote(s, human=True, by="ops")["stage"] == "live"
    policy.broker = {"kind": "alpaca", "paper": False}
    clock.t -= 6 * 86_400
    assert d.preview("BOND_A", "buy", 20, strategy_id=s)["ok"]


@pytest.mark.parametrize("bad", [{"signal": "x"}, {"params": {"lookbak": 3}}, {"params": {"lookback": 1}}, {"params": {"lookback": 2.5}},
                                 {"params": {"skip": 300}}, {"weighting": "best"}, {"universe": []}, {"max_weight": 0},
                                 {"rebalance_days": 0}, {"target_vol": 12}, {"max_gross": 9}])
def test_bad_specs_are_rejected(bad):
    with pytest.raises(ValueError):
        StrategySpec(**{"name": "x", "universe": UNI, **bad})


def test_target_vol_and_caps(lab):
    c = lab.panel(UNI).closes
    w = target_weights(StrategySpec("x", UNI, "buy_and_hold", max_weight=0.25, target_vol=0.05), c)
    vol = float((w @ pf.shrunk_cov(np.diff(np.log(c[-61:]), axis=0)) @ w * 252) ** 0.5)
    assert vol == pytest.approx(0.05, rel=1e-6) and w.max() <= 0.25
    short = target_weights(StrategySpec("x", UNI, "momentum", long_only=False), c)
    assert short.min() < 0 < short.max() and np.abs(short).sum() <= 1 + 1e-9


# portfolios ----------------------------------------------------------------
def test_risk_parity_equalizes_risk(cov):
    w = pf.risk_parity(cov)
    rc = w * (cov @ w)
    assert w.sum() == pytest.approx(1) and np.allclose(rc / rc.sum(), 0.2, atol=1e-6)


def test_min_variance_beats_everything_else(cov):
    w = pf.min_variance(cov)
    rng = np.random.default_rng(0)
    best = min(x @ cov @ x for x in rng.dirichlet(np.ones(5) * 0.5, 5000))
    assert w @ cov @ w <= best + 1e-12 and w.sum() == pytest.approx(1) and w.min() >= 0
    assert pf.min_variance(cov, cap=0.25).max() <= 0.25 + 1e-9


def test_hrp_on_uncorrelated_assets_is_inverse_variance():
    v = np.array([1.0, 2.0, 4.0, 8.0])
    assert np.allclose(pf.hrp(np.diag(v)), (1 / v) / (1 / v).sum())


def test_black_litterman_moves_toward_the_view(cov):
    prior = np.full(5, 0.2)
    pi, same, w0 = pf.black_litterman(cov, prior, {})
    assert np.allclose(pi, same) and np.allclose(w0, prior)
    _, post, _ = pf.black_litterman(cov, prior, {2: (pi[2] + 0.01, 0.5)})
    assert post[2] == pytest.approx(pi[2] + 0.005)                                  # half confidence, half way
    _, sure, _ = pf.black_litterman(cov, prior, {2: (pi[2] + 0.01, 1.0)})
    assert sure[2] == pytest.approx(pi[2] + 0.01, rel=1e-3)


def test_cap_is_enforced():
    assert np.allclose(pf.cap_weights(np.array([0.7, 0.2, 0.1]), 0.5), [0.5, 1 / 3, 1 / 6])
    with pytest.raises(ValueError):
        pf.cap_weights(np.array([0.5, 0.5]), 0.4)


# risk and reports ----------------------------------------------------------
def test_crisis_loss_bounds_var():
    rng = np.random.default_rng(0)
    for _ in range(50):
        A = rng.normal(size=(4, 4))
        c = A @ A.T
        x = rng.normal(size=4)
        assert rm.crisis_loss(x, np.sqrt(np.diag(c)), 1.0) >= rm.parametric_risk(list("abcd"), x, c).var99 - 1e-9


def test_kupiec():
    assert rm.kupiec(5, 500) == pytest.approx(1.0)
    assert rm.kupiec(15, 500) < 0.01 and rm.kupiec(0, 500) < 0.01


def test_var_validation_and_stress(lab):
    with pytest.raises(ValueError, match="flat"):
        lab.validate_var()
    fill(lab.desk, "TECH_A", "buy", 100)
    v = lab.validate_var()
    assert v["days"] == 500 and 0 <= v["breaches"] < 30
    s = lab.stress({"tech_a": -0.2, "NOPE": -0.5})["scenarios"]
    assert s["your_shock"]["pnl"] == pytest.approx(-3600) and s["your_shock"]["not_held"] == ["NOPE"]
    assert s["gap_10pct"]["pnl"] == pytest.approx(-1800)


def test_rebalance_reaches_the_target_and_then_rests(lab, policy, clock):
    policy.limits.max_order_notional = policy.limits.approval_notional = 1e6
    policy.limits.max_position_notional = 1e6
    d = lab.desk
    fill(d, "CHIP_A", "buy", 50)
    plan = lab.rebalance({"BOND_A": 0.15, "GOLD_A": 0.10})
    assert [o["symbol"] for o in plan["orders"]] == ["CHIP_A", "BOND_A", "GOLD_A"]  # sells first
    for o in plan["orders"]:
        assert d.submit(d.preview(o["symbol"], o["side"], o["qty"])["ticket_id"])["ok"]
        clock.advance(31)
    assert lab.rebalance({"BOND_A": 0.15, "GOLD_A": 0.10})["orders"] == []
    with pytest.raises(ValueError, match="caps gross"):
        lab.rebalance({"BOND_A": 5})


def test_research_tools(lab):
    a = lab.analyze("tech_a")
    assert a["days"] == 1000 and 0 <= a["rsi14"] <= 100
    s = lab.screen("momentum", [*UNI, "NOPE"], top=3)
    assert len(s["ranked"]) == 3 and "NOPE" in s["skipped"] and s["ranked"][0]["score"] >= s["ranked"][1]["score"]
    assert -1 <= lab.regime()["avg_correlation_60d"] <= 1


def test_brief_and_execution_report(lab):
    assert "Trading live" in lab.brief() and lab.execution_report()["fills"] == 0
    fill(lab.desk, "TECH_A", "buy", 100)
    lab.desk.preview("TECH_A", "buy", 120, thesis="momentum")
    assert lab.execution_report()["slippage_bps"] == pytest.approx(1.0, abs=0.05)   # half of a 2 bps spread
    text = lab.brief()
    assert "Waiting for a human" in text and "momentum" in text
