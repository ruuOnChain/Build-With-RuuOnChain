"""Strategies as data.

An agent describes a strategy with a small spec: a signal, a way to weight what
the signal picks, and a schedule. Nothing it writes is executed as code. The spec
is hashed, so a strategy that changes in any way is a new strategy and starts
again from the first gate.

The same function turns a spec into weights in a backtest, on paper and live. It
only ever receives prices up to the moment of the decision.

Add a signal of your own in three lines:

    from quantdesk.strategies import signal

    @signal("my_signal", {"lookback": 20})
    def my_signal(closes, p):          # closes: T x N, oldest first
        return closes[-1] / closes[-p["lookback"]] - 1

Installed packages can register signals through the `quantdesk.signals` entry point.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from importlib.metadata import entry_points

import numpy as np

from . import portfolio as pf

VOL_WINDOW = 60


@dataclass
class Signal:
    fn: Callable[[np.ndarray, dict[str, float]], np.ndarray]
    defaults: dict[str, float]
    doc: str


SIGNALS: dict[str, Signal] = {}


def signal(name: str, defaults: dict[str, float]):
    """Register a signal. Positive scores are longs, negative are shorts, zero is no position."""
    def deco(fn):
        SIGNALS[name] = Signal(fn, defaults, (fn.__doc__ or "").strip().split("\n")[0])
        return fn
    return deco


@signal("buy_and_hold", {})
def _hold(closes, p):
    """Always long everything. The benchmark every other signal has to beat."""
    return np.ones(closes.shape[1])


@signal("momentum", {"lookback": 120, "skip": 5})
def _momentum(closes, p):
    """Return over `lookback` days, leaving out the last `skip` days."""
    return closes[-1 - p["skip"]] / closes[-1 - p["lookback"]] - 1


@signal("trend", {"fast": 20, "slow": 100})
def _trend(closes, p):
    """Fast moving average against slow moving average."""
    return closes[-p["fast"]:].mean(0) / closes[-p["slow"]:].mean(0) - 1


@signal("breakout", {"lookback": 60})
def _breakout(closes, p):
    """Where price sits in its range: +1 at the high, -1 at the low."""
    w = closes[-p["lookback"]:]
    hi, lo = w.max(0), w.min(0)
    return np.where(hi > lo, 2 * (closes[-1] - lo) / np.where(hi > lo, hi - lo, 1) - 1, 0.0)


@signal("mean_reversion", {"lookback": 10})
def _reversion(closes, p):
    """Buys what fell below its recent average, in standard deviations."""
    w = closes[-p["lookback"]:]
    sd = w.std(0)
    return np.where(sd > 0, (w.mean(0) - closes[-1]) / np.where(sd > 0, sd, 1), 0.0)


@signal("low_vol", {"lookback": 60})
def _low_vol(closes, p):
    """Prefers the calmest names."""
    return 1 / np.maximum(np.diff(np.log(closes[-p["lookback"] - 1:]), axis=0).std(0), 1e-9)


def load_plugins() -> list[str]:
    """Import signal packages. Plugins are code you installed, so they run with your permissions."""
    names = []
    for ep in entry_points(group="quantdesk.signals"):
        ep.load()
        names.append(ep.name)
    return names


@dataclass
class StrategySpec:
    name: str
    universe: list[str]
    signal: str = "momentum"
    params: dict[str, float] = field(default_factory=dict)
    weighting: str = "inverse_vol"
    top: int | None = None                # keep only the strongest scores
    long_only: bool = True
    max_weight: float = 0.35              # per name; what the cap cuts off stays in cash
    target_vol: float | None = None       # annualized; scales exposure down, never above max_gross
    max_gross: float = 1.0
    rebalance_days: int = 5

    def __post_init__(self):
        self.universe = sorted({s.upper() for s in self.universe})
        if self.signal not in SIGNALS:
            raise ValueError(f"unknown signal {self.signal!r}, choose from {sorted(SIGNALS)}")
        known = SIGNALS[self.signal].defaults
        if set(self.params) - set(known):
            raise ValueError(f"unknown params for {self.signal}: {sorted(set(self.params) - set(known))}, knows {sorted(known)}")
        self.params = {**known, **self.params}
        for k, v in self.params.items():
            if isinstance(known[k], int):
                if v != int(v) or not 0 <= v <= 1000:
                    raise ValueError(f"{k} must be a whole number of days from 0 to 1000")
                self.params[k] = int(v)
        if any(self.params.get(k, 2) < 2 for k in ("lookback", "fast", "slow")):
            raise ValueError("lookback windows need at least 2 days")
        if self.params.get("fast", 0) >= self.params.get("slow", 10**9):
            raise ValueError("fast must be shorter than slow")
        if self.params.get("skip", 0) >= self.params.get("lookback", 10**9):
            raise ValueError("skip must be shorter than lookback")
        if self.weighting not in pf.METHODS:
            raise ValueError(f"weighting must be one of {pf.METHODS}")
        if not self.universe:
            raise ValueError("universe is empty")
        if not 0 < self.max_weight <= 1 or not 0 < self.max_gross <= 3:
            raise ValueError("max_weight must be in (0, 1] and max_gross in (0, 3]")
        if self.rebalance_days < 1 or (self.top is not None and self.top < 1):
            raise ValueError("rebalance_days and top must be at least 1")
        if self.target_vol is not None and not 0 < self.target_vol < 2:
            raise ValueError("target_vol is annualized, for example 0.10")

    @property
    def id(self) -> str:
        body = {k: v for k, v in asdict(self).items() if k != "name"}      # a new name is not a new strategy
        return "S" + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:8].upper()

    @property
    def warmup(self) -> int:
        """Closes needed before the first decision."""
        return int(max([VOL_WINDOW, *self.params.values()])) + 2


def target_weights(spec: StrategySpec, closes: np.ndarray, periods_per_year: int = 252) -> np.ndarray:
    """Weights to hold next, from closes up to now. Cash is whatever the weights leave out."""
    n = closes.shape[1]
    if len(closes) < spec.warmup:
        raise ValueError(f"{spec.name} needs {spec.warmup} closes, got {len(closes)}")
    score = np.asarray(SIGNALS[spec.signal].fn(closes, spec.params), dtype=float)
    if score.shape != (n,):
        raise ValueError(f"signal {spec.signal} must return one score per symbol")
    score = np.nan_to_num(score, nan=0.0, posinf=0.0, neginf=0.0)
    if spec.long_only:
        score = np.maximum(score, 0)
    pick = np.flatnonzero(score)
    if spec.top is not None:
        pick = pick[np.argsort(-np.abs(score[pick]), kind="stable")[:spec.top]]
    w = np.zeros(n)
    if not len(pick):
        return w
    R = np.diff(np.log(closes[-VOL_WINDOW - 1:, pick]), axis=0)
    w[pick] = np.minimum(pf.build(spec.weighting, R), spec.max_weight) * np.sign(score[pick])
    w *= spec.max_gross
    if spec.target_vol:
        vol = float((w[pick] @ pf.shrunk_cov(R) @ w[pick] * periods_per_year) ** 0.5)
        w *= min(1.0, spec.target_vol / vol) if vol > 0 else 0.0
    return w
