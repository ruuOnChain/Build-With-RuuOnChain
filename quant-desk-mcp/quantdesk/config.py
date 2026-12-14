"""Desk policy: every limit the desk enforces, loaded from one TOML file."""

from __future__ import annotations

import math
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
    approval_window_seconds: int = 3_600      # orders inside this window add up, so splitting does not dodge approval
    max_slippage_bps: float = 75.0            # price may move this far against you between preview and submit
    max_quote_age_seconds: float = 300.0      # reject quotes older than this, when the source gives a time
    max_stress_loss_pct: float = 0.15         # loss if vol doubles and everything moves together, share of equity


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
    min_history: int = 60                     # days of returns a symbol needs before the desk will add to it
    periods_per_year: int = 252               # 365 for markets that never close


@dataclass
class Desk:
    name: str = "quant desk"
    state_dir: str = "./desk_state"
    ticket_ttl_seconds: int = 120
    approval_ttl_seconds: int = 900
    heartbeat_seconds: float = 15.0           # breakers are checked this often even when the agent is silent


@dataclass
class Gates:
    """What a strategy has to show before it moves one stage closer to real money."""

    require_approved: bool = False            # true: new risk needs a strategy a human approved for trading
    min_dsr: float = 0.95                     # deflated Sharpe, counting every backtest the desk has run
    min_oos_sharpe: float = 0.0               # walk forward, out of sample, annualized
    max_backtest_drawdown: float = 0.30
    min_observations: int = 250
    min_paper_days: int = 20
    min_paper_orders: int = 5


@dataclass
class Server:
    profile: str = "full"                     # full | trade | research


@dataclass
class Operator:
    passphrase: str = "auto"                  # auto | always | off


@dataclass
class Policy:
    desk: Desk = field(default_factory=Desk)
    limits: Limits = field(default_factory=Limits)
    hours: Hours = field(default_factory=Hours)
    risk: Risk = field(default_factory=Risk)
    gates: Gates = field(default_factory=Gates)
    server: Server = field(default_factory=Server)
    operator: Operator = field(default_factory=Operator)
    lots: dict[str, float] = field(default_factory=dict)   # smallest tradable step per symbol, "default" for the rest
    allow: list[str] = field(default_factory=list)   # empty list means any symbol
    block: list[str] = field(default_factory=list)
    broker: dict[str, Any] = field(default_factory=lambda: {"kind": "paper"})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Policy:
        def take(dc, key):
            section = raw.get(key, {}) or {}
            known = {f for f in dc.__dataclass_fields__}
            unknown = set(section) - known
            if unknown:
                raise ValueError(f"unknown keys in [{key}]: {sorted(unknown)}")
            return dc(**section)

        sections = {"desk", "limits", "hours", "risk", "gates", "server", "operator", "lots", "universe", "broker"}
        if set(raw) - sections:
            raise ValueError(f"unknown sections: {sorted(set(raw) - sections)}")
        universe = raw.get("universe", {}) or {}
        if set(universe) - {"allow", "block"}:
            raise ValueError(f"unknown keys in [universe]: {sorted(set(universe) - {'allow', 'block'})}")
        p = cls(
            desk=take(Desk, "desk"),
            limits=take(Limits, "limits"),
            hours=take(Hours, "hours"),
            risk=take(Risk, "risk"),
            gates=take(Gates, "gates"),
            server=take(Server, "server"),
            operator=take(Operator, "operator"),
            lots={k if k == "default" else k.upper(): float(v) for k, v in (raw.get("lots") or {}).items()},
            allow=[s.upper() for s in universe.get("allow", [])],
            block=[s.upper() for s in universe.get("block", [])],
            broker=raw.get("broker", {"kind": "paper"}),
        )
        p.validate()
        return p

    def lot(self, symbol: str) -> float:
        return self.lots.get(symbol, self.lots.get("default", 1.0))

    def validate(self) -> None:
        """A limit that cannot work is an error at startup, not a surprise later."""
        for section in (self.limits, self.risk, self.gates, self.desk):
            for k, v in vars(section).items():
                if isinstance(v, (int, float)) and not isinstance(v, bool) and not 0 <= v < math.inf:
                    raise ValueError(f"{k} must be a finite number at or above zero, got {v}")
        for k in ("max_daily_loss_pct", "max_drawdown_pct", "max_var99_pct", "max_stress_loss_pct", "max_risk_share",
                  "max_adv_participation"):
            if getattr(self.limits, k) > 1:
                raise ValueError(f"{k} is a fraction: write 0.02 for 2%, got {getattr(self.limits, k)}")
        if not 0 < self.risk.ewma_lambda < 1:
            raise ValueError("ewma_lambda must be between 0 and 1")
        if self.risk.lookback_days < self.risk.min_history:
            raise ValueError("lookback_days must be at least min_history")
        for value, allowed, name in ((self.risk.var_method, ("parametric", "historical"), "var_method"),
                                     (self.server.profile, ("full", "trade", "research"), "profile"),
                                     (self.operator.passphrase, ("auto", "always", "off"), "passphrase")):
            if value not in allowed:
                raise ValueError(f"{name} must be one of {allowed}, got {value!r}")
        if any(v <= 0 for v in self.lots.values()):
            raise ValueError("lot sizes must be positive")

    @classmethod
    def load(cls, path: str | Path) -> Policy:
        hint = r"Write Windows paths in single quotes: 'C:\Users\me\desk_state'"
        try:
            raw = tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))    # Notepad may add a byte order mark
        except tomllib.TOMLDecodeError as e:
            raise ValueError(f"{path} is not valid TOML: {e}. {hint}") from e
        p = cls.from_dict(raw)
        for x in (p.desk.state_dir, p.broker.get("data_dir") or ""):
            if any(ord(c) < 32 for c in x):                    # "C:\temp" parses, with a tab in the middle
                raise ValueError(f"the path {x!r} in {path} has a control character in it. {hint}")
        # relative paths belong to the policy file, not to whatever folder the MCP client started us in
        home = Path(path).expanduser().resolve().parent
        p.desk.state_dir = str(home / Path(p.desk.state_dir).expanduser())
        if p.broker.get("data_dir"):
            p.broker = {**p.broker, "data_dir": str(home / Path(p.broker["data_dir"]).expanduser())}
        return p
