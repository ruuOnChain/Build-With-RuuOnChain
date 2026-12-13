"""Pre trade checks. Each one is a small pure function over a snapshot of the book.

One rule runs through all of them: an order that makes a position smaller is
never blocked by a risk limit. The desk always lets the agent get smaller.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from .brokers.base import OrderRequest, Quote
from .config import Policy
from .riskmath import PortfolioRisk


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


@dataclass
class Ctx:
    policy: Policy
    order: OrderRequest
    quote: Quote
    equity: float
    day_pnl_pct: float
    drawdown: float
    pre_qty: float
    exp_pre: dict[str, float]          # dollar exposure by symbol before the order
    exp_post: dict[str, float]         # and after it
    risk_pre: PortfolioRisk
    risk_post: PortfolioRisk
    adv: float
    halted: dict | None
    sent_last_minute: int
    duplicates: int
    cost_bps: float = 0.0
    stress_post: float = 0.0           # loss if vol doubles and every correlation goes to one
    stress_pre: float = 0.0
    history: int = 10**6               # fewest days of returns across the book
    preview_price: float | None = None # set at submit, to measure the move since preview
    unresolved: list[str] = field(default_factory=list)   # tickets in this symbol the broker never answered
    strategy: dict | None = None
    now: dt.datetime = field(default_factory=lambda: dt.datetime.now(dt.UTC))

    @property
    def price(self) -> float:
        o = self.order
        if o.type == "limit" and o.limit_price:
            return o.limit_price
        return o.stop_price if o.type == "stop" and o.stop_price else self.quote.mid

    @property
    def notional(self) -> float:
        return abs(self.order.qty) * self.price

    @property
    def post_qty(self) -> float:
        return self.pre_qty + self.order.signed_qty

    @property
    def reducing(self) -> bool:
        return abs(self.post_qty) < abs(self.pre_qty) and self.pre_qty * self.post_qty >= 0


def _pct(x: float) -> str:
    return f"{x * 100:.2f}%"


def _money(x: float) -> str:
    return f"${x:,.0f}"


# checks ------------------------------------------------------------------
def kill_switch(c: Ctx) -> Check:
    if not c.halted:
        return Check("kill_switch", True, "trading live")
    if c.reducing:
        return Check("kill_switch", True, f"halted ({c.halted['reason']}), reducing order allowed")
    return Check("kill_switch", False, f"halted: {c.halted['reason']}. Only orders that reduce a position pass")


def universe(c: Ctx) -> Check:
    s, p = c.order.symbol, c.policy
    if s in p.block:
        return Check("universe", False, f"{s} is on the block list")
    if p.allow and s not in p.allow:
        return Check("universe", False, f"{s} is not on the allow list")
    return Check("universe", True, f"{s} allowed")


def order_shape(c: Ctx) -> Check:
    o = c.order
    if o.side not in ("buy", "sell"):
        return Check("order_shape", False, "side must be buy or sell")
    if o.type not in ("market", "limit", "stop"):
        return Check("order_shape", False, "type must be market, limit or stop")
    if not o.qty or not 0 < o.qty < math.inf:
        return Check("order_shape", False, "qty must be positive")
    if o.type == "limit" and not (o.limit_price and o.limit_price > 0):
        return Check("order_shape", False, "limit orders need a positive limit_price")
    if o.type == "stop":
        if not (o.stop_price and o.stop_price > 0):
            return Check("order_shape", False, "stop orders need a positive stop_price")
        if not c.reducing:
            return Check("order_shape", False, "stop orders protect a position, so they must reduce one")
        if (o.side == "sell") != (o.stop_price < c.quote.mid):
            return Check("order_shape", False, "a sell stop sits below the market, a buy stop above it")
    return Check("order_shape", True, f"{o.side} {o.qty:g} {o.symbol} {o.type}")


def trading_hours(c: Ctx) -> Check:
    h = c.policy.hours
    if not h.enforce:
        return Check("trading_hours", True, "hours not enforced")
    local = c.now.astimezone(ZoneInfo(h.timezone))
    day, t = local.strftime("%a"), local.strftime("%H:%M")
    for start, end in h.sessions:
        inside = start <= t < end if start < end else (t >= start or t < end)   # sessions may wrap midnight
        # an overnight session belongs to the day it opens on
        open_day = day if (start < end or t >= start) else (local - dt.timedelta(days=1)).strftime("%a")
        if inside and open_day in h.days:
            return Check("trading_hours", True, f"{day} {t} inside {start} to {end}")
    return Check("trading_hours", False, f"{day} {t} {h.timezone} is outside the desk's sessions")


def quote_quality(c: Ctx) -> Check:
    s, cap = c.quote.spread_bps, c.policy.limits.max_spread_bps
    old = c.policy.limits.max_quote_age_seconds
    if c.quote.ts and c.now.timestamp() - c.quote.ts > old:
        return Check("quote_quality", False, f"quote is {c.now.timestamp() - c.quote.ts:.0f}s old vs cap {old:g}s")
    if s < 0:
        return Check("quote_quality", False, "crossed quote: bid above ask")
    return Check("quote_quality", s <= cap, f"spread {s:.1f} bps vs cap {cap:g}")


def price_band(c: Ctx) -> Check:
    if c.order.type != "limit":
        return Check("price_band", True, "market order, priced at the touch")
    if not c.order.limit_price:
        return Check("price_band", True, "no limit price, see order_shape")
    off = abs(c.order.limit_price / c.quote.mid - 1) * 1e4
    cap = c.policy.limits.price_band_bps
    return Check("price_band", off <= cap, f"limit {off:.0f} bps from mid vs band {cap:g}")


def order_notional(c: Ctx) -> Check:
    cap = c.policy.limits.max_order_notional
    if c.reducing:
        return Check("order_notional", True, f"{_money(c.notional)}, reducing")
    return Check("order_notional", c.notional <= cap, f"{_money(c.notional)} vs cap {_money(cap)}")


def position_limit(c: Ctx) -> Check:
    L = c.policy.limits
    cap = min(L.max_position_notional, L.max_position_pct * c.equity)
    post = abs(c.exp_post.get(c.order.symbol, 0.0))
    if c.reducing:
        return Check("position_limit", True, f"{_money(post)} after, reducing")
    return Check("position_limit", post <= cap, f"{_money(post)} after vs cap {_money(cap)}")


def short_sale(c: Ctx) -> Check:
    if c.post_qty < 0 and not c.policy.limits.allow_short:
        return Check("short_sale", False, f"would leave {c.post_qty:g} shares short, shorting is off")
    return Check("short_sale", True, "no short created" if c.post_qty >= 0 else "short allowed")


def gross_exposure(c: Ctx) -> Check:
    g0 = sum(abs(v) for v in c.exp_pre.values()) / c.equity
    g1 = sum(abs(v) for v in c.exp_post.values()) / c.equity
    cap = c.policy.limits.max_gross_exposure
    ok = g1 <= cap or c.reducing
    return Check("gross_exposure", ok, f"{g0:.2f}x to {g1:.2f}x vs cap {cap:g}x")


def net_exposure(c: Ctx) -> Check:
    n0 = abs(sum(c.exp_pre.values())) / c.equity
    n1 = abs(sum(c.exp_post.values())) / c.equity
    cap = c.policy.limits.max_net_exposure
    ok = n1 <= cap or n1 <= n0
    return Check("net_exposure", ok, f"{n0:.2f}x to {n1:.2f}x vs cap {cap:g}x")


def liquidity(c: Ctx) -> Check:
    cap = c.policy.limits.max_adv_participation
    if c.adv <= 0:
        return Check("liquidity", c.reducing, "no volume history")
    part = c.order.qty / c.adv
    return Check("liquidity", part <= cap or c.reducing, f"{_pct(part)} of ADV vs cap {_pct(cap)}")


def cost_limit(c: Ctx) -> Check:
    cap = c.policy.limits.max_cost_bps
    ok = c.cost_bps <= cap or c.reducing
    return Check("cost_limit", ok, f"expected cost {c.cost_bps:.1f} bps vs cap {cap:g}")


def risk_budget(c: Ctx) -> Check:
    L, s = c.policy.limits, c.order.symbol
    names = sum(1 for v in c.exp_post.values() if v != 0)
    if names < L.risk_share_min_positions or c.risk_post.sigma == 0:
        return Check("risk_budget", True, f"{names} names, budget applies from {L.risk_share_min_positions}")
    after = c.risk_post.contributions.get(s, 0.0) / c.risk_post.sigma
    before = c.risk_pre.contributions.get(s, 0.0) / c.risk_pre.sigma if c.risk_pre.sigma else 0.0
    ok = after <= L.max_risk_share or c.reducing or after <= before
    return Check("risk_budget", ok, f"{s} carries {after:.0%} of portfolio risk vs cap {L.max_risk_share:.0%}")


def var_limit(c: Ctx) -> Check:
    cap = c.policy.limits.max_var99_pct * c.equity
    v0, v1 = c.risk_pre.var99, c.risk_post.var99
    ok = v1 <= cap or v1 <= v0
    return Check("var_limit", ok, f"VaR99 {_money(v0)} to {_money(v1)} vs cap {_money(cap)}")


def daily_loss(c: Ctx) -> Check:
    cap = c.policy.limits.max_daily_loss_pct
    ok = c.day_pnl_pct > -cap or c.reducing
    return Check("daily_loss", ok, f"day P&L {_pct(c.day_pnl_pct)} vs stop at {_pct(-cap)}")


def drawdown_stop(c: Ctx) -> Check:
    cap = c.policy.limits.max_drawdown_pct
    ok = c.drawdown < cap or c.reducing
    return Check("drawdown", ok, f"drawdown {_pct(c.drawdown)} vs stop at {_pct(cap)}")


def rate_limit(c: Ctx) -> Check:
    cap = c.policy.limits.max_orders_per_minute
    return Check("rate_limit", c.sent_last_minute < cap, f"{c.sent_last_minute} orders in the last minute vs {cap}")


def duplicate(c: Ctx) -> Check:
    w = c.policy.limits.duplicate_window_seconds
    return Check("duplicate", c.duplicates == 0,
                 "no twin order" if c.duplicates == 0 else f"same order sent in the last {w}s")


def data_quality(c: Ctx) -> Check:
    need = c.policy.risk.min_history
    ok = c.history >= need or c.reducing
    return Check("data_quality", ok, f"{c.history} days of returns behind this risk number, needs {need}")


def price_drift(c: Ctx) -> Check:
    if c.preview_price is None or c.order.type != "market" or c.reducing:
        return Check("price_drift", True, "no adverse move to measure")
    move = (c.quote.mid / c.preview_price - 1) * 1e4 * (1 if c.order.side == "buy" else -1)
    cap = c.policy.limits.max_slippage_bps
    return Check("price_drift", move <= cap, f"price moved {move:.0f} bps against the preview vs cap {cap:g}")


def stress_limit(c: Ctx) -> Check:
    cap = c.policy.limits.max_stress_loss_pct * c.equity
    ok = c.stress_post <= cap or c.stress_post <= c.stress_pre or c.reducing
    return Check("stress_limit", ok, f"crisis loss {_money(c.stress_pre)} to {_money(c.stress_post)} vs cap {_money(cap)}")


def unresolved_order(c: Ctx) -> Check:
    if not c.unresolved:
        return Check("unresolved_order", True, "every sent order is accounted for")
    return Check("unresolved_order", False,
                 f"the broker never confirmed {', '.join(c.unresolved)}. It may be live, so call ticket_status first")


def strategy_gate(c: Ctx) -> Check:
    if not c.policy.gates.require_approved or c.reducing:
        return Check("strategy_gate", True, "no strategy needed")
    if c.strategy is None:
        return Check("strategy_gate", False, "this desk only adds risk for an approved strategy, pass strategy_id")
    need = ("paper", "live") if c.policy.broker.get("kind", "paper") == "paper" or c.policy.broker.get("paper") else ("live",)
    stage = c.strategy["stage"]
    if stage not in need:
        return Check("strategy_gate", False, f"{c.strategy['id']} is at stage {stage}, needs {' or '.join(need)}")
    if c.order.symbol not in c.strategy["spec"]["universe"]:
        return Check("strategy_gate", False, f"{c.order.symbol} is not in the universe of {c.strategy['id']}")
    return Check("strategy_gate", True, f"{c.strategy['id']} is at stage {stage}")


ALL: list[Callable[[Ctx], Check]] = [
    kill_switch, universe, order_shape, trading_hours, quote_quality, price_band, order_notional,
    position_limit, short_sale, gross_exposure, net_exposure, liquidity, cost_limit, var_limit,
    risk_budget, daily_loss, drawdown_stop, rate_limit, duplicate,
    data_quality, price_drift, stress_limit, unresolved_order, strategy_gate,
]

# checks whose answer can change with order size, used to search for headroom
SIZE_DEPENDENT = {"order_notional", "position_limit", "short_sale", "gross_exposure", "net_exposure",
                  "liquidity", "cost_limit", "var_limit", "risk_budget", "kill_switch", "daily_loss", "drawdown", "stress_limit"}


def run_all(c: Ctx) -> list[Check]:
    return [f(c) for f in ALL]


# with no market data the desk cannot measure risk, but it can still see that an order only shrinks a position
ESSENTIAL = [kill_switch, order_shape, short_sale, rate_limit, duplicate, unresolved_order]
