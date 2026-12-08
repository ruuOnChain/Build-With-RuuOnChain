"""The human side: the operator CLI shares state with the running desk."""

from quantdesk.cli import main
from quantdesk import Desk, Policy
from quantdesk.brokers import PaperBroker


def setup(tmp_path, clock):
    # the CLI runs on the wall clock, so the desk here does too
    path = tmp_path / "policy.toml"
    path.write_text(f'[desk]\nstate_dir = "{tmp_path / "state"}"\n[hours]\nenforce = false\n[broker]\nkind = "paper"\n')
    desk = Desk(Policy.load(path), PaperBroker())
    return str(path), desk


def test_operator_approves_while_the_agent_waits(tmp_path, clock, capsys):
    path, desk = setup(tmp_path, clock)
    pv = desk.preview("TECH_A", "buy", 130)
    assert pv["status"] == "pending_approval"
    assert main(["--policy", path, "pending"]) == 0 and pv["ticket_id"] in capsys.readouterr().out
    assert main(["--policy", path, "approve", pv["ticket_id"], "--by", "ruuj"]) == 0
    assert desk.submit(pv["ticket_id"])["ok"]
    assert main(["--policy", path, "approve", pv["ticket_id"], "--by", "ruuj"]) == 1   # cannot approve twice


def test_operator_halt_and_resume(tmp_path, clock):
    path, desk = setup(tmp_path, clock)
    assert main(["--policy", path, "halt", "fed day", "--by", "ruuj"]) == 0
    assert desk.status()["halted"]["by"] == "human:ruuj"
    assert not desk.preview("TECH_A", "buy", 5)["ok"]
    assert main(["--policy", path, "resume", "--by", "ruuj"]) == 0
    assert desk.preview("TECH_A", "buy", 5)["ok"]
    assert main(["--policy", path, "audit", "verify"]) == 0
    events = [r["event"] for r in desk.audit.tail(10)]
    assert events == ["halt", "preview_blocked", "resume", "preview"]


def test_bad_policy_key_is_rejected(tmp_path):
    p = tmp_path / "bad.toml"
    p.write_text("[limits]\nmax_order_notionall = 5\n")
    try:
        Policy.load(p)
    except ValueError as e:
        assert "max_order_notionall" in str(e)
    else:
        raise AssertionError("typo in a limit must not pass silently")


def test_example_policies_load():
    from pathlib import Path
    for f in sorted((Path(__file__).parent.parent / "examples").glob("policy*.toml")):
        Policy.load(f)
