from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import Account, Bars, Broker, BrokerError, BrokerUncertain, OrderRequest, OrderResult, Position, Quote, WorkingOrder
from .paper import CsvMarket, PaperBroker, SyntheticMarket

# every key each kind understands, so a typo such as `papr = false` is an error
KEYS = {"paper": {"kind", "cash", "seed", "data", "data_dir", "ticking"},
        "alpaca": {"kind", "paper", "feed"},
        "mcp": {"kind", "preset", "command", "args", "env", "pass_env", "paper"}}


def make_broker(cfg: dict[str, Any], state_dir: str | Path | None = None) -> Broker:
    """Build a broker from the [broker] table of the policy file."""
    kind = cfg.get("kind", "paper")
    if kind not in KEYS:
        raise ValueError(f"unknown broker kind: {kind}")
    if set(cfg) - KEYS[kind]:
        raise ValueError(f"unknown keys in [broker] for {kind}: {sorted(set(cfg) - KEYS[kind])}")
    if kind == "paper":
        data = cfg.get("data", "csv" if cfg.get("data_dir") else "simulated")
        if data == "kraken":
            from .kraken import KrakenMarket
            market: Any = KrakenMarket()
        elif data == "csv":
            market = CsvMarket(cfg["data_dir"])
        elif data == "simulated":
            market = SyntheticMarket(seed=cfg.get("seed", 7), days=1000, ticking=cfg.get("ticking", True))
        else:
            raise ValueError(f"unknown paper data source: {data}")
        return PaperBroker(market, cash=float(cfg.get("cash", 250_000)),
                           path=Path(state_dir) / "paper_account.json" if state_dir else None)
    if kind == "alpaca":
        from .alpaca import AlpacaBroker
        return AlpacaBroker(paper=cfg.get("paper", True), feed=cfg.get("feed", "iex"))
    if kind == "mcp":
        import os

        from mcp.client.stdio import get_default_environment

        from .mcp_upstream import UpstreamMcpBroker
        # the child gets a minimal environment plus only the variables you name
        env = {**get_default_environment(),
               **{k: os.environ[k] for k in cfg.get("pass_env", []) if k in os.environ},
               **cfg.get("env", {})}
        return UpstreamMcpBroker(cfg["command"], cfg.get("args", []), env, cfg.get("preset", "alpaca"))
    raise AssertionError(kind)


__all__ = ["Account", "Bars", "Broker", "BrokerError", "BrokerUncertain", "WorkingOrder",
           "OrderRequest", "OrderResult", "Position", "Quote",
           "PaperBroker", "SyntheticMarket", "CsvMarket", "make_broker"]
