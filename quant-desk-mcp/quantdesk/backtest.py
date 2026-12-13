"""Backtests that are hard to fool.

Timing. A decision uses closes up to day t. It trades at the close of day t+1 and
first earns on day t+2. The strategy receives a slice of the past, so it cannot see ahead.

Cost. Every trade pays half the spread plus square root impact, sized on your capital.

Luck. Try enough strategies and one looks brilliant. The deflated Sharpe ratio
(Bailey and Lopez de Prado, 2014) asks whether the best of N tries beats what N
tries on noise would give. The desk supplies N from its own ledger of every
backtest it has run, so an agent cannot forget to mention the failures.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np

from .strategies import StrategySpec, target_weights

_N = NormalDist()
EULER = 0.5772156649015329


@dataclass
class Panel:
    symbols: list[str]
    closes: np.ndarray            # T x N
    adv: np.ndarray               # T x N, trailing 20 day average volume known on that day
    dates: list[str]


@dataclass
class Result:
    returns: np.ndarray           # daily, after costs, from the first day after warmup
    dates: list[str]
    turnover: float               # one way, per year, in multiples of equity
    cost: float                   # total cost as a share of starting capital
    weights: np.ndarray           # last target


def run(spec: StrategySpec, p: Panel, capital: float = 250_000.0, half_spread_bps: float = 2.0, impact: float = 1.0,
        periods_per_year: int = 252) -> Result:
    T, N = p.closes.shape
    start = spec.warmup - 1
    if T - start < 30:
        raise ValueError(f"{spec.name} needs {spec.warmup} days to warm up and leaves only {max(T - start, 0)} to test on")
    simple = p.closes[1:] / p.closes[:-1] - 1
    logs = np.log1p(simple)
    cash, h = capital, np.zeros(N)
    pending: np.ndarray | None = None
    last = np.zeros(N)
    equity, rets, traded, paid = capital, [], 0.0, 0.0
    for t in range(start, T):
        if t > start:
            h = h * (1 + simple[t - 1])
        if pending is not None:                               # decided yesterday, traded at today's close
            eq = cash + h.sum()
            trade = pending * eq - h
            sigma = logs[max(0, t - 60):t].std(0)
            shares = np.abs(trade) / p.closes[t]
            part = np.where(p.adv[t] > 0, shares / np.where(p.adv[t] > 0, p.adv[t], 1), 1.0)
            fee = float(np.sum(np.abs(trade) * (half_spread_bps / 1e4 + impact * sigma * np.sqrt(part))))
            h, cash = h + trade, cash - trade.sum() - fee
            traded += np.abs(trade).sum() / eq
            paid += fee
            pending = None
        now = cash + h.sum()
        if now <= 0:
            raise ValueError(f"{spec.name} lost all its capital on {p.dates[t]}")
        if t > start:
            rets.append(now / equity - 1)
        equity = now
        if (t - start) % spec.rebalance_days == 0:
            last = pending = target_weights(spec, p.closes[:t + 1].copy(), periods_per_year)
    years = len(rets) / periods_per_year
    return Result(np.array(rets), p.dates[start + 1:], traded / 2 / years, paid / capital, last)


# statistics ----------------------------------------------------------------
def sharpe(r: np.ndarray) -> float:
    """Per period, not annualized."""
    sd = r.std(ddof=1) if len(r) > 1 else 0.0
    return float(r.mean() / sd) if sd > 1e-15 else 0.0


def probabilistic_sharpe(r: np.ndarray, benchmark: float = 0.0) -> float:
    """Probability that the true Sharpe is above `benchmark`, allowing for skew and fat tails."""
    n, sr = len(r), sharpe(r)
    if n < 3 or r.std() < 1e-15:
        return 0.0
    z = (r - r.mean()) / r.std()
    skew, kurt = float((z**3).mean()), float((z**4).mean())
    var = max(1 - skew * sr + (kurt - 1) / 4 * sr * sr, 1e-12)
    return _N.cdf((sr - benchmark) * math.sqrt((n - 1) / var))


def expected_max_sharpe(trials: int, trial_var: float) -> float:
    """Best Sharpe to expect from `trials` strategies with no skill at all."""
    if trials < 2:
        return 0.0
    return math.sqrt(trial_var) * ((1 - EULER) * _N.inv_cdf(1 - 1 / trials) + EULER * _N.inv_cdf(1 - 1 / (trials * math.e)))


def deflated_sharpe(r: np.ndarray, trial_sharpes: list[float]) -> tuple[float, float]:
    """(probability the edge is real, the Sharpe luck alone would reach).

    The spread of trial Sharpes is floored at its sampling error, so a ledger full
    of near copies does not make the hurdle disappear.
    """
    n = len(trial_sharpes)
    var = max(float(np.var(trial_sharpes, ddof=1)) if n > 1 else 0.0, 1 / max(len(r) - 1, 1))
    hurdle = expected_max_sharpe(n, var)
    return probabilistic_sharpe(r, hurdle), hurdle


def stats(r: np.ndarray, periods_per_year: int = 252) -> dict[str, float]:
    curve = np.concatenate([[1.0], np.cumprod(1 + r)])
    dd = float((1 - curve / np.maximum.accumulate(curve)).max())
    years = len(r) / periods_per_year
    cagr = float(curve[-1] ** (1 / years) - 1)
    down = float(np.sqrt(np.mean(np.minimum(r, 0) ** 2)))
    f = math.sqrt(periods_per_year)
    return {"cagr": round(cagr, 4), "vol": round(float(r.std(ddof=1)) * f, 4), "sharpe": round(sharpe(r) * f, 3),
            "sortino": round(float(r.mean()) / down * f, 3) if down > 0 else 0.0, "max_drawdown": round(dd, 4),
            "calmar": round(cagr / dd, 3) if dd > 0 else 0.0, "worst_day": round(float(r.min()), 4),
            "hit_rate": round(float((r > 0).mean()), 4), "days": len(r)}


def overfit_probability(M: np.ndarray, blocks: int = 8) -> float:
    """Probability of backtest overfitting by combinatorially symmetric cross validation.

    M holds one column of daily returns per configuration. For every way to split
    the days in half, take the winner on one half and see where it ranks on the other.
    The answer is how often the winner lands in the bottom half.
    """
    parts = np.array_split(np.arange(len(M)), blocks)
    bad = total = 0
    for pick in itertools.combinations(range(blocks), blocks // 2):
        ins = np.concatenate([parts[i] for i in pick])
        out = np.concatenate([parts[i] for i in range(blocks) if i not in pick])
        best = int(np.argmax([sharpe(c) for c in M[ins].T]))
        oos = np.array([sharpe(c) for c in M[out].T])
        rank = ((oos < oos[best]).sum() + 0.5 * ((oos == oos[best]).sum() - 1) + 1) / (len(oos) + 1)
        bad += rank <= 0.5
        total += 1
    return bad / total


def walk_forward(runs: dict[str, np.ndarray], folds: int = 4) -> dict:
    """Choose on the past, score on the next stretch, roll forward.

    `runs` maps a configuration id to its daily returns on the same days. The
    weights behind them are point in time, so slicing the returns is fair.
    """
    ids = list(runs)
    M = np.column_stack([runs[i] for i in ids])
    parts = np.array_split(np.arange(len(M)), folds + 1)
    if min(len(x) for x in parts) < 20:
        raise ValueError("not enough history for this many folds")
    oos, picks = [], []
    for k in range(1, folds + 1):
        train = M[:parts[k][0]]
        best = int(np.argmax([sharpe(c) for c in train.T]))
        oos.append(M[parts[k], best])
        picks.append({"fold": k, "picked": ids[best], "in_sample_sharpe": sharpe(train[:, best]), "out_of_sample_sharpe": sharpe(oos[-1])})
    return {"oos": np.concatenate(oos), "folds": picks, "matrix": M}
