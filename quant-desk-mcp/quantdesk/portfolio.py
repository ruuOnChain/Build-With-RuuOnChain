"""Portfolio construction in plain numpy. Every function returns weights that sum to one.

Expected returns are the weak input in any optimizer, so the methods here either
ignore them (inverse vol, minimum variance, risk parity, HRP) or shrink them
toward the market (Black-Litterman).
"""

from __future__ import annotations

import numpy as np

METHODS = ("equal", "inverse_vol", "min_variance", "risk_parity", "hrp")


def shrunk_cov(R: np.ndarray) -> np.ndarray:
    """Ledoit and Wolf (2004) shrinkage toward a scaled identity. Well conditioned even when T is close to N."""
    X = np.asarray(R, dtype=float)
    X = X - X.mean(axis=0)
    T, N = X.shape
    S = X.T @ X / T
    if N == 1:
        return S
    mu = np.trace(S) / N
    d2 = np.sum((S - mu * np.eye(N)) ** 2)
    if d2 == 0:
        return S
    b2 = sum(np.sum((np.outer(x, x) - S) ** 2) for x in X) / T**2
    shrink = min(b2, d2) / d2
    return shrink * mu * np.eye(N) + (1 - shrink) * S


def inverse_vol(cov: np.ndarray) -> np.ndarray:
    w = 1 / np.sqrt(np.diag(cov))
    return w / w.sum()


def _to_simplex(v: np.ndarray, cap: float) -> np.ndarray:
    """Closest point with sum one and 0 <= w <= cap, by bisection on the shift."""
    lo, hi = v.min() - 1.0, v.max()
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if np.clip(v - mid, 0, cap).sum() > 1 else (lo, mid)
    w = np.clip(v - hi, 0, cap)
    return w / w.sum()


def min_variance(cov: np.ndarray, cap: float = 1.0, steps: int = 5000) -> np.ndarray:
    """Long only minimum variance with a cap per name, by accelerated projected gradient."""
    n = len(cov)
    cap = max(cap, 1 / n)
    lr = 1 / np.linalg.eigvalsh(cov)[-1]
    w = y = np.full(n, 1 / n)
    t = 1.0
    for _ in range(steps):
        new = _to_simplex(y - lr * cov @ y, cap)
        t2 = (1 + (1 + 4 * t * t) ** 0.5) / 2
        y = new + (t - 1) / t2 * (new - w)
        done = np.abs(new - w).max() < 1e-12
        w, t = new, t2
        if done:
            break
    return w


def risk_parity(cov: np.ndarray, sweeps: int = 1000) -> np.ndarray:
    """Equal risk contribution: cyclical coordinate descent (Griveau-Billion, Richard, Roncalli 2013)."""
    n = len(cov)
    x = 1 / np.sqrt(np.diag(cov))
    for _ in range(sweeps):
        old = x.copy()
        sigma = (x @ cov @ x) ** 0.5
        for i in range(n):
            a = cov[i, i]
            b = cov[i] @ x - a * x[i]
            x[i] = (-b + (b * b + 4 * a * sigma / n) ** 0.5) / (2 * a)
            sigma = (x @ cov @ x) ** 0.5
        if np.abs(x - old).max() < 1e-12 * np.abs(x).max():
            break
    return x / x.sum()


def hrp(cov: np.ndarray) -> np.ndarray:
    """Hierarchical risk parity (Lopez de Prado 2016), single linkage."""
    n = len(cov)
    if n == 1:
        return np.ones(1)
    sd = np.sqrt(np.diag(cov))
    corr = np.clip(cov / np.outer(sd, sd), -1, 1)
    d = np.sqrt((1 - corr) / 2)
    D = np.sqrt(((d[:, None, :] - d[None, :, :]) ** 2).sum(-1))
    clusters = [[i] for i in range(n)]
    while len(clusters) > 1:                                   # merged in order, so the last list is the leaf order
        _, i, j = min((min(D[a, b] for a in A for b in B), i, i + 1 + k)
                      for i, A in enumerate(clusters) for k, B in enumerate(clusters[i + 1:]))
        merged = clusters[i] + clusters[j]
        clusters = [c for k, c in enumerate(clusters) if k not in (i, j)] + [merged]

    def cluster_var(ix: list[int]) -> float:
        sub = cov[np.ix_(ix, ix)]
        w = 1 / np.diag(sub)
        w = w / w.sum()
        return float(w @ sub @ w)

    w = np.ones(n)
    todo = [clusters[0]]
    while todo:
        c = todo.pop()
        if len(c) < 2:
            continue
        left, right = c[:len(c) // 2], c[len(c) // 2:]
        vl, vr = cluster_var(left), cluster_var(right)
        w[left] *= vr / (vl + vr)
        w[right] *= vl / (vl + vr)
        todo += [left, right]
    return w / w.sum()


def cap_weights(w: np.ndarray, cap: float) -> np.ndarray:
    """Clip to the cap and hand the excess to the names still below it, in proportion."""
    w = np.asarray(w, dtype=float).copy()
    if cap * len(w) < 1:
        raise ValueError(f"a {cap:.0%} cap on {len(w)} names cannot add up to 100%")
    for _ in range(len(w)):
        over = w > cap + 1e-12
        if not over.any():
            break
        extra = (w[over] - cap).sum()
        w[over] = cap
        room = w < cap - 1e-12
        if not room.any():
            break
        w[room] += extra * (w[room] / w[room].sum() if w[room].sum() > 0 else 1 / room.sum())
    return w


def build(method: str, R: np.ndarray, cap: float = 1.0) -> np.ndarray:
    if method not in METHODS:
        raise ValueError(f"method must be one of {METHODS}")
    n = R.shape[1]
    if method == "equal":
        return np.full(n, 1 / n)
    cov = shrunk_cov(R)
    if np.any(np.diag(cov) <= 0):
        raise ValueError("a symbol with no price movement cannot be risk weighted")
    if method == "min_variance":
        return min_variance(cov, cap)
    w = {"inverse_vol": inverse_vol, "risk_parity": risk_parity, "hrp": hrp}[method](cov)
    return cap_weights(w, cap)


def black_litterman(cov: np.ndarray, prior_w: np.ndarray, views: dict[int, tuple[float, float]], risk_aversion: float = 2.5,
                    tau: float = 0.05) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Blend views with the returns the prior weights imply. Same period as `cov`.

    views maps an asset index to (expected return, confidence between 0 and 1).
    Returns (implied prior returns, posterior returns, unconstrained weights).
    """
    pi = risk_aversion * cov @ prior_w
    if not views:
        return pi, pi, prior_w
    ix = list(views)
    P = np.eye(len(cov))[ix]
    q = np.array([views[i][0] for i in ix])
    conf = np.clip([views[i][1] for i in ix], 1e-6, 1 - 1e-6)
    base = np.diag(P @ (tau * cov) @ P.T)
    omega = np.diag(base * (1 - conf) / conf)                  # Idzorek style: 50% confidence weighs view and prior alike
    post = pi + tau * cov @ P.T @ np.linalg.solve(P @ (tau * cov) @ P.T + omega, q - P @ pi)
    return pi, post, np.linalg.solve(risk_aversion * cov, post)
