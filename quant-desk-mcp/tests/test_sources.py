"""Broker contract, live data parsing and SEC filings. No network."""

import httpx
import pytest

from quantdesk import Policy
from quantdesk.brokers import BrokerError, BrokerUncertain, OrderRequest, PaperBroker, SyntheticMarket, WorkingOrder
from quantdesk.brokers.alpaca import AlpacaBroker
from quantdesk.brokers.kraken import KrakenMarket
from quantdesk.edgar import Edgar


def client(h):
    return httpx.Client(transport=httpx.MockTransport(h))


def test_paper_account_survives_a_restart(tmp_path):
    path = tmp_path / "acct.json"
    a = PaperBroker(SyntheticMarket(), path=path)
    a.submit(OrderRequest("BOND_A", "buy", 10, client_order_id="T1"))
    b = PaperBroker(SyntheticMarket(), path=path)
    assert b.positions()["BOND_A"].qty == 10
    b.submit(OrderRequest("BOND_A", "buy", 10, client_order_id="T1"))                # same key, same order
    b.submit(OrderRequest("BOND_A", "sell", 4, client_order_id="T2"))
    assert a.positions()["BOND_A"].qty == 6 and a.find_order("T2").status == "filled" and a.find_order("T9") is None


def test_two_processes_see_the_same_ticking_price(monkeypatch):
    monkeypatch.setattr("quantdesk.brokers.paper.time.time", lambda: 1_800_000_000.0)
    a, b = SyntheticMarket(ticking=True), SyntheticMarket(ticking=True)
    assert a.price("TECH_A") == b.price("TECH_A") != a.last["TECH_A"]


def test_open_order_without_a_size_fails_closed():
    with pytest.raises(BrokerError, match="no quantity"):
        WorkingOrder.parse({"id": 1, "symbol": "SPY", "side": "buy", "qty": None})


def alpaca(h):
    return AlpacaBroker("k", "s", http=client(h))


def test_alpaca_timeouts():
    def slow(req):
        raise httpx.ReadTimeout("slow")

    def refused(req):
        raise httpx.ConnectError("refused")
    order = OrderRequest("SPY", "buy", 1, client_order_id="T1")
    with pytest.raises(BrokerUncertain):
        alpaca(slow).submit(order)
    with pytest.raises(BrokerUncertain):
        alpaca(lambda r: httpx.Response(502)).submit(order)
    for h in (refused, lambda r: httpx.Response(422, text="no")):                    # these never reached the book
        with pytest.raises(BrokerError) as e:
            alpaca(h).submit(order)
        assert not isinstance(e.value, BrokerUncertain)


def test_alpaca_find_order_and_quote_time():
    def h(req):
        if "by_client_order_id" in str(req.url):
            if req.url.params["client_order_id"] == "T1":
                return httpx.Response(200, json={"id": "x", "status": "filled", "filled_qty": "2", "filled_avg_price": "10"})
            return httpx.Response(404, text="order not found")
        return httpx.Response(200, json={"quotes": {"SPY": {"bp": 1, "ap": 1.1, "t": "2026-12-08T15:30:00.123456789Z"}}})
    b = alpaca(h)
    assert b.find_order("T1").filled_qty == 2 and b.find_order("T2") is None
    assert b.quote("SPY").ts == pytest.approx(1796743800.123456)


def test_stale_quotes_are_rejected(desk, broker, clock):
    real = broker.quote

    def stale(s):
        q = real(s)
        q.ts = clock() - 3600
        return q
    broker.quote = stale
    assert {c["name"] for c in desk.preview("BOND_A", "buy", 5)["failed"]} == {"quote_quality"}


def kraken():
    def h(req):
        if req.url.params["pair"] == "BADUSD":
            return httpx.Response(200, json={"error": ["EQuery:Unknown asset pair"]})
        if "Ticker" in str(req.url):
            return httpx.Response(200, json={"error": [], "result": {"XXBTZUSD": {"a": ["101", "1", "1"], "b": ["99", "1", "1"]}}})
        rows = [[1700000000 + 86400 * i, "1", "1", "1", str(100 + i % 7), "1", "5", 1] for i in range(300)]
        return httpx.Response(200, json={"error": [], "result": {"XXBTZUSD": rows, "last": 1}})
    return KrakenMarket(client(h))


def test_kraken_parsing():
    m = kraken()
    assert m.quote("BTC-USD").mid == 100
    b = m.history("BTC-USD", 1000)
    assert len(b.closes) == 299 == len(b.dates)                                       # today's candle is not finished
    with pytest.raises(BrokerError, match="Unknown asset pair"):
        m.quote("BAD-USD")
    with pytest.raises(BrokerError, match="BTC-USD"):
        m.quote("BTC")


def test_fractional_lots(desk, policy):
    policy.lots = {"BTC-USD": 0.0001}
    desk.broker = PaperBroker(kraken())
    policy.limits.max_spread_bps, policy.limits.max_cost_bps = 1e4, 1e4
    policy.limits.max_adv_participation = 1.0
    z = desk.size_position("BTC-USD")
    assert 0 < z["suggested_qty"] <= 5 and z["suggested_qty"] == round(z["suggested_qty"], 4)
    assert desk.preview("BTC-USD", "buy", z["suggested_qty"])["ok"]
    assert Policy(lots={"default": 0.5}).lot("X") == 0.5


def sec():
    facts = [{"start": "2025-01-01", "end": "2025-12-31", "val": 100, "filed": "2026-02-01", "form": "10-K"},
             {"start": "2025-01-01", "end": "2025-12-31", "val": 90, "filed": "2026-06-01", "form": "10-K/A"}]

    def h(req):
        u = str(req.url)
        assert req.headers["user-agent"] == "test"
        if "company_tickers" in u:
            return httpx.Response(200, json={"0": {"ticker": "ACME", "cik_str": 42}})
        if "submissions" in u:
            return httpx.Response(200, json={"filings": {"recent": {"form": ["8-K", "10-K"], "filingDate": ["2026-03-01", "2026-02-01"],
                                  "accessionNumber": ["1-2-3", "1-2-4"], "primaryDocument": ["a.htm", "b.htm"], "reportDate": ["", "2025-12-31"]}}})
        return httpx.Response(200, json={"units": {"USD": facts}}) if "NetIncomeLoss" in u else httpx.Response(404)
    return Edgar(client(h), "test")


def test_restated_numbers_do_not_leak_into_the_past():
    e = sec()
    assert e.fundamental("ACME", "net_income", as_of="2026-03-01")["periods"][0]["value"] == 100
    assert e.fundamental("ACME", "net_income")["periods"][0]["value"] == 90
    assert e.fundamental("ACME", "net_income", as_of="2026-01-01")["periods"] == []


def test_filings():
    f = sec().filings("acme", ["10-K"])
    assert f == [{"form": "10-K", "filed": "2026-02-01", "period": "2025-12-31", "url": "https://www.sec.gov/Archives/edgar/data/42/124/b.htm"}]
    with pytest.raises(ValueError, match="SEC_USER_AGENT"):
        Edgar(client(lambda r: httpx.Response(200)), None).cik("ACME")
