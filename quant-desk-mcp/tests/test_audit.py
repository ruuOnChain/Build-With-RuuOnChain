import json

from conftest import fill

from quantdesk.audit import AuditLog


def test_chain_verifies(desk):
    fill(desk, "BOND_A", "buy", 10)
    desk.preview("TECH_B", "buy", 1000)
    v = desk.audit.verify()
    assert v["ok"] and v["records"] == 3


def test_edit_is_detected(desk):
    fill(desk, "BOND_A", "buy", 10)
    fill(desk, "TECH_A", "buy", 10)
    path = desk.audit.path
    lines = path.read_text().splitlines()
    rec = json.loads(lines[1])
    rec["data"]["filled_qty"] = 1000                   # rewrite history
    lines[1] = json.dumps(rec)
    path.write_text("\n".join(lines) + "\n")
    v = AuditLog(path).verify()
    assert not v["ok"] and v["first_bad_seq"] == 1


def test_deleted_line_is_detected(desk):
    for q in (10, 11, 12):
        fill(desk, "BOND_A", "buy", q)
    path = desk.audit.path
    lines = path.read_text().splitlines()
    del lines[2]
    path.write_text("\n".join(lines) + "\n")
    assert AuditLog(path).verify()["first_bad_seq"] == 2


def test_two_writers_share_one_chain(desk, policy):
    other = AuditLog(desk.audit.path)                  # e.g. the operator CLI
    desk.audit.append("a", {})
    other.append("b", {}, actor="human:ops")
    desk.audit.append("c", {})
    assert AuditLog(desk.audit.path).verify() == {"ok": True, "records": 3, "head": desk.audit.tail(1)[0]["hash"]}
