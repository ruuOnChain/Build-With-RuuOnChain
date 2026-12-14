"""The human side: the operator CLI shares state with the running desk."""

import json

import pytest

from quantdesk import Desk, Policy, auth
from quantdesk.brokers import PaperBroker, make_broker
from quantdesk.cli import main


def setup(tmp_path, clock):
    # the CLI runs on the wall clock, so the desk here does too
    path = tmp_path / "policy.toml"
    path.write_text(f'[desk]\nstate_dir = {json.dumps(str(tmp_path / "state"))}\n[hours]\nenforce = false\n[broker]\nkind = "paper"\n')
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


def test_templates_load():
    from importlib.resources import files
    from pathlib import Path

    from quantdesk.cli import TEMPLATES
    for t in TEMPLATES:
        Policy.load(Path(str(files("quantdesk") / "templates" / f"{t}.toml")))


@pytest.mark.parametrize("text", ["[limit]\nmax_order_notional = 5", "[limits]\nmax_daily_loss_pct = 2",
                                  "[limits]\nmax_order_notional = -1", "[limits]\nmax_order_notional = nan",
                                  "[universe]\nalow = ['SPY']", "[risk]\nvar_method = 'guess'", "[lots]\ndefault = 0"])
def test_a_policy_that_cannot_protect_is_rejected(tmp_path, text):
    p = tmp_path / "bad.toml"
    p.write_text(text)
    with pytest.raises(ValueError):
        Policy.load(p)


@pytest.mark.parametrize("path", [r"C:\Users\me\state", r"C:\temp\state"])
def test_a_windows_path_in_double_quotes_gets_a_clear_error(tmp_path, path):
    """The first is not valid TOML. The second is, but its \\t silently becomes a tab."""
    p = tmp_path / "policy.toml"
    p.write_text(f'[desk]\nstate_dir = "{path}"\n')
    with pytest.raises(ValueError, match="single quotes"):
        Policy.load(p)
    p.write_text(f"[desk]\nstate_dir = '{path}'\n")
    assert path in Policy.load(p).desk.state_dir


def test_a_policy_saved_by_notepad_loads(tmp_path):
    p = tmp_path / "policy.toml"
    p.write_text("[desk]\nname = 'café'\n", encoding="utf-8-sig")
    assert Policy.load(p).desk.name == "café"


def test_broker_typo_is_rejected():
    with pytest.raises(ValueError, match="papr"):
        make_broker({"kind": "alpaca", "papr": False})


def test_state_lives_next_to_the_policy_file(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    f = tmp_path / "a" / "policy.toml"
    f.write_text("[desk]\nstate_dir = './state'\n")
    monkeypatch.chdir(tmp_path)                        # the MCP client may start the server anywhere
    assert Policy.load(f).desk.state_dir == str((tmp_path / "a" / "state").resolve())


def test_cli_and_server_see_the_same_paper_book(tmp_path, capsys):
    f = tmp_path / "policy.toml"
    f.write_text("[hours]\nenforce = false\n")
    p = Policy.load(f)
    desk = Desk(p, make_broker(p.broker, p.desk.state_dir))
    assert desk.submit(desk.preview("BOND_A", "buy", 50)["ticket_id"])["ok"]
    assert main(["status", "--policy", str(f)]) == 0
    assert json.loads(capsys.readouterr().out)["positions"]["BOND_A"]["qty"] == 50


def test_passphrase_guards_approval(tmp_path, clock, capsys, monkeypatch):
    path, desk = setup(tmp_path, clock)
    tid = desk.preview("TECH_A", "buy", 130)["ticket_id"]
    typed = iter(["correct horse", "correct horse", "wrong guess", "correct horse"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(typed))
    assert main(["--policy", path, "operator", "set"]) == 0
    assert main(["--policy", path, "approve", tid, "--by", "agent"]) == 1
    assert desk.state.ticket(tid)["status"] == "pending_approval"
    assert main(["--policy", path, "approve", tid, "--by", "ruuj"]) == 0
    assert desk.state.ticket(tid)["status"] == "approved"


def test_guessing_the_passphrase_locks_out(desk, clock):
    auth.set_passphrase(desk.state, "correct horse")
    for _ in range(5):
        with pytest.raises(auth.OperatorError, match="wrong"):
            auth.verify(desk.state, "nope")
    with pytest.raises(auth.OperatorError, match="too many"):
        auth.verify(desk.state, "correct horse")
    clock.advance(61)
    auth.verify(desk.state, "correct horse")


def test_a_real_broker_always_needs_a_passphrase(desk):
    assert not auth.needs_passphrase(desk.state, "auto", "paper")
    assert auth.needs_passphrase(desk.state, "auto", "alpaca")


def test_init_and_doctor(tmp_path, capsys):
    out = str(tmp_path / "p.toml")
    assert main(["init", "--out", out]) == 0 and main(["init", "--out", out]) == 1   # never overwrites
    assert main(["doctor", "--policy", out]) == 0 and "ready" in capsys.readouterr().out
