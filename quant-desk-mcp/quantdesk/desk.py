"""The desk: book, risk, checks, tickets, approvals, breakers and the audit trail.

Order flow
  preview_order  ->  19 checks + pro forma risk + cost  ->  ticket
  submit_order   ->  ticket still valid? approved if needed? checks again on fresh prices
                 ->  broker, with the ticket id as the idempotency key  ->  audit
"""

from __future__ import annotations

import datetime as dt
import math
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from . import checks as ck
from . import riskmath as rm
from .audit import AuditLog
from .brokers.base import Bars, Broker, BrokerError, OrderRequest, Position
from .config import Policy
from .state import DeskState


@dataclass
class Book:
    equity: float
    cash: float
    sod_equity: float
    peak: float
    positions: dict[str, Position]

    @property
    def day_pnl(self) -> float:
        return self.equity - self.sod_equity

    @property
    def day_pnl_pct(self) -> float:
        return self.day_pnl / self.sod_equity if self.sod_equity else 0.0

    @property
    def drawdown(self) -> float:
        return rm.drawdown(self.equity, self.peak)

    def exposures(self) -> dict[str, float]:
        return {s: p.notional for s, p in self.positions.items()}


def _r(x: float, n: int = 2) -> float:
    return round(float(x), n)


class Desk:
    def __init__(self, policy: Policy, broker: Broker, state: DeskState | None = None,
                 audit: AuditLog | None = None, clock=time.time):
        self.policy = policy
        self.broker = broker
        self.clock = clock
        d = Path(policy.desk.state_dir)
        self.state = state or DeskState(d, clock)
        self.audit = audit or AuditLog(d / "audit.jsonl", clock)
        self._bars: dict[tuple[str, str], Bars] = {}

    # time ----------------------------------------------------------------
    def now(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(self.clock(), dt.timezone.utc)

    def today(self) -> str:
        return self.now().astimezone(ZoneInfo(self.policy.hours.timezone)).date().isoformat()

    # book and breakers ---------------------------------------------------
    def book(self) -> Book:
        a = self.broker.account()
        sod = self.state.sod_equity(self.today(), a.sod_equity or a.equity)
        b = Book(a.equity, a.cash, sod, self.state.peak_equity(a.equity), self.broker.positions())
        self._breakers(b)
        return b

    def _breakers(self, b: Book) -> None:
        if self.state.halted():
            return
        L = self.policy.limits
        reason = None
        if b.day_pnl_pct <= -L.max_daily_loss_pct:
            reason = f"daily loss limit: down {abs(b.day_pnl_pct):.2%} on the day, stop is {L.max_daily_loss_pct:.2%}"
        elif b.drawdown >= L.max_drawdown_pct:
            reason = f"drawdown stop: {b.drawdown:.2%} below peak equity, stop is {L.max_drawdown_pct:.2%}"
        if reason:
            info = self.state.halt(reason, by="breaker")
            self.audit.append("halt", {**info, "equity": _r(b.equity)}, actor="breaker")

    # market data and risk ------------------------------------------------
    def bars(self, symbol: str) -> Bars:
        key = (symbol, self.today())
        if key not in self._bars:
            self._bars[key] = self.broker.history(symbol, self.policy.risk.lookback_days)
        return self._bars[key]

    def _cov(self, symbols: list[str]) -> tuple[np.ndarray, np.ndarray]:
        rets = [rm.log_returns(self.bars(s).closes) for s in symbols]
        T = min(len(r) for r in rets)
        R = np.column_stack([r[-T:] for r in rets])
        return R, rm.ewma_cov(R, self.policy.risk.ewma_lambda)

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

    def cost(self, symbol: str, qty: float, quote=None) -> dict[str, float]:
        q = quote or self.broker.quote(symbol)
        bps = rm.impact_bps(qty, self.bars(symbol).adv, self.sigma_daily(symbol), q.spread_bps / 2,
                            self.policy.risk.impact_coefficient)
        return {"bps": _r(bps, 1), "dollars": _r(bps / 1e4 * abs(qty) * q.mid)}

    # evaluation ----------------------------------------------------------
    def _ctx(self, o: OrderRequest, b: Book, quote, exclude_ticket: str | None = None) -> ck.Ctx:
        exp_pre = b.exposures()
        pre_qty = b.positions[o.symbol].qty if o.symbol in b.positions else 0.0
        exp_post = dict(exp_pre)
        exp_post[o.symbol] = (pre_qty + o.signed_qty) * quote.mid
        L = self.policy.limits
        recent = self.state.sent_since(60)
        twins = [r for r in self.state.sent_since(L.duplicate_window_seconds)
                 if r[1] == o.symbol and r[2] == o.side and abs(r[3] - o.qty) < 1e-9]
        return ck.Ctx(
            policy=self.policy, order=o, quote=quote, equity=b.equity, day_pnl_pct=b.day_pnl_pct,
            drawdown=b.drawdown, pre_qty=pre_qty, exp_pre=exp_pre, exp_post=exp_post,
            risk_pre=self.portfolio_risk(exp_pre), risk_post=self.portfolio_risk(exp_post),
            adv=self.bars(o.symbol).adv, halted=self.state.halted(), sent_last_minute=len(recent),
            duplicates=len(twins), now=self.now(), cost_bps=self.cost(o.symbol, o.qty, quote)["bps"],
        )

    def evaluate(self, o: OrderRequest, b: Book | None = None, quote=None) -> dict[str, Any]:
        b = b or self.book()
        try:
            quote = quote or self.broker.quote(o.symbol)
            self.bars(o.symbol)
        except BrokerError as e:
            c = ck.Check("market_data", False, str(e))
            return {"ok": False, "checks": [c], "failed": [c], "pro_forma": {}, "needs_approval": False}
        c = self._ctx(o, b, quote)
        results = ck.run_all(c)
        failed = [r for r in results if not r.ok]
        needs_approval = (not c.reducing) and c.notional >= self.policy.limits.approval_notional
        cost = self.cost(o.symbol, o.qty, quote)
        pro_forma = {
            "price": _r(c.price), "notional": _r(c.notional), "position_before": c.pre_qty,
            "position_after": c.post_qty, "reducing": c.reducing,
            "weight_after": _r(c.exp_post[o.symbol] / b.equity, 4),
            "var99_before": _r(c.risk_pre.var99), "var99_after": _r(c.risk_post.var99),
            "es975_after": _r(c.risk_post.es975),
            "adv_participation": _r(o.qty / c.adv, 6) if c.adv else None,
            "cost_bps": cost["bps"], "cost_dollars": cost["dollars"],
        }
        return {"ok": not failed, "checks": results, "failed": failed, "pro_forma": pro_forma,
                "needs_approval": needs_approval, "ctx": c}

    def headroom(self, o: OrderRequest, b: Book, quote) -> float:
        """Largest whole share size that passes every size dependent check."""
        def passes(q: float) -> bool:
            c = self._ctx(OrderRequest(o.symbol, o.side, q, o.type, o.limit_price), b, quote)
            return all(r.ok for r in ck.run_all(c) if r.name in ck.SIZE_DEPENDENT)
        lo, hi = 0, max(1, int(o.qty))
        if passes(hi):
            return float(hi)
        while hi - lo > 1:
            mid = (lo + hi) // 2
            lo, hi = (mid, hi) if passes(mid) else (lo, mid)
        return float(lo)

    # agent facing actions ------------------------------------------------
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
                "daily_loss_left": _r(L.max_daily_loss_pct * b.sod_equity + b.day_pnl),
                "var99_left": _r(L.max_var99_pct * b.equity - r.var99),
            },
            "positions": {s: {"qty": p.qty, "price": _r(p.price), "notional": _r(p.notional)}
                          for s, p in sorted(b.positions.items())},
            "pending_approvals": len(self.state.pending()),
        }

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
                       "vol_annual": _r(vol * math.sqrt(252), 4),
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

    def size_position(self, symbol: str, side: str = "buy", risk_budget_pct: float | None = None) -> dict[str, Any]:
        symbol = symbol.upper()
        b = self.book()
        q = self.broker.quote(symbol)
        budget = risk_budget_pct or self.policy.risk.risk_budget_pct
        sig = self.sigma_daily(symbol)
        target = math.floor(rm.vol_target_qty(q.mid, sig, b.equity, budget))
        ceiling = int(self.policy.limits.max_gross_exposure * b.equity / q.mid) + 1
        room = self.headroom(OrderRequest(symbol, side, ceiling), b, q)
        suggested = int(min(target, room))
        out = {"symbol": symbol, "price": _r(q.mid), "vol_daily": _r(sig, 5), "vol_annual": _r(sig * math.sqrt(252), 4),
               "risk_budget_pct": budget, "vol_target_qty": target, "max_qty_within_limits": int(room),
               "suggested_qty": suggested, "suggested_notional": _r(suggested * q.mid)}
        if suggested:
            out["cost"] = self.cost(symbol, suggested, q)
            out["needs_approval"] = suggested * q.mid >= self.policy.limits.approval_notional
        return out

    def preview(self, symbol: str, side: str, qty: float, order_type: str = "market",
                limit_price: float | None = None) -> dict[str, Any]:
        o = OrderRequest(symbol.upper(), side.lower(), float(qty), order_type.lower(), limit_price)
        b = self.book()
        ev = self.evaluate(o, b)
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
        tid = self.state.new_ticket(order, ev["pro_forma"], status, ttl)
        res.update(ticket_id=tid, status=status, expires_in_s=ttl)
        if ev["needs_approval"]:
            res["next"] = f"notional at or above approval line; a human runs: quantdesk approve {tid}"
        else:
            res["next"] = f"call submit_order with ticket_id {tid} within {ttl}s"
        self.audit.append("preview", {"ticket": tid, "order": order, "pro_forma": ev["pro_forma"], "status": status},
                          actor="agent")
        return res

    def submit(self, ticket_id: str) -> dict[str, Any]:
        t = self.state.ticket(ticket_id)
        if t is None:
            return {"ok": False, "error": f"unknown ticket {ticket_id}"}
        st = t["status"]
        if st == "submitted":
            return {"ok": True, "status": "submitted", "broker_order_id": t["broker_order_id"], "note": "already sent"}
        if st == "pending_approval":
            return {"ok": False, "status": st, "next": f"waiting for a human: quantdesk approve {ticket_id}"}
        if st not in ("previewed", "approved"):
            return {"ok": False, "status": st, "next": "preview the order again"}

        o = OrderRequest(**t["order"])
        ev = self.evaluate(o)                                 # fresh prices, fresh book
        if not ev["ok"]:
            failed = [asdict(c) for c in ev["failed"]]
            self.state.set_ticket(ticket_id, status="blocked_on_recheck")
            self.audit.append("submit_blocked", {"ticket": ticket_id, "failed": failed}, actor="agent")
            return {"ok": False, "status": "blocked_on_recheck", "failed": failed}
        if ev["needs_approval"] and st != "approved":
            self.state.set_ticket(ticket_id, status="pending_approval")
            return {"ok": False, "status": "pending_approval", "next": f"quantdesk approve {ticket_id}"}
        if not self.state.claim_for_submit(ticket_id, st):
            return {"ok": False, "status": "in_flight", "note": "this ticket is already being sent"}

        o.client_order_id = ticket_id                         # idempotency key at the broker
        try:
            r = self.broker.submit(o)
        except BrokerError as e:
            self.state.set_ticket(ticket_id, status="error")
            self.audit.append("broker_error", {"ticket": ticket_id, "error": str(e)}, actor="desk")
            return {"ok": False, "status": "error", "error": str(e)}
        self.state.record_sent(o.symbol, o.side, o.qty)
        self.state.set_ticket(ticket_id, status="submitted", broker_order_id=r.id)
        fill = {"ticket": ticket_id, "broker_order_id": r.id, "status": r.status, "filled_qty": r.filled_qty,
                "avg_fill_price": r.avg_fill_price}
        self.audit.append("submit", {**fill, "order": asdict(o)}, actor="agent")
        return {"ok": True, **fill}

    def ticket(self, ticket_id: str) -> dict[str, Any]:
        t = self.state.ticket(ticket_id)
        return t or {"error": f"unknown ticket {ticket_id}"}

    def cancel(self, order_id: str) -> dict[str, Any]:
        ok = self.broker.cancel(order_id)
        self.audit.append("cancel", {"broker_order_id": order_id, "ok": ok}, actor="agent")
        return {"ok": ok}

    def halt(self, reason: str, by: str = "agent") -> dict[str, Any]:
        info = self.state.halt(reason, by)
        self.audit.append("halt", info, actor=by)
        return {"halted": info, "note": "only a human can resume: quantdesk resume"}

    def flatten(self, reason: str, by: str = "agent") -> dict[str, Any]:
        """Engage the kill switch, then close every position with market orders."""
        self.halt(f"flatten: {reason}", by)
        out = []
        for s, p in sorted(self.book().positions.items()):
            side = "sell" if p.qty > 0 else "buy"
            pv = self.preview(s, side, abs(p.qty))
            out.append(self.submit(pv["ticket_id"]) if pv.get("ticket_id") else pv)
        return {"halted": True, "orders": out}

    # human only (CLI) ----------------------------------------------------
    def resume(self, by: str) -> dict[str, Any]:
        was = self.state.halted()
        self.state.resume()
        self.audit.append("resume", {"was": was}, actor=f"human:{by}")
        return {"resumed": True, "was": was}

    def decide(self, ticket_id: str, approve: bool, by: str) -> dict[str, Any]:
        t = self.state.ticket(ticket_id)
        if not t or t["status"] != "pending_approval":
            return {"ok": False, "error": f"ticket {ticket_id} is not waiting for approval"}
        status = "approved" if approve else "rejected"
        extra = {"expires": self.clock() + self.policy.desk.ticket_ttl_seconds} if approve else {}
        self.state.set_ticket(ticket_id, status=status, decided_by=by, **extra)
        self.audit.append(status, {"ticket": ticket_id, "order": t["order"]}, actor=f"human:{by}")
        return {"ok": True, "ticket": ticket_id, "status": status}
