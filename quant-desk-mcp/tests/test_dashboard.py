import json
import threading

import httpx
import pytest
from conftest import fill

from quantdesk import auth
from quantdesk.crashtest import run
from quantdesk.dashboard import make_dashboard


@pytest.fixture
def web(desk):
    srv = make_dashboard(desk, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with httpx.Client(base_url=f"http://127.0.0.1:{srv.server_port}", headers={"X-Quant-Desk": "1"}) as c:
        yield c
    srv.shutdown()
    srv.server_close()


def test_page_and_state(web):
    r = web.get("/")
    assert "Quant Desk" in r.text and "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert web.get("/api/state").json()["status"]["equity"] == 250_000


def test_loss_meter_matches_the_day(desk, market):
    fill(desk, "TECH_A", "buy", 100)
    market.move({"TECH_A": -0.05})
    d = desk.snapshot()
    loss = d["limits"][0]
    assert loss["used"] == pytest.approx(-d["status"]["day_pnl"], abs=0.02) and loss["limit"] == pytest.approx(5000)


def test_other_sites_cannot_reach_it(web, desk):
    assert web.get("/api/state", headers={"Host": "evil.example"}).status_code == 403     # DNS rebinding
    r = httpx.post(str(web.base_url) + "/api/halt", content=json.dumps({"by": "x"}))        # a plain cross site form
    assert r.status_code == 403 and desk.state.halted() is None


def test_approve_needs_the_passphrase_but_halting_does_not(web, desk):
    tid = desk.preview("TECH_A", "buy", 130)["ticket_id"]
    auth.set_passphrase(desk.state, "correct horse")
    assert web.post("/api/approve", json={"ticket": tid, "by": "me"}).status_code == 403
    assert web.post("/api/approve", json={"ticket": tid, "by": "me", "passphrase": "correct horse"}).json()["ok"]
    assert web.post("/api/approve", json={"ticket": tid, "passphrase": "correct horse"}).status_code == 400    # no name
    assert web.post("/api/halt", json={"by": "me"}).json()["ok"]
    assert web.post("/api/resume", json={"by": "me"}).status_code == 403
    assert web.post("/api/resume", content=b"[1]").status_code == 400


def test_crash_test_always_favors_the_desk():
    for name, r in run().items():
        assert r["desk"]["loss"] < r["bare"]["loss"] / 2, name
        assert r["desk"]["peak_gross"] <= 1.5, name
