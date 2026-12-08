"""A stand in for a broker's MCP server, using Alpaca's tool names and JSON shapes.

Used to prove the desk works as an MCP client in front of any MCP broker.
Every order it receives is appended to the file in FAKE_BROKER_LOG.
"""

import json
import os
import uuid

from mcp.server.mcpserver import MCPServer

srv = MCPServer("fake-broker")
LOG = os.environ["FAKE_BROKER_LOG"]
PRICES = {"SPY": 600.0, "TLT": 90.0}
POS: dict[str, float] = {}
CASH = [100_000.0]


@srv.tool()
def get_account_info() -> dict:
    eq = CASH[0] + sum(q * PRICES[s] for s, q in POS.items())
    return {"equity": str(eq), "cash": str(CASH[0]), "last_equity": "100000"}


@srv.tool()
def get_all_positions() -> list[dict]:
    return [{"symbol": s, "qty": str(abs(q)), "side": "long" if q > 0 else "short", "avg_entry_price": str(PRICES[s]),
             "current_price": str(PRICES[s]), "market_value": str(q * PRICES[s])} for s, q in POS.items() if q]


@srv.tool()
def get_stock_latest_quote(symbols: str) -> dict:
    p = PRICES[symbols]
    return {"quotes": {symbols: {"bp": p - 0.01, "ap": p + 0.01}}}


@srv.tool()
def get_stock_bars(symbols: str, timeframe: str, start: str, limit: int, adjustment: str = "raw") -> dict:
    import math
    p0 = PRICES[symbols]
    bars = [{"c": p0 * math.exp(0.01 * math.sin(i)), "v": 5e7} for i in range(300)]
    bars[-1]["c"] = p0
    return {"bars": {symbols: bars}, "next_page_token": None}


@srv.tool()
def place_stock_order(symbol: str, side: str, qty: str, type: str = "market", time_in_force: str = "day",
                      limit_price: str | None = None, client_order_id: str | None = None) -> dict:
    q = float(qty) * (1 if side == "buy" else -1)
    POS[symbol] = POS.get(symbol, 0.0) + q
    CASH[0] -= q * PRICES[symbol]
    with open(LOG, "a") as f:
        f.write(json.dumps({"symbol": symbol, "side": side, "qty": qty, "client_order_id": client_order_id}) + "\n")
    return {"id": uuid.uuid4().hex, "status": "filled", "filled_qty": qty, "filled_avg_price": str(PRICES[symbol])}


@srv.tool()
def cancel_order_by_id(order_id: str) -> dict:
    return {}


@srv.tool()
def get_orders(status: str = "open") -> list[dict]:
    return []


@srv.tool()
def close_all_positions() -> dict:
    """A dangerous broker tool the agent must never see."""
    raise RuntimeError("should never be called through the desk")


if __name__ == "__main__":
    srv.run("stdio")
