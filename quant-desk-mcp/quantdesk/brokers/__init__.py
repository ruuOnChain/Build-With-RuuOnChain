from __future__ import annotations

from typing import Any

from .base import Account, Bars, Broker, BrokerError, OrderRequest, OrderResult, Position, Quote
from .paper import CsvMarket, PaperBroker, SyntheticMarket


def make_broker(cfg: dict[str, Any]) -> Broker:
    """Build a broker from the [broker] table of the policy file."""
    kind = cfg.get("kind", "paper")
    if kind == "paper":
        market = CsvMarket(cfg["data_dir"]) if cfg.get("data_dir") else SyntheticMarket(seed=cfg.get("seed", 7))
        return PaperBroker(market, cash=float(cfg.get("cash", 250_000)))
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
    raise ValueError(f"unknown broker kind: {kind}")


__all__ = ["Account", "Bars", "Broker", "BrokerError", "OrderRequest", "OrderResult", "Position", "Quote",
           "PaperBroker", "SyntheticMarket", "CsvMarket", "make_broker"]
