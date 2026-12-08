"""Desk policy: every limit the desk enforces, loaded from one TOML file."""

from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Limits:
    max_order_notional: float = 25_000.0      # $ per order
    max_position_notional: float = 50_000.0   # $ per symbol, after the trade
    max_position_pct: float = 0.20            # per symbol, as a share of equity
    max_gross_exposure: float = 1.50          # sum |positions| / equity
    max_net_exposure: float = 1.00            # |sum positions| / equity
    max_daily_loss_pct: float = 0.02          # breaker: halt at this loss on the day
    max_drawdown_pct: float = 0.08            # breaker: halt at this fall from peak equity
    max_var99_pct: float = 0.03               # one day 99% VaR, pro forma, as a share of equity
    max_adv_participation: float = 0.01       # order size / 20 day average daily volume
    max_cost_bps: float = 30.0                # expected cost: half spread plus square root impact
    max_risk_share: float = 0.50              # no position carries more than this share of portfolio risk
    risk_share_min_positions: int = 3         # the risk budget applies once the book holds this many names
    price_band_bps: float = 150.0             # limit price must sit within this band of mid
    max_spread_bps: float = 50.0              # market orders need a sane quote
    max_orders_per_minute: int = 10
    duplicate_window_seconds: int = 30
    allow_short: bool = False
    approval_notional: float = 20_000.0       # at or above this, a human approves


@dataclass
class Hours:
    timezone: str = "America/New_York"
    sessions: list[list[str]] = field(default_factory=lambda: [["09:30", "16:00"]])
    days: list[str] = field(default_factory=lambda: ["Mon", "Tue", "Wed", "Thu", "Fri"])
    enforce: bool = True


@dataclass
class Risk:
    ewma_lambda: float = 0.94                 # RiskMetrics daily decay
    lookback_days: int = 250
    var_method: str = "parametric"            # parametric | historical
    risk_budget_pct: float = 0.002            # default sizing: one day vol of the new position, share of equity
    impact_coefficient: float = 1.0           # Y in the square root impact law


@dataclass
class Desk:
    name: str = "quant desk"
    state_dir: str = "./desk_state"
    ticket_ttl_seconds: int = 120
    approval_ttl_seconds: int = 900


@dataclass
class Policy:
    desk: Desk = field(default_factory=Desk)
    limits: Limits = field(default_factory=Limits)
    hours: Hours = field(default_factory=Hours)
    risk: Risk = field(default_factory=Risk)
    allow: list[str] = field(default_factory=list)   # empty list means any symbol
    block: list[str] = field(default_factory=list)
    broker: dict[str, Any] = field(default_factory=lambda: {"kind": "paper"})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Policy":
        def take(dc, key):
            section = raw.get(key, {}) or {}
            known = {f for f in dc.__dataclass_fields__}
            unknown = set(section) - known
            if unknown:
                raise ValueError(f"unknown keys in [{key}]: {sorted(unknown)}")
            return dc(**section)

        universe = raw.get("universe", {}) or {}
        return cls(
            desk=take(Desk, "desk"),
            limits=take(Limits, "limits"),
            hours=take(Hours, "hours"),
            risk=take(Risk, "risk"),
            allow=[s.upper() for s in universe.get("allow", [])],
            block=[s.upper() for s in universe.get("block", [])],
            broker=raw.get("broker", {"kind": "paper"}),
        )

    @classmethod
    def load(cls, path: str | Path) -> "Policy":
        with open(path, "rb") as f:
            return cls.from_dict(tomllib.load(f))
