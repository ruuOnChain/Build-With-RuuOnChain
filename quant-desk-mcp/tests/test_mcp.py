"""End to end over MCP: an agent client talking to the desk, and the desk talking to an MCP broker."""

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

from quantdesk import Desk, Policy
from quantdesk.brokers.mcp_upstream import UpstreamMcpBroker
from quantdesk.checks import ALL
from quantdesk.server import build_server

HERE = Path(__file__).parent
AGENT_TOOLS = {"desk_status", "risk_report", "get_quote", "size_position", "estimate_cost", "preview_order",
               "submit_order", "ticket_status", "list_orders", "cancel_order", "halt_trading", "flatten_all", "stress_test",
               "validate_var", "daily_brief", "execution_report", "journal", "rebalance_plan", "strategy_status", "show_desk"}
ORDER_TOOLS = {"preview_order", "submit_order", "cancel_order", "halt_trading", "flatten_all", "size_position"}
HUMAN_ONLY = {"resume", "approve", "resume_trading", "approve_order", "go_live", "resolve"}


def run(coro):
    return asyncio.run(coro)


def names(desk, profile):
    async def go():
        async with Client(build_server(desk, profile=profile)) as c:
            assert f"{len(ALL)} pre trade checks" in c.instructions
            return {t.name for t in (await c.list_tools()).tools}
    return run(go())


def test_profiles(desk):
    trade, research, full = (names(desk, p) for p in ("trade", "research", "full"))
    assert trade == AGENT_TOOLS
    assert not research & ORDER_TOOLS
    assert full == trade | research
    assert not full & HUMAN_ONLY


def test_desk_panel_is_an_mcp_app(desk):
    async def go():
        async with Client(build_server(desk)) as c:
            tool = next(t for t in (await c.list_tools()).tools if t.name == "show_desk")
            uri = tool.meta["ui"]["resourceUri"]
            page = (await c.read_resource(uri)).contents[0]
            assert page.mime_type == "text/html;profile=mcp-app" and "ui/initialize" in page.text
            d = (await c.call_tool("show_desk", {})).structured_content
            assert {x["name"] for x in d["limits"]} >= {"Daily loss", "Drawdown"} and d["status"]["equity"] == 250_000
    run(go())


def test_research_through_tools(desk):
    async def go():
        async with Client(build_server(desk, profile="research")) as c:
            async def call(tool, **a):
                return (await c.call_tool(tool, a)).structured_content
            s = await call("create_strategy", name="m", universe=["TECH_A", "BOND_A"], params={"lookback": 60})
            b = await call("backtest_strategy", strategy_id=s["strategy_id"])
            assert b["luck"]["trials_on_this_desk"] == 1 and b["days"] > 100
            assert not (await call("promote_strategy", strategy_id=s["strategy_id"]))["ok"]
            bad = await call("create_strategy", name="m", universe=["TECH_A"], signal="nope")
            assert not bad["ok"] and "unknown signal" in bad["error"]
            p = await c.get_prompt("strategy_lab", {"idea": "buy dips"})
            assert "buy dips" in p.messages[0].content.text
    run(go())


def test_broker_secrets_never_reach_the_agent(desk):
    desk.policy.broker = {"kind": "mcp", "env": {"KEY": "hunter2"}}

    async def go():
        async with Client(build_server(desk)) as c:
            assert "hunter2" not in (await c.read_resource("desk://policy")).contents[0].text
    run(go())


def test_agent_trades_through_tools(desk):
    async def go():
        async with Client(build_server(desk)) as c:
            size = (await c.call_tool("size_position", {"symbol": "BOND_A"})).structured_content
            qty = min(size["suggested_qty"], 100)
            pv = (await c.call_tool("preview_order", {"symbol": "BOND_A", "side": "buy", "qty": qty})).structured_content
            assert pv["ok"] and pv["checks_passed"] == pv["checks_total"]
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
    policy.write_text(f'[desk]\nstate_dir = {json.dumps(str(tmp_path / "state"))}\n[hours]\nenforce = false\n[broker]\nkind = "paper"\n')
    params = StdioServerParameters(command=sys.executable, args=["-m", "quantdesk.cli", "--policy", str(policy), "serve"])

    async def go():
        async with Client(params) as c:
            st = (await c.call_tool("desk_status", {})).structured_content
            assert st["equity"] == 250_000 and st["broker"] == "paper"
            pv = (await c.call_tool("preview_order", {"symbol": "TECH_A", "side": "buy", "qty": 10})).structured_content
            assert pv["ok"]
    run(go())
