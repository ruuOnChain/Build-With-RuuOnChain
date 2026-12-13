"""quantdesk: run the MCP server, and the human controls the agent never gets.

  quantdesk init                         write a policy file and print the client config
  quantdesk doctor                       check the setup, end to end
  quantdesk demo | crashtest             see it work, no account needed
  quantdesk serve                        start the MCP server on stdio
  quantdesk dashboard                    open the local dashboard
  quantdesk status | risk | brief        the book
  quantdesk operator set                 lock approvals behind a passphrase
  quantdesk pending                      tickets waiting for approval
  quantdesk approve TXXXXXXXX --by NAME  human only
  quantdesk reject  TXXXXXXXX --by NAME
  quantdesk halt "reason" --by NAME      engage the kill switch
  quantdesk flatten "reason" --by NAME   kill switch, cancel everything, close everything
  quantdesk resume --by NAME             human only
  quantdesk resolve TXXXXXXXX --sent | --not-sent --by NAME
  quantdesk strategies                   every strategy, its stage and its gates
  quantdesk promote SXXXXXXXX --by NAME  human only
  quantdesk retire  SXXXXXXXX --by NAME
  quantdesk audit verify | tail [-n 20]
  quantdesk inspect                      list the upstream broker's MCP tools

The policy comes from --policy, then QUANTDESK_POLICY, then ~/.quantdesk/policy.toml.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import threading
from importlib.resources import files
from pathlib import Path

from . import __version__, auth
from .audit import AuditLog
from .brokers.base import BrokerError
from .config import Policy
from .desk import Desk
from .state import DeskState

HOME = Path.home() / ".quantdesk"
TEMPLATES = ("simulated", "crypto", "alpaca", "alpaca-mcp")


def _policy_path(path: str | None) -> Path | None:
    path = path or os.environ.get("QUANTDESK_POLICY")
    if path:
        return Path(path).expanduser()
    default = HOME / "policy.toml"
    return default if default.exists() else None


def _policy(path: str | None) -> Policy:
    found = _policy_path(path)
    if found:
        return Policy.load(found)
    p = Policy()
    p.desk.state_dir = str(HOME / "desk_state")
    return p


def _desk(p: Policy, broker: bool = True) -> Desk:
    if broker:
        from .brokers import make_broker
        return Desk(p, make_broker(p.broker, p.desk.state_dir))
    return Desk(p, broker=None)  # type: ignore[arg-type]


def _print(x) -> None:
    print(json.dumps(x, indent=2, default=str))


def _ok(x: dict) -> int:
    _print(x)
    return 0 if x.get("ok", True) else 1


def _needs(p: Policy, state: DeskState) -> bool:
    return auth.needs_passphrase(state, p.operator.passphrase, p.broker.get("kind", "paper"))


def _prove_human(p: Policy, state: DeskState) -> None:
    """Ask on the terminal. Never from an argument or a variable, an agent could supply those."""
    if _needs(p, state):
        if not auth.is_set(state):
            raise auth.OperatorError("set a passphrase first: quantdesk operator set")
        auth.verify(state, getpass.getpass("Operator passphrase: "))


def _init(args) -> int:
    out = Path(args.out).expanduser() if args.out else HOME / "policy.toml"
    if out.exists() and not args.force:
        print(f"{out} already exists, use --force to replace it", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(files("quantdesk").joinpath(f"templates/{args.template}.toml").read_text(encoding="utf-8"), encoding="utf-8")
    path = str(out.resolve())
    Policy.load(path)
    print(f"Wrote {path}\n\nClaude Code:\n  claude mcp add quant-desk -- quantdesk --policy \"{path}\" serve\n\nClaude Desktop, Cursor and others:")
    _print({"mcpServers": {"quant-desk": {"command": "quantdesk", "args": ["--policy", path, "serve"]}}})
    print("\nNext: quantdesk doctor")
    return 0


def _doctor(args) -> int:
    bad = 0

    def step(name: str, fn) -> bool:
        nonlocal bad
        try:
            print(f"ok    {name:<18}{fn()}")
            return True
        except Exception as e:
            bad += 1
            print(f"FAIL  {name:<18}{e}")
            return False
    print(f"quant desk {__version__}, python {sys.version.split()[0]}\n")
    if not step("policy", lambda: (_policy(args.policy), _policy_path(args.policy) or "built in defaults")[1]):
        return 1
    p = _policy(args.policy)

    def audit() -> str:
        v = AuditLog(Path(p.desk.state_dir) / "audit.jsonl", anchor=DeskState(p.desk.state_dir)).verify()
        if not v["ok"]:
            raise ValueError(v.get("error") or f"broken at record {v['first_bad_seq']}")
        return f"{v['records']} records, chain intact"
    step("audit log", audit)
    box: dict = {}

    def broker() -> str:
        box["d"] = _desk(p)
        return f"{box['d'].broker.name}, equity ${box['d'].broker.account().equity:,.2f}"
    if step("broker", broker):
        d = box["d"]
        sym = p.allow[0] if p.allow else next(iter(getattr(getattr(d.broker, "market", None), "symbols", [])), "SPY")
        step("quote", lambda: f"{sym} {d.broker.quote(sym).mid:g}")
        step("history", lambda: f"{sym} {len(d.bars(sym).closes)} closes")
        step("trading", lambda: f"HALTED: {d.state.halted()['reason']}" if d.state.halted() else "live")

        def operator() -> str:
            if _needs(p, d.state) and not auth.is_set(d.state):
                raise ValueError("no passphrase yet, run: quantdesk operator set")
            return "passphrase set" if auth.is_set(d.state) else "no passphrase, fine for the simulator"
        step("operator", operator)
    print("\nready" if not bad else f"\n{bad} to fix")
    return 1 if bad else 0


def _serve(p: Policy, profile: str | None) -> int:
    from .server import build_server
    desk = _desk(p)
    if _needs(p, desk.state) and not auth.is_set(desk.state):
        print("This desk reaches a real broker account. Set an operator passphrase first: quantdesk operator set", file=sys.stderr)
        return 1
    stop = threading.Event()

    def beat() -> None:
        failing = False
        while not stop.wait(max(p.desk.heartbeat_seconds, 1.0)):
            try:
                desk.heartbeat()
                failing = False
            except Exception as e:
                if not failing:                                # say it once, not every fifteen seconds
                    print(f"quant desk heartbeat: {e}", file=sys.stderr)
                failing = True
    if p.desk.heartbeat_seconds > 0:
        threading.Thread(target=beat, daemon=True).start()
    try:
        build_server(desk, profile=profile).run("stdio")
    finally:
        stop.set()
    return 0


def _dashboard(p: Policy, port: int, no_open: bool) -> int:
    import webbrowser

    from .dashboard import make_dashboard
    srv = make_dashboard(_desk(p), port)
    url = f"http://127.0.0.1:{srv.server_port}/"
    print(f"Dashboard on {url}  (Ctrl+C to stop)", flush=True)
    if not no_open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="quantdesk", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--policy", help="policy TOML")
    ap.add_argument("--version", action="version", version=__version__)
    common = argparse.ArgumentParser(add_help=False)           # so --policy also works after the command
    common.add_argument("--policy", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")

    def add(name: str, *, by: bool = False, **args) -> argparse.ArgumentParser:
        x = sub.add_parser(name, parents=[common])
        if by:
            x.add_argument("--by", required=True, help="your name, for the audit log")
        return x
    x = add("init")
    x.add_argument("--template", choices=TEMPLATES, default="simulated")
    x.add_argument("--out")
    x.add_argument("--force", action="store_true")
    for name in ("doctor", "demo", "crashtest", "status", "risk", "brief", "pending", "strategies", "inspect"):
        add(name)
    add("serve").add_argument("--profile", choices=["full", "trade", "research"])
    x = add("dashboard")
    x.add_argument("--port", type=int, default=8765)
    x.add_argument("--no-open", action="store_true")
    add("operator").add_argument("action", choices=["set"])
    for name in ("halt", "flatten"):
        add(name, by=True).add_argument("reason")
    add("resume", by=True)
    for name in ("approve", "reject"):
        add(name, by=True).add_argument("ticket")
    x = add("resolve", by=True)
    x.add_argument("ticket")
    g = x.add_mutually_exclusive_group(required=True)
    g.add_argument("--sent", action="store_true")
    g.add_argument("--not-sent", action="store_true")
    x = add("promote", by=True)
    x.add_argument("strategy")
    x.add_argument("--force", action="store_true", help="promote although a gate fails; the audit log records it")
    add("retire", by=True).add_argument("strategy")
    x = add("audit")
    x.add_argument("action", choices=["verify", "tail"])
    x.add_argument("-n", type=int, default=20)
    x.add_argument("--expect-head", help="a head hash you saved earlier")
    return ap


def _run(args) -> int:
    cmd = args.cmd
    if cmd == "init":
        return _init(args)
    if cmd == "doctor":
        return _doctor(args)
    if cmd == "demo":
        from .demo import run
        run()
        return 0
    if cmd == "crashtest":
        from .crashtest import table
        print(table())
        return 0

    p = _policy(args.policy)
    if cmd == "serve":
        return _serve(p, args.profile)
    if cmd == "dashboard":
        return _dashboard(p, args.port, args.no_open)
    if cmd == "status":
        return _ok(_desk(p).status())
    if cmd == "risk":
        return _ok(_desk(p).risk_report())
    if cmd == "flatten":
        return 0 if _ok(r := _desk(p).flatten(args.reason, by=f"human:{args.by}")) == 0 and r["flat"] else 1
    if cmd in ("brief", "strategies", "promote", "retire"):
        from .lab import Lab
        lab = Lab(_desk(p))
        if cmd == "brief":
            print(lab.brief())
            return 0
        if cmd == "strategies":
            return _ok({"strategies": [lab.gate(s["id"]) for s in lab.desk.state.strategies()], "trials": len(lab.desk.state.trials())})
        if cmd == "retire":
            return _ok(lab.retire(args.strategy, by=f"human:{args.by}"))
        _prove_human(p, lab.desk.state)
        return _ok(lab.promote(args.strategy, by=args.by, human=True, force=args.force))
    if cmd == "inspect":
        from .brokers import make_broker
        b = make_broker(p.broker)
        if not hasattr(b, "tools"):
            print("inspect needs [broker] kind = \"mcp\"", file=sys.stderr)
            return 1
        _print(b.tools())
        b.close()
        return 0

    d = _desk(p, broker=False)
    if cmd == "operator":
        old = getpass.getpass("Current passphrase: ") if auth.is_set(d.state) else None
        new = getpass.getpass("New passphrase (8 characters or more): ")
        if new != getpass.getpass("Again: "):
            raise auth.OperatorError("the two did not match")
        auth.set_passphrase(d.state, new, old)
        d.audit.append("operator_passphrase_set", {}, actor="human")
        print("Set. approve, resume, resolve and promote now ask for it.")
        return 0
    if cmd == "pending":
        _print(d.state.pending())
        return 0
    if cmd == "halt":
        return _ok(d.halt(args.reason, by=f"human:{args.by}"))
    if cmd == "reject":
        return _ok(d.decide(args.ticket, False, args.by))
    if cmd == "audit":
        if args.action == "verify":
            res = d.audit.verify(args.expect_head)
            _print(res)
            return 0 if res["ok"] else 2
        _print(d.audit.tail(args.n))
        return 0
    _prove_human(p, d.state)
    if cmd == "resume":
        return _ok(d.resume(args.by))
    if cmd == "approve":
        return _ok(d.decide(args.ticket, True, args.by))
    return _ok(d.resolve(args.ticket, args.sent, args.by))


def main(argv: list[str] | None = None) -> int:
    try:
        return _run(_parser().parse_args(argv))
    except (BrokerError, auth.OperatorError, ValueError, OSError) as e:
        print(f"quantdesk: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
