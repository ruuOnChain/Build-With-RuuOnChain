"""The research side of the desk: look, test, build, and earn the right to trade.

A strategy moves draft -> paper -> live. Each step has a gate with numbers the
desk computes itself, and the last one belongs to a human.
"""

from __future__ import annotations

import hashlib
import itertools
import math
from dataclasses import asdict
from typing import Any

import numpy as np

from . import backtest as bt
from . import portfolio as pf
from . import riskmath as rm
from .brokers.base import Bars, BrokerError
from .desk import Desk, _r
from .edgar import Edgar
from .strategies import SIGNALS, StrategySpec, load_plugins, target_weights

HISTORY = 2520               # ask for ten years, use what the source has
MAX_GRID = 60


class Lab:
    def __init__(self, desk: Desk, edgar: Edgar | None = None):
        self.desk = desk
        self.edgar = edgar or Edgar()
        self._hist: dict[tuple[str, str], Bars] = {}
        load_plugins()

    @property
    def ppy(self) -> int:
        return self.desk.policy.risk.periods_per_year

    # data ----------------------------------------------------------------
    def history(self, symbol: str) -> Bars:
        key = (symbol, self.desk.today())
        if key not in self._hist:
            b = self.desk.broker.history(symbol, HISTORY)
            if len(b.closes) < 3 or not np.all(np.isfinite(b.closes)) or np.any(b.closes <= 0):
                raise BrokerError(f"unusable price history for {symbol}")
            self._hist = {k: v for k, v in self._hist.items() if k[1] == key[1]}
            self._hist[key] = b
        return self._hist[key]

    def panel(self, symbols: list[str]) -> bt.Panel:
        symbols = [s.upper() for s in symbols]
        bars = [self.history(s) for s in symbols]
        if all(b.dates for b in bars):
            dates = sorted(set.intersection(*(set(b.dates) for b in bars)))
            ix = [_index(b.dates, dates) for b in bars]
        else:
            T = min(len(b.closes) for b in bars)
            dates = [f"day {i + 1}" for i in range(T)]
            ix = [np.arange(len(b.closes) - T, len(b.closes)) for b in bars]
        if len(dates) < 3:
            raise ValueError(f"no shared history across {', '.join(symbols)}")
        closes = np.column_stack([b.closes[i] for b, i in zip(bars, ix)])
        vol = np.column_stack([b.volumes[i] for b, i in zip(bars, ix)])
        total = np.cumsum(np.vstack([np.zeros(len(symbols)), vol]), axis=0)
        n = np.minimum(np.arange(1, len(dates) + 1), 20)
        adv = (total[1:] - total[np.arange(1, len(dates) + 1) - n]) / n[:, None]
        return bt.Panel(symbols, closes, adv, dates)

    def _universe(self, symbols: list[str] | None) -> list[str]:
        out = [s.upper() for s in symbols or self.desk.policy.allow]
        if not out:
            raise ValueError("pass symbols, or set [universe] allow in the policy")
        return sorted(set(out))

    # research ------------------------------------------------------------
    def analyze(self, symbol: str) -> dict[str, Any]:
        symbol = symbol.upper()
        b = self.history(symbol)
        c = b.closes
        r = np.diff(np.log(c))
        f = math.sqrt(self.ppy)
        delta = np.diff(c[-15:])
        up, down = delta[delta > 0].sum(), -delta[delta < 0].sum()
        vol20 = r[-20:].std(ddof=1) * f
        roll = np.array([r[i - 20:i].std(ddof=1) * f for i in range(20, len(r) + 1)])
        sma = {f"sma{n}": _r(c[-n:].mean(), 4) for n in (20, 50, 200) if len(c) >= n}
        return {"symbol": symbol, "last_close": _r(c[-1], 4), "as_of": b.dates[-1] if b.dates else None, "days": len(c),
                "returns": {k: _r(c[-1] / c[-1 - n] - 1, 4) for k, n in
                            (("1d", 1), ("1w", 5), ("1m", 21), ("3m", 63), ("6m", 126), ("1y", self.ppy)) if len(c) > n},
                "vol_20d": _r(vol20, 4), "vol_percentile": _r((roll <= vol20).mean(), 2) if len(roll) else None,
                "rsi14": _r(100 * up / (up + down), 1) if up + down > 0 else 50.0, **sma,
                "above_sma200": bool(c[-1] > c[-200:].mean()) if len(c) >= 200 else None,
                "from_high": _r(c[-1] / c[-self.ppy:].max() - 1, 4), "adv": _r(b.adv),
                "skew": _r(_moment(r, 3), 2), "kurtosis": _r(_moment(r, 4), 2)}

    def screen(self, signal: str = "momentum", symbols: list[str] | None = None, params: dict | None = None,
               top: int = 10) -> dict[str, Any]:
        uni, skipped = self._universe(symbols), {}
        spec = StrategySpec("screen", uni, signal, params or {})
        rows = []
        for s in uni:
            try:
                c = self.history(s).closes
                if len(c) < spec.warmup:
                    raise ValueError(f"needs {spec.warmup} days, has {len(c)}")
                score = float(np.ravel(SIGNALS[signal].fn(c[:, None], spec.params))[0])
                vol = float(np.diff(np.log(c[-61:])).std(ddof=1) * math.sqrt(self.ppy))
                rows.append({"symbol": s, "score": _r(score, 4), "vol_annual": _r(vol, 4), "last_close": _r(c[-1], 4)})
            except (BrokerError, ValueError) as e:
                skipped[s] = str(e)
        rows.sort(key=lambda r: -r["score"])
        return {"signal": signal, "params": spec.params, "about": SIGNALS[signal].doc, "ranked": rows[:top], "skipped": skipped}

    def regime(self, symbols: list[str] | None = None) -> dict[str, Any]:
        """Trend, volatility and correlation of an equal weight basket, against its own history."""
        p = self.panel(self._universe(symbols))
        R = np.diff(np.log(p.closes), axis=0)
        if len(R) < 120:
            raise ValueError("a regime reading needs at least 120 days")
        basket = R.mean(1)
        level = np.exp(np.cumsum(basket))
        f = math.sqrt(self.ppy)
        roll = np.array([basket[i - 20:i].std(ddof=1) * f for i in range(20, len(basket) + 1)])
        vol_pct = float((roll <= roll[-1]).mean())
        n = R.shape[1]

        def avg_corr(X: np.ndarray) -> float | None:
            return _r((np.corrcoef(X.T).sum() - n) / (n * (n - 1)), 3) if n > 1 else None
        up = bool(level[-1] > level[-100:].mean())
        label = ("rising" if up else "falling") + (", stressed" if vol_pct > 0.8 else ", calm" if vol_pct < 0.4 else ", normal vol")
        C = np.corrcoef(R[-60:].T) if n > 1 else np.ones((1, 1))
        pairs = sorted(((_r(C[i, j], 2), p.symbols[i], p.symbols[j]) for i in range(n) for j in range(i + 1, n)), reverse=True)
        return {"label": label, "basket": p.symbols, "above_100d_average": up, "vol_20d": _r(roll[-1], 4), "vol_percentile": _r(vol_pct, 2),
                "avg_correlation_60d": avg_corr(R[-60:]), "avg_correlation_full": avg_corr(R),
                "most_correlated": [{"pair": [a, b], "corr": c} for c, a, b in pairs[:3]],
                "least_correlated": [{"pair": [a, b], "corr": c} for c, a, b in pairs[::-1][:3]]}

    # risk ----------------------------------------------------------------
    def stress(self, shocks: dict[str, float] | None = None) -> dict[str, Any]:
        """What bad days do to the book you hold now."""
        b = self.desk.book()
        x = b.worst_exposures()
        x = {s: v for s, v in x.items() if v}
        if not x:
            return {"equity": _r(b.equity), "note": "flat book, nothing to stress"}
        syms = sorted(x)
        v = np.array([x[s] for s in syms])
        p = self.panel(syms)
        out: dict[str, Any] = {}

        def add(name: str, pnl: float, what: str, **more) -> None:
            out[name] = {"pnl": _r(pnl), "pct_of_equity": _r(pnl / b.equity, 4), "what": what, **more}
        for k in (1, 5, 20):
            if len(p.closes) > k:
                pnl = (p.closes[k:] / p.closes[:-k] - 1) @ v
                i = int(pnl.argmin())
                add(f"worst_{k}d_in_history", float(pnl[i]), f"the worst {k} day move in the data, replayed on today's book",
                    ended=p.dates[i + k])
        add("gap_10pct", -0.10 * float(np.abs(v).sum()), "every position gaps 10% against you")
        add("crisis", -self.desk.crisis_loss(x), "99% loss with vol doubled and no diversification, the number the desk limits")
        if shocks:
            s = {k.upper(): float(z) for k, z in shocks.items()}
            if any(z <= -1 for z in s.values()):
                raise ValueError("a shock is a return, for example -0.15 for a 15% fall")
            add("your_shock", sum(x.get(k, 0.0) * z for k, z in s.items()), f"your scenario: {s}",
                not_held=sorted(set(s) - set(x)))
        cap = self.desk.policy.limits.max_stress_loss_pct
        return {"equity": _r(b.equity), "crisis_limit_pct": cap, "scenarios": out, "counts_resting_orders": bool(b.working)}

    def validate_var(self, days: int = 500) -> dict[str, Any]:
        """Was yesterday's VaR right? Forecast every past day for today's book and count the breaches."""
        b = self.desk.book()
        x = {s: v for s, v in b.exposures().items() if v}
        if not x:
            raise ValueError("flat book, there is no VaR to test")
        syms = sorted(x)
        v = np.array([x[s] for s in syms])
        R = np.diff(np.log(self.panel(syms).closes), axis=0)
        window, lam = self.desk.policy.risk.lookback_days, self.desk.policy.risk.ewma_lambda
        start = max(self.desk.policy.risk.min_history, len(R) - days)
        if len(R) - start < 50:
            raise ValueError("needs at least 50 test days after the warmup")
        hit = 0
        for t in range(start, len(R)):
            past = R[max(0, t - window):t]
            risk = rm.parametric_risk(syms, v, rm.ewma_cov(past, lam))
            var = rm.historical_risk(syms, v, past, rm.ewma_cov(past, lam)).var99 \
                if self.desk.policy.risk.var_method == "historical" else risk.var99
            hit += float(np.expm1(R[t]) @ v) < -var
        n = len(R) - start
        pv = rm.kupiec(hit, n)
        return {"method": self.desk.policy.risk.var_method, "days": n, "breaches": hit, "expected": _r(0.01 * n, 1),
                "breach_rate": _r(hit / n, 4), "kupiec_p_value": _r(pv, 4),
                "verdict": "consistent with 99% coverage" if pv >= 0.05 else
                           ("VaR is too low, losses exceed it too often" if hit > 0.01 * n else "VaR is too conservative")}

    # construction --------------------------------------------------------
    def optimize(self, symbols: list[str] | None = None, method: str = "risk_parity", max_weight: float = 1.0,
                 views: dict[str, dict[str, float]] | None = None) -> dict[str, Any]:
        syms = self._universe(symbols)
        p = self.panel(syms)
        need = self.desk.policy.risk.min_history
        R = np.diff(np.log(p.closes), axis=0)[-self.desk.policy.risk.lookback_days:]
        if len(R) < need:
            raise ValueError(f"{len(R)} shared days of returns, needs {need}")
        cov = pf.shrunk_cov(R)
        out: dict[str, Any] = {"symbols": syms, "method": method, "days": len(R)}
        if method == "black_litterman":
            prior = pf.build("risk_parity", R)
            idx = {}
            for s, z in (views or {}).items():
                if s.upper() not in syms:
                    raise ValueError(f"view on {s}, which is not in the portfolio")
                idx[syms.index(s.upper())] = (float(z["annual_return"]) / self.ppy, float(z.get("confidence", 0.5)))
            pi, post, raw = pf.black_litterman(cov, prior, idx)
            w = np.maximum(raw, 0)
            if w.sum() <= 0:
                raise ValueError("these views leave nothing worth holding long")
            w = pf.cap_weights(w / w.sum(), max_weight)
            out["prior"] = "returns implied by a risk parity portfolio"
            out["implied_annual"] = {s: _r(a * self.ppy, 4) for s, a in zip(syms, pi)}
            out["posterior_annual"] = {s: _r(a * self.ppy, 4) for s, a in zip(syms, post)}
        else:
            if views:
                raise ValueError("views need method black_litterman")
            w = pf.build(method, R, max_weight)
        sig = float((w @ cov @ w) ** 0.5)
        out["weights"] = {s: _r(a, 4) for s, a in zip(syms, w)}
        out["risk_share"] = {s: _r(a, 4) for s, a in zip(syms, w * (cov @ w) / sig**2)}
        out["vol_annual"] = _r(sig * math.sqrt(self.ppy), 4)
        out["diversification_ratio"] = _r(float(w @ np.sqrt(np.diag(cov))) / sig, 3)
        out["next"] = "pass these weights to rebalance_plan"
        return out

    def rebalance(self, weights: dict[str, float] | None = None, strategy_id: str | None = None,
                  min_trade_pct: float = 0.005) -> dict[str, Any]:
        """Turn target weights into a list of orders, sells first. Sends nothing."""
        d = self.desk
        spec = None
        if (weights is None) == (strategy_id is None):
            raise ValueError("pass weights or strategy_id, one of them")
        if strategy_id:
            spec = StrategySpec(**self._strategy(strategy_id)["spec"])
            w = target_weights(spec, self.panel(spec.universe).closes, self.ppy)
            weights = dict(zip(spec.universe, map(float, w)))
        target = {k.upper(): float(v) for k, v in (weights or {}).items()}
        gross = sum(abs(v) for v in target.values())
        if not math.isfinite(gross) or gross > d.policy.limits.max_gross_exposure:
            raise ValueError(f"weights add up to {gross:.2f}x, the desk caps gross at {d.policy.limits.max_gross_exposure:g}x")
        b = d.book()
        orders, skipped = [], {}
        # a strategy only manages its own names; a full set of weights replaces the whole book
        for s in sorted(set(target) | (set() if spec else set(b.positions))):
            q = d.broker.quote(s)
            want = target.get(s, 0.0) * b.equity / q.mid
            have = b.qty(s) + sum(o.signed for o in b.working if o.symbol == s)
            lot = d.policy.lot(s)
            gap = want - have
            closing = target.get(s, 0.0) == 0 and have != 0
            qty = abs(have) if closing else round(math.floor(abs(gap) / lot + 1e-9) * lot, 10)
            if not closing and (qty == 0 or qty * q.mid < min_trade_pct * b.equity):
                if qty:
                    skipped[s] = "too small to be worth the cost"
                continue
            row = {"symbol": s, "side": "buy" if gap > 0 else "sell", "qty": qty, "notional": _r(qty * q.mid),
                   "weight_now": _r(have * q.mid / b.equity, 4), "weight_target": _r(target.get(s, 0.0), 4)}
            try:
                row["cost_bps"] = d.cost(s, qty, q)["bps"]
            except BrokerError as e:
                row["cost_bps"] = None
                skipped[s] = f"no cost estimate: {e}"
            orders.append(row)
        orders.sort(key=lambda r: (r["side"] == "buy", -r["notional"]))
        return {"equity": _r(b.equity), "strategy_id": strategy_id, "orders": orders, "skipped": skipped,
                "turnover": _r(sum(o["notional"] for o in orders) / b.equity, 4),
                "next": "preview_order each line in this sequence" + (f", with strategy_id {strategy_id}" if strategy_id else "")}

    # strategies ----------------------------------------------------------
    def _strategy(self, sid: str) -> dict[str, Any]:
        s = self.desk.state.strategy(sid)
        if s is None:
            raise ValueError(f"unknown strategy {sid}")
        return s

    def create(self, **spec) -> dict[str, Any]:
        z = StrategySpec(**spec)
        new = self.desk.state.strategy(z.id) is None
        self.desk.state.save_strategy(z.id, z.name, asdict(z))
        if new:
            self.desk.audit.append("strategy_created", {"strategy_id": z.id, "spec": asdict(z)}, actor="agent")
        return {"strategy_id": z.id, "stage": self._strategy(z.id)["stage"], "new": new, "spec": asdict(z),
                "next": "backtest_strategy, then walk_forward_test, then promote_strategy"}

    def _run(self, spec: StrategySpec, p: bt.Panel) -> bt.Result:
        """Every backtest goes through here, so every backtest lands in the ledger."""
        res = bt.run(spec, p, impact=self.desk.policy.risk.impact_coefficient, periods_per_year=self.ppy)
        self.desk.state.record_trial(spec.id, spec.signal, bt.sharpe(res.returns), len(res.returns), asdict(spec))
        return res

    def _deflate(self, r: np.ndarray) -> dict[str, Any]:
        trials = [t["sharpe"] for t in self.desk.state.trials()]
        dsr, hurdle = bt.deflated_sharpe(r, trials)
        return {"trials_on_this_desk": len(trials), "sharpe_luck_would_reach": _r(hurdle * math.sqrt(self.ppy), 3),
                "deflated_sharpe": _r(dsr, 4), "probabilistic_sharpe": _r(bt.probabilistic_sharpe(r), 4)}

    def backtest(self, sid: str) -> dict[str, Any]:
        spec = StrategySpec(**self._strategy(sid)["spec"])
        p = self.panel(spec.universe)
        res = self._run(spec, p)
        s = bt.stats(res.returns, self.ppy)
        bench = p.closes[spec.warmup - 1:]
        hold = bt.stats(np.diff((bench / bench[0]).mean(1)) / (bench / bench[0]).mean(1)[:-1], self.ppy)
        luck = self._deflate(res.returns)
        self.desk.state.add_evidence(sid, "backtest", {**s, "returns_hash": hashlib.sha256(res.returns.tobytes()).hexdigest()[:16],
                                                       "to": res.dates[-1]})
        self.desk.audit.append("backtest", {"strategy_id": sid, "sharpe": s["sharpe"], **luck}, actor="agent")
        return {"strategy_id": sid, "from": res.dates[0], "to": res.dates[-1], **s, "turnover_per_year": _r(res.turnover, 2),
                "cost_total": _r(res.cost, 4), "buy_and_hold": {k: hold[k] for k in ("cagr", "vol", "sharpe", "max_drawdown")},
                "luck": luck, "timing": "decides on the close, trades at the next close, earns from the day after",
                "caveats": ["the universe is the one you chose today, so names that failed are missing",
                            "no borrow fees, dividends or taxes", "past results say little about the next regime"]}

    def walk_forward(self, sid: str, grid: dict[str, list[float]], folds: int = 4) -> dict[str, Any]:
        base = self._strategy(sid)["spec"]
        if not 2 <= folds <= 12:
            raise ValueError("folds must be between 2 and 12")
        names = list(grid)
        combos = list(itertools.product(*(grid[k] for k in names)))
        if not 1 <= len(combos) <= MAX_GRID:
            raise ValueError(f"the grid has {len(combos)} combinations, the limit is {MAX_GRID}")
        specs = {}
        for c in combos:
            z = StrategySpec(**{**base, "params": {**base["params"], **dict(zip(names, c))}})
            specs[z.id] = z
        own = StrategySpec(**base)
        specs[own.id] = own                                    # the strategy itself always competes
        p = self.panel(base["universe"])
        runs = {i: self._run(z, p).returns for i, z in specs.items()}
        n = min(len(r) for r in runs.values())                 # warmups differ, so compare on the days they share
        wf = bt.walk_forward({i: r[-n:] for i, r in runs.items()}, folds)
        f = math.sqrt(self.ppy)
        oos = bt.stats(wf["oos"], self.ppy)
        ins = float(np.mean([k["in_sample_sharpe"] for k in wf["folds"]]) * f)
        pbo = _r(bt.overfit_probability(wf["matrix"]), 3) if len(specs) >= 4 else None
        rows = [{"fold": k["fold"], "picked": {m: specs[k["picked"]].params[m] for m in names},
                 "in_sample_sharpe": _r(k["in_sample_sharpe"] * f, 3), "out_of_sample_sharpe": _r(k["out_of_sample_sharpe"] * f, 3)}
                for k in wf["folds"]]
        self.desk.state.add_evidence(sid, "walk_forward", {"oos_sharpe": oos["sharpe"], "folds": folds, "configs": len(specs), "pbo": pbo})
        self.desk.audit.append("walk_forward", {"strategy_id": sid, "oos_sharpe": oos["sharpe"], "configs": len(specs), "pbo": pbo}, actor="agent")
        return {"strategy_id": sid, "configurations": len(specs), "out_of_sample": oos, "in_sample_sharpe": _r(ins, 3),
                "overfit_probability": pbo, "folds": rows, "trials_on_this_desk": len(self.desk.state.trials()),
                "reading": "an out of sample Sharpe far below in sample, or an overfit probability near or above 0.5, means the edge is mostly fitting"}

    def gate(self, sid: str) -> dict[str, Any]:
        """What stands between this strategy and its next stage."""
        s, g, st = self._strategy(sid), self.desk.policy.gates, self.desk.state
        ev = s["evidence"]
        rows: list[dict[str, Any]] = []

        def need(name: str, ok: bool, detail: str) -> None:
            rows.append({"name": name, "ok": bool(ok), "detail": detail})
        if s["stage"] == "draft":
            target = "paper"
            b, w = ev.get("backtest"), ev.get("walk_forward")
            if b is None:
                need("backtest", False, "run backtest_strategy first")
            else:
                spec = StrategySpec(**s["spec"])
                luck = self._deflate(self._run(spec, self.panel(spec.universe)).returns)      # today's data, today's trial count
                need("deflated_sharpe", luck["deflated_sharpe"] >= g.min_dsr,
                     f"{luck['deflated_sharpe']:.3f} after {luck['trials_on_this_desk']} trials, needs {g.min_dsr:g}")
                need("drawdown", b["max_drawdown"] <= g.max_backtest_drawdown, f"{b['max_drawdown']:.1%}, cap {g.max_backtest_drawdown:.0%}")
                need("observations", b["days"] >= g.min_observations, f"{b['days']} days, needs {g.min_observations}")
            need("walk_forward", w is not None and w["oos_sharpe"] > g.min_oos_sharpe,
                 f"out of sample Sharpe {w['oos_sharpe']}, needs above {g.min_oos_sharpe:g}" if w else "run walk_forward_test first")
        elif s["stage"] == "paper":
            target = "live"
            days = (self.desk.clock() - s["stage_since"]) / 86_400
            fills = st.tickets("strategy_id=? AND status='submitted' AND created>=?", (sid, s["stage_since"]), limit=100_000)
            need("time_on_paper", days >= g.min_paper_days, f"{days:.1f} days, needs {g.min_paper_days}")
            need("paper_orders", len(fills) >= g.min_paper_orders, f"{len(fills)} orders, needs {g.min_paper_orders}")
        else:
            return {"strategy_id": sid, "name": s["name"], "stage": s["stage"], "next_stage": None, "gates": [], "passes": False}
        return {"strategy_id": sid, "name": s["name"], "stage": s["stage"], "next_stage": target, "gates": rows,
                "passes": all(r["ok"] for r in rows), "human_only": target == "live"}

    def promote(self, sid: str, by: str = "agent", human: bool = False, force: bool = False) -> dict[str, Any]:
        g = self.gate(sid)
        if g["next_stage"] is None:
            return {"ok": False, **g, "error": f"nothing above stage {g['stage']}"}
        if g["human_only"] and not human:
            return {"ok": False, **g, "next": f"only a human can do this: quantdesk promote {sid} --by NAME"}
        if not g["passes"] and not (human and force):
            return {"ok": False, **g}
        self.desk.state.set_stage(sid, g["next_stage"])
        self.desk.audit.append("strategy_promoted", {"strategy_id": sid, "to": g["next_stage"], "forced": not g["passes"], "gates": g["gates"]},
                               actor=f"human:{by}" if human else by)
        return {**g, "ok": True, "stage": g["next_stage"]}

    def retire(self, sid: str, by: str) -> dict[str, Any]:
        self._strategy(sid)
        self.desk.state.set_stage(sid, "retired")
        self.desk.audit.append("strategy_retired", {"strategy_id": sid}, actor=by)
        return {"ok": True, "strategy_id": sid, "stage": "retired"}

    # reporting -----------------------------------------------------------
    def execution_report(self, days: int = 30) -> dict[str, Any]:
        """Fills against the mid the desk saw at preview, next to what the cost model predicted."""
        since = self.desk.clock() - days * 86_400
        with self.desk.lock:
            for t in self.desk.state.tickets("status='submitted' AND created>=?", (since,)):
                if (t["filled_qty"] or 0) < t["order"]["qty"]:
                    self.desk.refresh_fill(t)
            done = [t for t in self.desk.state.tickets("status='submitted' AND created>=?", (since,))
                    if t["filled_qty"] and t["avg_fill_price"] and t["preview"].get("mid")]
        rows, paid, value, predicted = [], 0.0, 0.0, 0.0
        for t in done:
            o, mid = t["order"], t["preview"]["mid"]
            sign = 1 if o["side"] == "buy" else -1
            slip = sign * (t["avg_fill_price"] / mid - 1) * 1e4
            n = t["filled_qty"] * mid
            paid, value = paid + slip / 1e4 * n, value + n
            predicted += (t["preview"].get("cost_bps") or 0) / 1e4 * n
            rows.append({"ticket": t["id"], "symbol": o["symbol"], "side": o["side"], "qty": t["filled_qty"], "slippage_bps": _r(slip, 1),
                         "predicted_bps": t["preview"].get("cost_bps")})
        if not rows:
            return {"fills": 0, "note": f"no fills in the last {days} days"}
        return {"fills": len(rows), "notional": _r(value), "slippage_dollars": _r(paid), "slippage_bps": _r(paid / value * 1e4, 2),
                "predicted_bps": _r(predicted / value * 1e4, 2), "worst": sorted(rows, key=lambda r: -r["slippage_bps"])[:10]}

    def brief(self) -> str:
        """The morning note: book, risk, what needs a human, what happened."""
        d = self.desk
        st = d.status()
        lines = [f"# {st['desk']}: {d.today()}", "",
                 f"**{'HALTED: ' + st['halted']['reason'] if st['halted'] else 'Trading live'}** on `{st['broker']}`", "",
                 f"- Equity ${st['equity']:,.0f}, day P&L ${st['day_pnl']:,.0f} ({st['day_pnl_pct']:.2%}), drawdown {st['drawdown_pct']:.2%}",
                 f"- Gross {st['gross_exposure']:.2f}x, net {st['net_exposure']:.2f}x, VaR99 ${st['var99']:,.0f} ({st['var99_pct']:.2%} of equity)",
                 f"- Room left: ${st['headroom']['daily_loss_left']:,.0f} to the daily stop, ${st['headroom']['var99_left']:,.0f} of VaR", ""]
        if st["positions"]:
            risk = d.risk_report()["positions"]
            lines += ["| Position | Qty | Value | Unrealized | Risk share |", "|---|--:|--:|--:|--:|"]
            lines += [f"| {s} | {p['qty']:g} | ${p['notional']:,.0f} | ${p['unrealized_pnl']:,.0f} | {risk[s]['risk_share']:.0%} |"
                      for s, p in st["positions"].items() if s in risk] + [""]
        pend = d.state.pending()
        if pend:
            lines += ["## Waiting for a human", ""]
            lines += [f"- `{t['id']}` {t['order']['side']} {t['order']['qty']:g} {t['order']['symbol']}, ${t['preview']['notional']:,.0f}"
                      + (f": {t['thesis']}" if t["thesis"] else "") for t in pend] + [""]
        if st["unconfirmed_orders"]:
            lines += [f"**Unconfirmed at the broker:** {', '.join(st['unconfirmed_orders'])}", ""]
        since = d.clock() - 86_400
        seen: dict[str, int] = {}
        for r in d.audit.tail(2000):
            if r["ts"] >= since:
                seen[r["event"]] = seen.get(r["event"], 0) + 1
        if seen:
            lines += ["## Last 24 hours", "", ", ".join(f"{k} {v}" for k, v in sorted(seen.items())), ""]
        strategies = [s for s in d.state.strategies() if s["stage"] in ("paper", "live")]
        if strategies:
            lines += ["## Strategies", ""] + [f"- {s['name']} (`{s['id']}`): {s['stage']}" for s in strategies] + [""]
        return "\n".join(lines)


def _index(have: list[str], want: list[str]) -> np.ndarray:
    at = {d: i for i, d in enumerate(have)}
    return np.array([at[d] for d in want])


def _moment(r: np.ndarray, k: int) -> float:
    return float((((r - r.mean()) / r.std()) ** k).mean()) if r.std() > 0 else 0.0

