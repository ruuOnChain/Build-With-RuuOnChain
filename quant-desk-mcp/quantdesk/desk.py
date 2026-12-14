"""The desk: book, risk, checks, tickets, approvals, breakers and the audit trail.

Order flow
  preview_order  ->  every check + pro forma risk + cost  ->  ticket
  submit_order   ->  ticket still valid? approved if needed? checks again on fresh prices
                 ->  broker, with the ticket id as the idempotency key  ->  audit

Two rules hold everywhere
  Orders resting at the broker count as if they will fill.
  When the broker gives no clear answer, the desk looks the order up. It never resends.
"""

from __future__ import annotations

import datetime as dt
import math
import threading
import time
from dataclasses import asdict, dataclass, field
from functools import wraps
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from . import checks as ck
from . import riskmath as rm
from .audit import AuditLog
from .brokers.base import Bars, Broker, BrokerError, BrokerUncertain, OrderRequest, Position, Quote, WorkingOrder
from .config import Policy
from .state import DeskState

SETTLE_SECONDS = 30        # an unconfirmed order the broker still cannot find after this was never accepted
DEAD = {"rejected", "canceled", "cancelled", "expired"}


def _locked(fn):
    """One desk action at a time: tools, the heartbeat and the dashboard share this object."""
    @wraps(fn)
    def inner(self, *a, **kw):
        with self.lock:
            return fn(self, *a, **kw)
    return inner


@dataclass
class Book:
    equity: float
    cash: float
    sod_equity: float
    peak: float
    positions: dict[str, Position]
    working: list[WorkingOrder] = field(default_factory=list)
    loss_base: float = 0.0               # equity the daily stop is measured from, moved only by a human resume

    @property
    def day_pnl(self) -> float:
        return self.equity - self.sod_equity

    @property
    def day_pnl_pct(self) -> float:
        return self.day_pnl / self.sod_equity if self.sod_equity else 0.0

    @property
    def stop_pnl_pct(self) -> float:
        return self.equity / self.loss_base - 1 if self.loss_base else self.day_pnl_pct

    @property
    def drawdown(self) -> float:
        return rm.drawdown(self.equity, self.peak)

    def qty(self, symbol: str) -> float:
        return self.positions[symbol].qty if symbol in self.positions else 0.0

    def qty_if_filled(self, symbol: str, side: str) -> float:
        """Position once every resting order on this side has filled."""
        return self.qty(symbol) + sum(w.signed for w in self.working if w.symbol == symbol and w.side == side)

    def exposures(self) -> dict[str, float]:
        return {s: p.notional for s, p in self.positions.items()}

    def worst_exposures(self) -> dict[str, float]:
        """Dollar exposure per symbol if the resting orders that make it largest all fill."""
        out = self.exposures()
        for s in {w.symbol for w in self.working}:
            px = self.positions[s].price if s in self.positions else max(
                (w.price or 0.0) for w in self.working if w.symbol == s)
            if not px:
                raise BrokerError(f"a resting market order in {s} has no price yet, so its risk cannot be counted")
            out[s] = max((self.qty_if_filled(s, side) for side in ("buy", "sell")), key=abs) * px
        return out


def _r(x: float, n: int = 2) -> float:
    return round(float(x), n)


class Desk:
    def __init__(self, policy: Policy, broker: Broker, state: DeskState | None = None,
                 audit: AuditLog | None = None, clock=time.time):
        self.policy = policy
        self.broker = broker
        self.clock = clock
        self.lock = threading.RLock()
        d = Path(policy.desk.state_dir)
        self.state = state or DeskState(d, clock)
        self.audit = audit or AuditLog(d / "audit.jsonl", clock, anchor=self.state)
        self._bars: dict[tuple[str, str], Bars] = {}

    # time ----------------------------------------------------------------
    def now(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(self.clock(), dt.UTC)

    def today(self) -> str:
        return self.now().astimezone(ZoneInfo(self.policy.hours.timezone)).date().isoformat()

    # book and breakers ---------------------------------------------------
    @_locked
    def book(self) -> Book:
        a = self.broker.account()
        if not (math.isfinite(a.equity) and a.equity > 0):
            raise BrokerError(f"account equity is {a.equity}, the desk cannot size risk against that")
        day = self.today()
        if self.state.get("rebase"):
            self.state.drop("rebase")
            self.state.put("peak", repr(a.equity))
            self.state.put("loss_base", f"{day}|{a.equity!r}")
            self.audit.append("marks_rebased", {"equity": _r(a.equity)}, actor="desk")
        sod = self.state.sod_equity(day, a.sod_equity or a.equity)
        base_day, _, base = (self.state.get("loss_base") or "").partition("|")
        b = Book(a.equity, a.cash, sod, self.state.peak_equity(a.equity), self.broker.positions(),
                 [w for w in map(WorkingOrder.parse, self.broker.open_orders() or []) if w.remaining > 0],
                 float(base) if base_day == day else sod)
        self.state.mark_equity(a.equity)
        self._breakers(b)
        if self.state.halted():
            self._pull_risky_orders(b)
        return b

    def _breakers(self, b: Book) -> None:
        if self.state.halted():
            return
        L = self.policy.limits
        reason = None
        if b.stop_pnl_pct <= -L.max_daily_loss_pct:
            reason = f"daily loss limit: down {abs(b.stop_pnl_pct):.2%} on the day, stop is {L.max_daily_loss_pct:.2%}"
        elif b.drawdown >= L.max_drawdown_pct:
            reason = f"drawdown stop: {b.drawdown:.2%} below peak equity, stop is {L.max_drawdown_pct:.2%}"
        if reason:
            info = self.state.halt(reason, by="breaker")
            self.audit.append("halt", {**info, "equity": _r(b.equity)}, actor="breaker")

    def _pull_risky_orders(self, b: Book) -> None:
        """While halted, cancel the desk's own resting orders that would add risk. Protective ones stay."""
        kept = []
        for w in b.working:
            adds = w.signed * b.qty(w.symbol) >= 0
            if adds and w.client_order_id and self.state.ticket(w.client_order_id):
                try:
                    ok = self.broker.cancel(w.id)
                except BrokerError as e:
                    self.audit.append("cancel_failed", {"broker_order_id": w.id, "error": str(e)}, actor="desk")
                    ok = False
                if ok:
                    self.audit.append("cancel", {"broker_order_id": w.id, "ticket": w.client_order_id, "ok": True,
                                                 "why": "halted"}, actor="desk")
                    continue
            kept.append(w)
        b.working = kept

    @_locked
    def heartbeat(self) -> None:
        """Runs on a timer, so the breakers and lost orders do not wait for the agent to call a tool."""
        for t in self.state.unresolved():
            self._reconcile(t)
        self.book()

    # market data and risk ------------------------------------------------
    @_locked
    def bars(self, symbol: str) -> Bars:
        key = (symbol, self.today())
        if key not in self._bars:
            b = self.broker.history(symbol, self.policy.risk.lookback_days)
            if len(b.closes) < 3 or not np.all(np.isfinite(b.closes)) or np.any(b.closes <= 0):
                raise BrokerError(f"unusable price history for {symbol}")
            self._bars = {k: v for k, v in self._bars.items() if k[1] == key[1]}     # drop yesterday's cache
            self._bars[key] = b
        return self._bars[key]

    def _cov(self, symbols: list[str]) -> tuple[np.ndarray, np.ndarray]:
        R = self.returns(symbols)
        return R, rm.ewma_cov(R, self.policy.risk.ewma_lambda)

    def returns(self, symbols: list[str]) -> np.ndarray:
        """T x N daily log returns. Aligned on dates when every source has them, on position otherwise."""
        bars = [self.bars(s) for s in symbols]
        if len(bars) > 1 and all(b.dates for b in bars):
            common = sorted(set.intersection(*(set(b.dates) for b in bars)))
            if len(common) < 3:
                raise BrokerError(f"no shared history across {', '.join(symbols)}")
            closes = []
            for b in bars:
                at = dict(zip(b.dates, b.closes))
                closes.append([at[d] for d in common])
            return rm.log_returns(np.array(closes).T)
        rets = [rm.log_returns(b.closes) for b in bars]
        T = min(len(r) for r in rets)
        return np.column_stack([r[-T:] for r in rets])

    def sigma_daily(self, symbol: str) -> float:
        _, cov = self._cov([symbol])
        return float(math.sqrt(cov[0, 0]))

    def portfolio_risk(self, exposures: dict[str, float]) -> rm.PortfolioRisk:
        syms = sorted(s for s, x in exposures.items() if x != 0)
        if not syms:
            return rm.PortfolioRisk(0.0, 0.0, 0.0, {}, self.policy.risk.var_method)
        R, cov = self._cov(syms)
        x = np.array([exposures[s] for s in syms])
        if self.policy.risk.var_method == "historical":
            return rm.historical_risk(syms, x, R, cov)
        return rm.parametric_risk(syms, x, cov)

    def crisis_loss(self, exposures: dict[str, float]) -> float:
        held = {s: x for s, x in exposures.items() if x != 0}
        return rm.crisis_loss(np.array(list(held.values())), np.array([self.sigma_daily(s) for s in held])) if held else 0.0

    def cost(self, symbol: str, qty: float, quote=None) -> dict[str, float]:
        q = quote or self.broker.quote(symbol)
        bps = rm.impact_bps(qty, self.bars(symbol).adv, self.sigma_daily(symbol), q.spread_bps / 2,
                            self.policy.risk.impact_coefficient)
        return {"bps": _r(bps, 1), "dollars": _r(bps / 1e4 * abs(qty) * q.mid)}

    # evaluation ----------------------------------------------------------
    def _ctx(self, o: OrderRequest, b: Book, quote, preview_price: float | None = None,
             strategy_id: str | None = None) -> ck.Ctx:
        worst = b.worst_exposures()
        pre_qty = b.qty_if_filled(o.symbol, o.side)
        exp_pre, exp_post = dict(worst), dict(worst)
        exp_pre[o.symbol] = pre_qty * quote.mid
        exp_post[o.symbol] = (pre_qty + o.signed_qty) * quote.mid
        L = self.policy.limits
        recent = self.state.sent_since(60)
        twins = [r for r in self.state.sent_since(L.duplicate_window_seconds)
                 if r[1] == o.symbol and r[2] == o.side and abs(r[3] - o.qty) < 1e-9]
        held = sorted({s for s, x in exp_post.items() if x} | {o.symbol})
        return ck.Ctx(
            policy=self.policy, order=o, quote=quote, equity=b.equity, day_pnl_pct=b.stop_pnl_pct,
            drawdown=b.drawdown, pre_qty=pre_qty, exp_pre=exp_pre, exp_post=exp_post,
            risk_pre=self.portfolio_risk(exp_pre), risk_post=self.portfolio_risk(exp_post),
            adv=self.bars(o.symbol).adv, halted=self.state.halted(), sent_last_minute=len(recent),
            duplicates=len(twins), now=self.now(), cost_bps=self.cost(o.symbol, o.qty, quote)["bps"],
            stress_pre=self.crisis_loss(exp_pre), stress_post=self.crisis_loss(exp_post),
            history=len(self.returns(held)), preview_price=preview_price,
            unresolved=[t["id"] for t in self.state.unresolved() if t["order"]["symbol"] == o.symbol],
            strategy=self.state.strategy(strategy_id) if strategy_id else None,
        )

    def _blind_ctx(self, o: OrderRequest, b: Book, why: str) -> ck.Ctx | None:
        """No market data. An order that only shrinks a position can still be judged without it."""
        pos = b.positions.get(o.symbol)
        if pos is None:
            return None
        none = rm.PortfolioRisk(0.0, 0.0, 0.0, {}, "none")
        twins = [r for r in self.state.sent_since(self.policy.limits.duplicate_window_seconds)
                 if r[1] == o.symbol and r[2] == o.side and abs(r[3] - o.qty) < 1e-9]
        c = ck.Ctx(policy=self.policy, order=o, quote=Quote(o.symbol, pos.price, pos.price), equity=b.equity,
                   day_pnl_pct=b.stop_pnl_pct, drawdown=b.drawdown, pre_qty=b.qty_if_filled(o.symbol, o.side),
                   exp_pre={}, exp_post={}, risk_pre=none, risk_post=none, adv=0.0, halted=self.state.halted(),
                   sent_last_minute=len(self.state.sent_since(60)), duplicates=len(twins), now=self.now(),
                   unresolved=[t["id"] for t in self.state.unresolved() if t["order"]["symbol"] == o.symbol])
        return c if c.reducing else None

    def evaluate(self, o: OrderRequest, b: Book | None = None, quote=None, preview_price: float | None = None,
                 strategy_id: str | None = None) -> dict[str, Any]:
        b = b or self.book()
        if not math.isfinite(o.qty):
            fail = ck.Check("order_shape", False, "qty must be a finite number")
            return {"ok": False, "checks": [fail], "failed": [fail], "pro_forma": {}, "needs_approval": False}
        for t in self.state.unresolved():
            if t["order"]["symbol"] == o.symbol:
                self._reconcile(t)
        try:
            quote = quote or self.broker.quote(o.symbol)
            if not (math.isfinite(quote.mid) and quote.mid > 0):
                raise BrokerError(f"no usable price for {o.symbol}")
            c = self._ctx(o, b, quote, preview_price, strategy_id)
        except BrokerError as e:
            blind = self._blind_ctx(o, b, str(e))
            if blind is None:
                fail = ck.Check("market_data", False, str(e))
                return {"ok": False, "checks": [fail], "failed": [fail], "pro_forma": {}, "needs_approval": False}
            results = [f(blind) for f in ck.ESSENTIAL]
            failed = [r for r in results if not r.ok]
            return {"ok": not failed, "checks": results, "failed": failed, "needs_approval": False, "ctx": blind,
                    "pro_forma": {"price": _r(blind.price), "notional": _r(blind.notional), "reducing": True,
                                  "position_before": blind.pre_qty, "position_after": blind.post_qty,
                                  "note": f"market data is missing ({e}), allowed because it only reduces"}}
        results = ck.run_all(c)
        failed = [r for r in results if not r.ok]
        L = self.policy.limits
        recent = 0.0 if c.reducing else self.state.unapproved_notional(o.symbol, o.side, L.approval_window_seconds)
        needs_approval = (not c.reducing) and recent + c.notional >= L.approval_notional
        cost = self.cost(o.symbol, o.qty, quote)
        pro_forma = {
            "price": round(c.price, 2 if c.price >= 1 else 6), "notional": _r(c.notional), "position_before": c.pre_qty,
            "position_after": c.post_qty, "reducing": c.reducing,
            "weight_after": _r(c.exp_post[o.symbol] / b.equity, 4),
            "var99_before": _r(c.risk_pre.var99), "var99_after": _r(c.risk_post.var99),
            "es975_after": _r(c.risk_post.es975), "crisis_loss_after": _r(c.stress_post),
            "adv_participation": _r(o.qty / c.adv, 6) if c.adv else None,
            "cost_bps": cost["bps"], "cost_dollars": cost["dollars"], "mid": quote.mid,
        }
        if recent and needs_approval:
            pro_forma["recent_unapproved_notional"] = _r(recent)
        return {"ok": not failed, "checks": results, "failed": failed, "pro_forma": pro_forma,
                "needs_approval": needs_approval, "ctx": c}

    def headroom(self, o: OrderRequest, b: Book, quote) -> float:
        """Largest size, in whole lots, that passes every size dependent check."""
        lot = self.policy.lot(o.symbol)

        def passes(n: int) -> bool:
            c = self._ctx(OrderRequest(o.symbol, o.side, n * lot, o.type, o.limit_price, o.stop_price), b, quote)
            return all(r.ok for r in ck.run_all(c) if r.name in ck.SIZE_DEPENDENT)
        lo, hi = 0, max(1, math.floor(o.qty / lot + 1e-9))
        if passes(hi):
            return round(hi * lot, 10)
        while hi - lo > 1:
            mid = (lo + hi) // 2
            lo, hi = (mid, hi) if passes(mid) else (lo, mid)
        return round(lo * lot, 10)

    # agent facing actions ------------------------------------------------
    @_locked
    def status(self) -> dict[str, Any]:
        b = self.book()
        r = self.portfolio_risk(b.exposures())
        L = self.policy.limits
        return {
            "desk": self.policy.desk.name, "broker": self.broker.name, "halted": self.state.halted(),
            "equity": _r(b.equity), "cash": _r(b.cash), "day_pnl": _r(b.day_pnl),
            "day_pnl_pct": _r(b.day_pnl_pct, 5), "drawdown_pct": _r(b.drawdown, 5),
            "gross_exposure": _r(sum(abs(v) for v in b.exposures().values()) / b.equity, 3),
            "net_exposure": _r(sum(b.exposures().values()) / b.equity, 3),
            "var99": _r(r.var99), "var99_pct": _r(r.var99 / b.equity, 5),
            "headroom": {
                "daily_loss_left": _r(b.equity - (1 - L.max_daily_loss_pct) * b.loss_base),
                "var99_left": _r(L.max_var99_pct * b.equity - r.var99),
                "crisis_loss_left": _r(L.max_stress_loss_pct * b.equity - self.crisis_loss(b.exposures())),
            },
            "positions": {s: {"qty": p.qty, "price": round(p.price, 2 if p.price >= 1 else 6), "notional": _r(p.notional),
                              "unrealized_pnl": _r((p.price - p.avg_price) * p.qty)}
                          for s, p in sorted(b.positions.items())},
            "open_orders": [{"id": w.id, "symbol": w.symbol, "side": w.side, "qty": w.remaining, "price": w.price}
                            for w in b.working],
            "pending_approvals": len(self.state.pending()),
            "unconfirmed_orders": [t["id"] for t in self.state.unresolved()],
        }

    @_locked
    def risk_report(self) -> dict[str, Any]:
        b = self.book()
        x = b.exposures()
        if not x:
            return {"equity": _r(b.equity), "positions": {}, "note": "flat book, no risk"}
        p = self.portfolio_risk(x)
        syms = sorted(x)
        R, cov = self._cov(syms)
        h = rm.historical_risk(syms, np.array([x[s] for s in syms]), R, cov)
        rows = {}
        for s in syms:
            vol = self.sigma_daily(s)
            rows[s] = {"notional": _r(x[s]), "weight": _r(x[s] / b.equity, 4),
                       "vol_annual": _r(vol * math.sqrt(self.policy.risk.periods_per_year), 4),
                       "risk_contribution": _r(p.contributions[s]),
                       "risk_share": _r(p.contributions[s] / p.sigma, 4) if p.sigma else 0.0}
        top = max(rows, key=lambda s: rows[s]["risk_share"])
        return {
            "equity": _r(b.equity), "sigma_1d": _r(p.sigma),
            "var99_1d": {"parametric": _r(p.var99), "historical": _r(h.var99)},
            "es975_1d": {"parametric": _r(p.es975), "historical": _r(h.es975)},
            "var99_pct": _r(p.var99 / b.equity, 5),
            "gross_exposure": _r(sum(abs(v) for v in x.values()) / b.equity, 3),
            "net_exposure": _r(sum(x.values()) / b.equity, 3),
            "positions": rows, "largest_risk": top,
            "note": "risk contributions sum to sigma_1d; ES97.5 is about 2.34 sigma, next to VaR99 at 2.33 sigma",
        }

    @_locked
    def snapshot(self) -> dict[str, Any]:
        """Everything a screen needs, in one consistent read."""
        st = self.status()
        L, eq = self.policy.limits, st["equity"]
        x = {s: p["notional"] for s, p in st["positions"].items()}
        left = st["headroom"]["daily_loss_left"]
        base = (eq - left) / (1 - L.max_daily_loss_pct) if L.max_daily_loss_pct < 1 else eq    # what the daily stop measures from
        used = [("Daily loss", max(0.0, base - eq), L.max_daily_loss_pct * base),
                ("Drawdown", st["drawdown_pct"] * eq, L.max_drawdown_pct * eq),
                ("VaR 99%, one day", st["var99"], L.max_var99_pct * eq),
                ("Crisis loss", self.crisis_loss(x), L.max_stress_loss_pct * eq),
                ("Gross exposure", st["gross_exposure"] * eq, L.max_gross_exposure * eq)]
        return {"status": st, "risk": self.risk_report(), "today": self.today(),
                "limits": [{"name": n, "used": _r(u), "limit": _r(c), "share": _r(u / c, 4) if c else 1.0} for n, u, c in used],
                "pending": [{"id": t["id"], "order": t["order"], "notional": t["preview"].get("notional"), "thesis": t["thesis"],
                             "expires_in_s": int(t["expires"] - self.clock())} for t in self.state.pending()],
                "curve": self.state.equity_curve(), "audit": self.audit.tail(12)[::-1],
                "strategies": [{k: s[k] for k in ("id", "name", "stage")} for s in self.state.strategies()]}

    @_locked
    def size_position(self, symbol: str, side: str = "buy", risk_budget_pct: float | None = None) -> dict[str, Any]:
        symbol, side = symbol.upper(), side.lower()
        if side not in ("buy", "sell"):
            raise ValueError("side must be buy or sell")
        b = self.book()
        q = self.broker.quote(symbol)
        budget = self.policy.risk.risk_budget_pct if risk_budget_pct is None else risk_budget_pct
        if not 0 < budget < 1:
            raise ValueError("risk_budget_pct is a fraction of equity, for example 0.002")
        lot = self.policy.lot(symbol)
        sig = self.sigma_daily(symbol)
        target = round(math.floor(rm.vol_target_qty(q.mid, sig, b.equity, budget) / lot + 1e-9) * lot, 10)
        ceiling = self.policy.limits.max_gross_exposure * b.equity / q.mid + lot
        room = self.headroom(OrderRequest(symbol, side, ceiling), b, q)
        suggested = min(target, room)
        whole = lot >= 1
        out = {"symbol": symbol, "price": round(q.mid, 2 if q.mid >= 1 else 6), "vol_daily": _r(sig, 5),
               "vol_annual": _r(sig * math.sqrt(self.policy.risk.periods_per_year), 4), "risk_budget_pct": budget,
               "vol_target_qty": int(target) if whole else target, "max_qty_within_limits": int(room) if whole else room,
               "suggested_qty": int(suggested) if whole else suggested, "suggested_notional": _r(suggested * q.mid)}
        if suggested:
            out["cost"] = self.cost(symbol, suggested, q)
            recent = self.state.unapproved_notional(symbol, side, self.policy.limits.approval_window_seconds)
            out["needs_approval"] = recent + suggested * q.mid >= self.policy.limits.approval_notional
        return out

    @_locked
    def preview(self, symbol: str, side: str, qty: float, order_type: str = "market",
                limit_price: float | None = None, stop_price: float | None = None, thesis: str | None = None,
                strategy_id: str | None = None) -> dict[str, Any]:
        o = OrderRequest(symbol.upper(), side.lower(), float(qty), order_type.lower(), limit_price, stop_price)
        b = self.book()
        ev = self.evaluate(o, b, strategy_id=strategy_id)
        order = asdict(o)
        res: dict[str, Any] = {"order": order, "ok": ev["ok"], "pro_forma": ev["pro_forma"],
                               "checks_passed": sum(c.ok for c in ev["checks"]), "checks_total": len(ev["checks"])}
        if not ev["ok"]:
            res["failed"] = [asdict(c) for c in ev["failed"]]
            if "ctx" in ev and all(c.name in ck.SIZE_DEPENDENT for c in ev["failed"]):
                res["max_qty_within_limits"] = self.headroom(o, b, ev["ctx"].quote)
            self.audit.append("preview_blocked", {"order": order, "failed": res["failed"]}, actor="agent")
            return res
        status = "pending_approval" if ev["needs_approval"] else "previewed"
        ttl = self.policy.desk.approval_ttl_seconds if ev["needs_approval"] else self.policy.desk.ticket_ttl_seconds
        tid = self.state.new_ticket(order, ev["pro_forma"], status, ttl, thesis, strategy_id)
        res.update(ticket_id=tid, status=status, expires_in_s=ttl)
        if ev["needs_approval"]:
            res["next"] = f"new risk in {o.symbol} is at or above the approval line; a human runs: quantdesk approve {tid}"
        else:
            res["next"] = f"call submit_order with ticket_id {tid} within {ttl}s"
        self.audit.append("preview", {"ticket": tid, "order": order, "pro_forma": ev["pro_forma"], "status": status,
                                      **({"thesis": thesis} if thesis else {}),
                                      **({"strategy_id": strategy_id} if strategy_id else {})}, actor="agent")
        return res

    @_locked
    def submit(self, ticket_id: str) -> dict[str, Any]:
        t = self.state.ticket(ticket_id)
        if t is None:
            return {"ok": False, "error": f"unknown ticket {ticket_id}"}
        if t["status"] in ("submitting", "unknown"):
            t = self._reconcile(t)
        st = t["status"]
        if st == "submitted":
            return {"ok": True, "status": "submitted", "broker_order_id": t["broker_order_id"], "note": "already sent"}
        if st == "pending_approval":
            return {"ok": False, "status": st, "next": f"waiting for a human: quantdesk approve {ticket_id}"}
        if st in ("submitting", "unknown"):
            return {"ok": False, "status": "unknown", "next": "the broker has not confirmed this order. It may be live. "
                    "Do not place it again: call ticket_status until it resolves"}
        if st not in ("previewed", "approved"):
            return {"ok": False, "status": st, "next": "preview the order again"}

        o = OrderRequest(**t["order"])
        # fresh prices, fresh book
        ev = self.evaluate(o, preview_price=t["preview"].get("mid"), strategy_id=t["strategy_id"])
        if not ev["ok"]:
            failed = [asdict(c) for c in ev["failed"]]
            self.state.set_ticket(ticket_id, status="blocked_on_recheck")
            self.audit.append("submit_blocked", {"ticket": ticket_id, "failed": failed}, actor="agent")
            return {"ok": False, "status": "blocked_on_recheck", "failed": failed}
        if ev["needs_approval"] and st != "approved":
            self.state.set_ticket(ticket_id, status="pending_approval",
                                  expires=self.clock() + self.policy.desk.approval_ttl_seconds)
            return {"ok": False, "status": "pending_approval", "next": f"quantdesk approve {ticket_id}"}
        if not self.state.claim_for_submit(ticket_id, st):
            return {"ok": False, "status": "in_flight", "note": "this ticket is already being sent"}
        return self._send(ticket_id, o)

    def _send(self, tid: str, o: OrderRequest, actor: str = "agent") -> dict[str, Any]:
        """Hand a claimed ticket to the broker, exactly once."""
        o.client_order_id = tid                                # idempotency key at the broker
        try:
            r = self.broker.submit(o)
        except BrokerUncertain as e:
            return self._uncertain(tid, str(e))
        except BrokerError as e:
            self.state.set_ticket(tid, status="error")
            self.audit.append("broker_error", {"ticket": tid, "error": str(e)}, actor="desk")
            return {"ok": False, "status": "error", "error": str(e)}
        except Exception as e:                                 # an adapter bug must not look like "not sent"
            return self._uncertain(tid, f"{type(e).__name__}: {e}")
        return self._accepted(tid, o, r, "submit", actor)

    def _accepted(self, tid: str, o: OrderRequest, r, event: str, actor: str) -> dict[str, Any]:
        dead = r.status in DEAD and not r.filled_qty
        self.state.set_ticket(tid, status="broker_rejected" if dead else "submitted", broker_order_id=r.id,
                              filled_qty=r.filled_qty, avg_fill_price=r.avg_fill_price)
        if not dead:
            self.state.record_sent(o.symbol, o.side, o.qty)
        fill = {"ticket": tid, "broker_order_id": r.id, "status": r.status, "filled_qty": r.filled_qty,
                "avg_fill_price": r.avg_fill_price}
        self.audit.append(event, {**fill, "order": asdict(o)}, actor=actor)
        return {"ok": not dead, **fill}

    def _uncertain(self, tid: str, why: str) -> dict[str, Any]:
        self.state.set_ticket(tid, status="unknown")
        self.audit.append("broker_uncertain", {"ticket": tid, "error": why}, actor="desk")
        t = self._reconcile(self.state.ticket(tid))
        if t["status"] == "submitted":
            return {"ok": True, "ticket": tid, "broker_order_id": t["broker_order_id"], "status": "submitted",
                    "filled_qty": t["filled_qty"], "avg_fill_price": t["avg_fill_price"],
                    "note": "the reply was lost, the desk found the order at the broker"}
        return {"ok": False, "ticket": tid, "status": "unknown", "error": why,
                "next": "the order may be live. Do not place it again: call ticket_status until it resolves"}

    def _reconcile(self, t: dict[str, Any]) -> dict[str, Any]:
        """Ask the broker what happened to an order whose reply never arrived."""
        find = getattr(self.broker, "find_order", None)
        if find is None:
            return t
        try:
            r = find(t["id"])
        except Exception:
            return t                                           # still no answer, so still unknown
        o = OrderRequest(**t["order"])
        o.client_order_id = t["id"]
        if r is not None:
            self._accepted(t["id"], o, r, "reconciled", "desk")
        elif self.clock() - (t["sent_at"] or 0) > SETTLE_SECONDS:
            self.state.set_ticket(t["id"], status="not_sent")
            self.audit.append("reconciled", {"ticket": t["id"], "status": "not_sent"}, actor="desk")
        return self.state.ticket(t["id"])

    @_locked
    def ticket(self, ticket_id: str) -> dict[str, Any]:
        t = self.state.ticket(ticket_id)
        if t is None:
            return {"error": f"unknown ticket {ticket_id}"}
        if t["status"] in ("submitting", "unknown"):
            t = self._reconcile(t)
        elif t["status"] == "submitted" and (t["filled_qty"] or 0) < t["order"]["qty"]:
            self.refresh_fill(t)
            t = self.state.ticket(ticket_id)
        return t

    def refresh_fill(self, t: dict[str, Any]) -> None:
        find = getattr(self.broker, "find_order", None)
        if find is None:
            return
        try:
            r = find(t["id"])
        except Exception:
            return
        if r is not None and r.filled_qty != t["filled_qty"]:
            self.state.set_ticket(t["id"], filled_qty=r.filled_qty, avg_fill_price=r.avg_fill_price)
            self.audit.append("fill", {"ticket": t["id"], "filled_qty": r.filled_qty, "avg_fill_price": r.avg_fill_price,
                                       "status": r.status}, actor="desk")

    @_locked
    def cancel(self, order_id: str) -> dict[str, Any]:
        ok = self.broker.cancel(order_id)
        self.audit.append("cancel", {"broker_order_id": order_id, "ok": ok}, actor="agent")
        return {"ok": ok}

    @_locked
    def halt(self, reason: str, by: str = "agent") -> dict[str, Any]:
        info = self.state.halt(reason, by)
        self.audit.append("halt", {"reason": reason, "by": by, "at": self.clock()}, actor=by)
        if self.broker is not None:
            try:
                self.book()                                    # pulls resting orders that would add risk
            except BrokerError:
                pass                                           # the heartbeat tries again
        return {"halted": info, "note": "only a human can resume: quantdesk resume"}

    @_locked
    def flatten(self, reason: str, by: str = "agent") -> dict[str, Any]:
        """Engage the kill switch, cancel every open order, then close every position at market.

        This is the emergency exit, so it does not run the pre trade checks: no rate
        limit, trading hours, spread or data problem can keep the desk in a position.
        """
        self.halt(f"flatten: {reason}", by)
        canceled, problems = [], []
        try:
            for w in map(WorkingOrder.parse, self.broker.open_orders() or []):
                try:
                    if self.broker.cancel(w.id):
                        canceled.append(w.id)
                except BrokerError as e:
                    problems.append(f"cancel {w.id}: {e}")
            for _ in range(10):                                # brokers confirm cancels a moment later
                if not self.broker.open_orders():
                    break
                time.sleep(0.2)
        except BrokerError as e:
            problems.append(f"open orders: {e}")
        out = []
        for s, p in sorted(self.broker.positions().items()):
            o = OrderRequest(s, "sell" if p.qty > 0 else "buy", abs(p.qty))
            tid = self.state.new_ticket(asdict(o), {"price": p.price, "mid": p.price, "notional": _r(abs(p.notional)),
                                                    "reducing": True, "emergency": True}, "submitting", 60,
                                        thesis=f"flatten: {reason}")
            out.append({"symbol": s, **self._send(tid, o, actor=by)})
        try:
            left = {s: p.qty for s, p in self.broker.positions().items()}
        except BrokerError as e:
            problems.append(f"positions: {e}")
            left = {}
        res = {"halted": True, "canceled": canceled, "orders": out, "still_open": left,
               "flat": not left and not problems and all(x["ok"] for x in out)}
        if problems:
            res["problems"] = problems
        if not res["flat"]:
            res["next"] = "not flat yet: check desk_status, then call flatten_all again"
        self.audit.append("flatten", {"reason": reason, "canceled": len(canceled), "orders": len(out), "flat": res["flat"],
                                      "problems": problems}, actor=by)
        return res

    # human only (CLI) ----------------------------------------------------
    @_locked
    def resume(self, by: str) -> dict[str, Any]:
        """Resume trading. After a breaker, the human accepts the loss and the stops restart from today's equity."""
        was = self.state.halted()
        if was and was["by"] == "breaker":
            self.state.put("rebase", "1")
        self.state.resume()
        self.audit.append("resume", {"was": was}, actor=f"human:{by}")
        out = {"resumed": True, "was": was}
        if was and was["by"] == "breaker":
            out["note"] = "daily loss and drawdown stops now measure from current equity"
        return out

    @_locked
    def decide(self, ticket_id: str, approve: bool, by: str) -> dict[str, Any]:
        t = self.state.ticket(ticket_id)
        status = "approved" if approve else "rejected"
        expires = self.clock() + self.policy.desk.ticket_ttl_seconds if approve else None
        if not t or t["status"] != "pending_approval" or not self.state.decide(ticket_id, status, by, expires):
            return {"ok": False, "error": f"ticket {ticket_id} is not waiting for approval"}
        self.audit.append(status, {"ticket": ticket_id, "order": t["order"]}, actor=f"human:{by}")
        return {"ok": True, "ticket": ticket_id, "status": status}

    @_locked
    def resolve(self, ticket_id: str, sent: bool, by: str) -> dict[str, Any]:
        """A human settles an unconfirmed order after looking at the broker's own screen."""
        t = self.state.ticket(ticket_id)
        if not t or t["status"] not in ("submitting", "unknown"):
            return {"ok": False, "error": f"ticket {ticket_id} is not waiting for an answer"}
        status = "submitted" if sent else "not_sent"
        self.state.set_ticket(ticket_id, status=status)
        self.audit.append("resolved", {"ticket": ticket_id, "status": status}, actor=f"human:{by}")
        return {"ok": True, "ticket": ticket_id, "status": status}
