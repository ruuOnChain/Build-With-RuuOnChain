"""A full desk session, start to finish, over MCP.

The agent below is scripted so the run is repeatable, but every call goes
through a real MCP client into the real desk server. The market is simulated
with illustrative symbols. Run:  quantdesk demo
"""

from __future__ import annotations

import asyncio
import datetime as dt
import tempfile

from mcp import Client

from .brokers import PaperBroker, SyntheticMarket
from .config import Policy
from .desk import Desk
from .server import build_server

T0 = dt.datetime(2026, 12, 8, 15, 30, tzinfo=dt.UTC).timestamp()   # a Tuesday, 10:30 New York


class Clock:
    t = T0

    def __call__(self):
        Clock.t += 1.0
        return Clock.t


def line(who: str, what: str, result: str) -> None:
    print(f"{who:<6} {what:<34} {result}")


def money(x: float) -> str:
    return f"${x:,.0f}"


async def main() -> None:
    policy = Policy(allow=["TECH_A", "TECH_B", "CHIP_A", "BANK_A", "BOND_A"])
    policy.desk.state_dir = tempfile.mkdtemp()
    market = SyntheticMarket(seed=7, days=1000)
    desk = Desk(policy, PaperBroker(market, cash=250_000), clock=Clock())

    async with Client(build_server(desk)) as agent:
        async def call(tool: str, **args):
            return (await agent.call_tool(tool, args)).structured_content

        tools = (await agent.list_tools()).tools
        line("agent", "connect", f"{len(tools)} desk tools, no broker tools")

        s = await call("desk_status")
        line("agent", "desk_status", f"equity {money(s['equity'])}, flat, trading live")

        z = await call("size_position", symbol="TECH_A")
        line("agent", "size_position TECH_A",
             f"vol {z['vol_annual']:.1%}, target {z['vol_target_qty']}, limits allow {z['max_qty_within_limits']}")

        pv = await call("preview_order", symbol="TECH_A", side="buy", qty=z["suggested_qty"])
        pf = pv["pro_forma"]
        line("agent", f"preview_order buy {z['suggested_qty']} TECH_A",
             f"{pv['checks_passed']}/{pv['checks_total']} pass, VaR99 {money(pf['var99_before'])} to "
             f"{money(pf['var99_after'])}, cost {pf['cost_bps']} bps")
        tid = pv["ticket_id"]
        line("desk", f"ticket {tid}", f"{money(pf['notional'])} is over the {money(policy.limits.approval_notional)} line, waiting")

        r = await call("submit_order", ticket_id=tid)
        line("agent", f"submit_order {tid}", r["status"])
        desk.decide(tid, True, "ruuj")                       # what `quantdesk approve` does
        line("human", f"quantdesk approve {tid}", "approved")
        r = await call("submit_order", ticket_id=tid)
        line("agent", f"submit_order {tid}", f"rechecked, filled {r['filled_qty']:g} @ {r['avg_fill_price']:.2f}")

        for sym, qty in (("TECH_B", 45), ("CHIP_A", 120), ("BOND_A", 150)):
            pv = await call("preview_order", symbol=sym, side="buy", qty=qty)
            r = await call("submit_order", ticket_id=pv["ticket_id"])
            line("agent", f"buy {qty} {sym}", f"{pv['checks_passed']}/{pv['checks_total']} pass, filled @ {r['avg_fill_price']:.2f}")

        big = await call("preview_order", symbol="CHIP_A", side="buy", qty=1000)
        names = ", ".join(c["name"] for c in big["failed"])
        line("agent", "preview_order buy 1000 CHIP_A", f"blocked: {names}; max {big.get('max_qty_within_limits', 0):g}")

        off = await call("preview_order", symbol="GOLD_A", side="buy", qty=20)
        line("agent", "preview_order buy 20 GOLD_A", f"blocked: {off['failed'][0]['detail']}")

        rr = await call("risk_report")
        top = rr["largest_risk"]
        line("agent", "risk_report",
             f"VaR99 {money(rr['var99_1d']['parametric'])}, ES97.5 {money(rr['es975_1d']['parametric'])}, "
             f"{top} carries {rr['positions'][top]['risk_share']:.0%} of risk")

        sid = (await call("create_strategy", name="momentum", universe=policy.allow))["strategy_id"]
        wf = await call("walk_forward_test", strategy_id=sid, grid={"lookback": [40, 60, 90, 120, 200]})
        line("agent", "walk_forward_test momentum", f"picked on Sharpe {wf['in_sample_sharpe']:.2f}, then got "
             f"{wf['out_of_sample']['sharpe']:.2f} out of sample")
        await call("backtest_strategy", strategy_id=sid)
        g = await call("promote_strategy", strategy_id=sid)
        line("agent", "promote_strategy", "refused: " + "; ".join(f"{x['name']} {x['detail']}" for x in g["gates"] if not x["ok"]))

        market.move({"TECH_A": -0.09, "TECH_B": -0.08, "CHIP_A": -0.12})
        line("market", "shock", "TECH_A down 9%, TECH_B down 8%, CHIP_A down 12%")
        s = await call("desk_status")
        line("desk", "breaker", f"{s['halted']['reason']}, HALTED")

        b = await call("preview_order", symbol="BANK_A", side="buy", qty=10)
        line("agent", "preview_order buy 10 BANK_A", "blocked: " + ", ".join(c["name"] for c in b["failed"]))

        cut = await call("preview_order", symbol="CHIP_A", side="sell", qty=60)
        r = await call("submit_order", ticket_id=cut["ticket_id"])
        line("agent", "sell 60 CHIP_A", f"reduces risk, {cut['checks_passed']}/{cut['checks_total']} pass, filled @ {r['avg_fill_price']:.2f}")

        names = {t.name for t in tools}
        line("agent", "resume trading?", "no such tool. only a human can resume" if "resume" not in names else "!")

    v = desk.audit.verify()
    line("human", "quantdesk audit verify", f"{v['records']} records, chain intact" if v["ok"] else "TAMPERED")


def run() -> None:
    asyncio.run(main())


if __name__ == "__main__":
    run()
