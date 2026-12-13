"""Risk math the desk runs before every order. Pure numpy, no hidden state.

Conventions
  x      dollar exposure per symbol (qty * price), signed
  R      T x N matrix of daily log returns, oldest row first
  Sigma  N x N daily covariance of returns
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np

_N = NormalDist()
Z99 = _N.inv_cdf(0.99)                        # 2.3263
Z975 = _N.inv_cdf(0.975)                      # 1.9600
ES975_FACTOR = _N.pdf(Z975) / 0.025           # 2.3378, so ES97.5 sits right next to VaR99


def log_returns(closes: np.ndarray) -> np.ndarray:
    closes = np.asarray(closes, dtype=float)
    return np.diff(np.log(closes), axis=0)


def ewma_cov(R: np.ndarray, lam: float = 0.94) -> np.ndarray:
    """RiskMetrics covariance: zero mean, weights (1 - lam) lam^k, newest row weighted most."""
    R = np.asarray(R, dtype=float)
    if R.ndim == 1:
        R = R[:, None]
    T = R.shape[0]
    w = (1 - lam) * lam ** np.arange(T)[::-1]   # oldest gets the smallest weight
    w = w / w.sum()
    return (R * w[:, None]).T @ R


@dataclass
class PortfolioRisk:
    sigma: float                 # one day dollar volatility
    var99: float                 # one day 99% VaR, dollars, positive number
    es975: float                 # one day 97.5% expected shortfall, dollars
    contributions: dict[str, float]   # dollar risk contribution per symbol, sums to sigma
    method: str


def parametric_risk(symbols: list[str], x: np.ndarray, cov: np.ndarray) -> PortfolioRisk:
    x = np.asarray(x, dtype=float)
    var_p = float(x @ cov @ x)
    sigma = var_p ** 0.5
    if sigma == 0.0:
        rc = {s: 0.0 for s in symbols}
    else:
        marginal = cov @ x / sigma            # d sigma / d x_i
        rc = {s: float(xi * mi) for s, xi, mi in zip(symbols, x, marginal)}
    return PortfolioRisk(sigma, Z99 * sigma, ES975_FACTOR * sigma, rc, "parametric")


def historical_risk(symbols: list[str], x: np.ndarray, R: np.ndarray, cov: np.ndarray) -> PortfolioRisk:
    """Full revaluation over the lookback window: P&L_t = sum_i x_i (e^{r_ti} - 1)."""
    x = np.asarray(x, dtype=float)
    pnl = (np.expm1(np.asarray(R, dtype=float))) @ x
    var99 = float(-np.quantile(pnl, 0.01))
    cut = np.quantile(pnl, 0.025)
    es = float(-pnl[pnl <= cut].mean())
    base = parametric_risk(symbols, x, cov)
    return PortfolioRisk(base.sigma, max(var99, 0.0), max(es, 0.0), base.contributions, "historical")


def vol_target_qty(price: float, sigma_daily: float, equity: float, budget_pct: float) -> float:
    """Shares whose one day dollar vol equals budget_pct of equity."""
    if sigma_daily <= 0 or price <= 0:
        return 0.0
    return budget_pct * equity / (sigma_daily * price)


def impact_bps(qty: float, adv: float, sigma_daily: float, half_spread_bps: float, y: float = 1.0) -> float:
    """Expected cost in bps: half spread plus square root impact Y * sigma * sqrt(Q / ADV)."""
    if adv <= 0:
        return float("inf")
    return half_spread_bps + y * sigma_daily * (abs(qty) / adv) ** 0.5 * 1e4


def drawdown(equity: float, peak: float) -> float:
    return 0.0 if peak <= 0 else max(0.0, 1.0 - equity / peak)


def crisis_loss(x: np.ndarray, sigmas: np.ndarray, vol_multiple: float = 2.0) -> float:
    """99% loss when vol rises by `vol_multiple` and diversification is gone.

    With every correlation working against you, sigma_p is the plain sum of |x_i| sigma_i.
    It is an upper bound on parametric VaR at the stressed vols, for any correlation matrix.
    """
    return float(Z99 * vol_multiple * np.sum(np.abs(x) * np.asarray(sigmas, dtype=float)))


def kupiec(breaches: int, n: int, p: float = 0.01) -> float:
    """p-value of Kupiec's proportion of failures test. Small means the VaR model is miscalibrated."""
    if n == 0:
        return 1.0
    def ll(q: float) -> float:
        a = 0.0 if breaches == 0 else breaches * math.log(q)
        b = 0.0 if breaches == n else (n - breaches) * math.log(1 - q)
        return a + b
    lr = max(0.0, -2 * (ll(p) - ll(breaches / n)))
    return math.erfc(math.sqrt(lr / 2))                       # chi square with one degree of freedom
