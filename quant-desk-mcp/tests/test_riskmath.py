import math

import numpy as np
import pytest

from quantdesk import riskmath as rm


def test_tail_constants():
    assert rm.Z99 == pytest.approx(2.3263, abs=1e-4)
    assert rm.ES975_FACTOR == pytest.approx(2.3378, abs=1e-4)   # ES97.5 sits next to VaR99


def test_ewma_matches_hand_calculation():
    R = np.array([[0.01, 0.00], [-0.02, 0.01], [0.03, -0.01]])
    lam = 0.9
    w = np.array([lam**2, lam, 1.0]) * (1 - lam)
    w /= w.sum()
    expected = sum(wi * np.outer(r, r) for wi, r in zip(w, R))
    assert np.allclose(rm.ewma_cov(R, lam), expected)


def test_risk_contributions_sum_to_sigma():
    rng = np.random.default_rng(0)
    A = rng.standard_normal((4, 4))
    cov = A @ A.T * 1e-4
    x = np.array([30_000, -10_000, 25_000, 5_000.0])
    r = rm.parametric_risk(list("ABCD"), x, cov)
    assert sum(r.contributions.values()) == pytest.approx(r.sigma)
    assert r.var99 == pytest.approx(rm.Z99 * r.sigma)


def test_historical_var_agrees_with_parametric_on_normal_data():
    rng = np.random.default_rng(1)
    R = rng.normal(0, 0.01, (200_000, 1))
    h = rm.historical_risk(["A"], np.array([100_000.0]), R, rm.ewma_cov(R[-500:]))
    assert h.var99 == pytest.approx(rm.Z99 * 1_000, rel=0.03)
    assert h.es975 == pytest.approx(rm.ES975_FACTOR * 1_000, rel=0.03)


def test_vol_target_and_impact():
    # 2% daily vol, $100 stock, 0.2% of $250k budget: 500 / 2 = 250 shares
    assert rm.vol_target_qty(100, 0.02, 250_000, 0.002) == pytest.approx(250)
    # 1% of ADV at 2% daily vol: 2% * sqrt(0.01) = 20 bps, plus 1 bp half spread
    assert rm.impact_bps(10_000, 1_000_000, 0.02, 1.0) == pytest.approx(21.0)
    assert math.isinf(rm.impact_bps(1, 0, 0.02, 1.0))


def test_drawdown():
    assert rm.drawdown(92, 100) == pytest.approx(0.08)
    assert rm.drawdown(110, 100) == 0.0
