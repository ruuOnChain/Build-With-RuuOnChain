"""End to end over MCP: an agent client talking to the desk, and the desk talking to an MCP broker."""

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

from quantdesk import Desk, Policy
from quantdesk.brokers.mcp_upstream import UpstreamMcpBroker
from quantdesk.server import build_server

HERE = Path(__file__).parent
AGENT_TOOLS = {"desk_status", "risk_report", "get_quote", "size_position", "estimate_cost", "preview_order",
               "submit_order", "ticket_status", "list_orders", "cancel_order", "halt_trading", "flatten_all"}


def run(coro):
    return asyncio.run(coro)


def test_agent_sees_desk_tools_only(desk):
    async def go():
        async with Client(build_server(desk)) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert names == AGENT_TOOLS
            assert not names & {"resume", "approve", "resume_trading", "approve_order"}
            assert "19 pre trade checks" in c.instructions
    run(go())


def test_agent_trades_through_tools(desk):
    async def go():
        async with Client(build_server(desk)) as c:
            size = (await c.call_tool("size_position", {"symbol": "BOND_A"})).structured_content
            qty = min(size["suggested_qty"], 100)
            pv = (await c.call_tool("preview_order", {"symbol": "BOND_A", "side": "buy", "qty": qty})).structured_content
            assert pv["ok"] and pv["checks_passed"] == 19
            r = (await c.call_tool("submit_order", {"ticket_id": pv["ticket_id"]})).structured_content
            assert r["ok"] and r["filled_qty"] == qty
            st = (await c.call_tool("desk_status", {})).structured_content
            assert st["positions"]["BOND_A"]["qty"] == qty
            h = (await c.call_tool("halt_trading", {"reason": "test"})).structured_content
            assert h["halted"]["by"] == "agent"
            pol = await c.read_resource("desk://policy")
            assert json.loads(pol.contents[0].text)["limits"]["max_order_notional"] == 25_000
    run(go())


def test_desk_in_front_of_an_mcp_broker(tmp_path, clock):
    log = tmp_path / "orders.jsonl"
    env = {**os.environ, "FAKE_BROKER_LOG": str(log)}
    broker = UpstreamMcpBroker(sys.executable, [str(HERE / "fake_alpaca_mcp.py")], env=env, preset="alpaca")
    try:
        assert "close_all_positions" in {t["name"] for t in broker.tools()}   # exists upstream ...
        p = Policy()
        p.desk.state_dir = str(tmp_path / "state")
        desk = Desk(p, broker, clock=clock)
        pv = desk.preview("SPY", "buy", 10)
        assert pv["ok"], pv
        assert desk.submit(pv["ticket_id"])["ok"]
        big = desk.preview("SPY", "buy", 1000)                                # $600k, blocked at the desk
        assert not big["ok"]
        sent = [json.loads(x) for x in log.read_text().splitlines()]
        assert sent == [{"symbol": "SPY", "side": "buy", "qty": "10", "client_order_id": pv["ticket_id"]}]
        assert desk.status()["positions"]["SPY"]["qty"] == 10
    finally:
        broker.close()

    async def agent_view():                                                   # ... but the agent never sees it
        async with Client(build_server(desk)) as c:
            assert "close_all_positions" not in {t.name for t in (await c.list_tools()).tools}
    run(agent_view())


def test_real_server_process_over_stdio(tmp_path):
    policy = tmp_path / "policy.toml"
    policy.write_text(f'[desk]\nstate_dir = "{tmp_path / "state"}"\n[hours]\nenforce = false\n[broker]\nkind = "paper"\n')
    params = StdioServerParameters(command=sys.executable, args=["-m", "quantdesk.cli", "--policy", str(policy), "serve"])

    async def go():
        async with Client(params) as c:
            st = (await c.call_tool("desk_status", {})).structured_content
            assert st["equity"] == 250_000 and st["broker"] == "paper"
            pv = (await c.call_tool("preview_order", {"symbol": "TECH_A", "side": "buy", "qty": 10})).structured_content
            assert pv["ok"]
    run(go())
