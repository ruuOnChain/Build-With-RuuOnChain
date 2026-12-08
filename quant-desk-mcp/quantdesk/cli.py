"""quantdesk: run the MCP server, and the human controls the agent never gets.

  quantdesk serve   --policy policy.toml        start the MCP server on stdio
  quantdesk status  --policy policy.toml        book, P&L, exposure, VaR
  quantdesk risk    --policy policy.toml        full risk report
  quantdesk halt    "reason" --by NAME          engage the kill switch
  quantdesk resume  --by NAME                   human only
  quantdesk pending                             tickets waiting for approval
  quantdesk approve TXXXXXXXX --by NAME            human only
  quantdesk reject  TXXXXXXXX --by NAME
  quantdesk audit   verify | tail [-n 20]
  quantdesk inspect                             list the upstream broker's MCP tools
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from .audit import AuditLog
from .config import Policy
from .desk import Desk
from .state import DeskState


def _policy(path: str | None) -> Policy:
    path = path or os.environ.get("QUANTDESK_POLICY")
    return Policy.load(path) if path else Policy()


def _desk(p: Policy, broker=True) -> Desk:
    if broker:
        from .brokers import make_broker
        return Desk(p, make_broker(p.broker))
    return Desk(p, broker=None)  # type: ignore[arg-type]


def _print(x) -> None:
    print(json.dumps(x, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="quantdesk", description="A quant desk between your AI agent and your broker")
    ap.add_argument("--policy", help="policy TOML (or set QUANTDESK_POLICY)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    sub.add_parser("status")
    sub.add_parser("risk")
    h = sub.add_parser("halt"); h.add_argument("reason"); h.add_argument("--by", required=True)
    r = sub.add_parser("resume"); r.add_argument("--by", required=True)
    sub.add_parser("pending")
    for name in ("approve", "reject"):
        x = sub.add_parser(name); x.add_argument("ticket"); x.add_argument("--by", required=True)
    a = sub.add_parser("audit"); a.add_argument("action", choices=["verify", "tail"]); a.add_argument("-n", type=int, default=20)
    sub.add_parser("inspect")
    args = ap.parse_args(argv)
    p = _policy(args.policy)

    if args.cmd == "serve":
        from .server import build_server
        build_server(_desk(p)).run("stdio")
        return 0
    if args.cmd == "status":
        _print(_desk(p).status()); return 0
    if args.cmd == "risk":
        _print(_desk(p).risk_report()); return 0
    if args.cmd == "halt":
        _print(_desk(p, broker=False).halt(args.reason, by=f"human:{args.by}")); return 0
    if args.cmd == "resume":
        _print(_desk(p, broker=False).resume(args.by)); return 0
    if args.cmd == "pending":
        _print(DeskState(p.desk.state_dir).pending()); return 0
    if args.cmd in ("approve", "reject"):
        res = _desk(p, broker=False).decide(args.ticket, args.cmd == "approve", args.by)
        _print(res); return 0 if res["ok"] else 1
    if args.cmd == "audit":
        log = AuditLog(os.path.join(p.desk.state_dir, "audit.jsonl"))
        if args.action == "verify":
            res = log.verify(); _print(res); return 0 if res["ok"] else 2
        _print(log.tail(args.n)); return 0
    if args.cmd == "inspect":
        from .brokers import make_broker
        b = make_broker(p.broker)
        if not hasattr(b, "tools"):
            print("inspect needs [broker] kind = \"mcp\"", file=sys.stderr); return 1
        _print(b.tools()); b.close(); return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
