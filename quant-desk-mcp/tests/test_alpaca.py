import json

import httpx
import pytest

from quantdesk.brokers.alpaca import AlpacaBroker
from quantdesk.brokers.base import BrokerError, OrderRequest


def make(handler):
    return AlpacaBroker("KEY", "SECRET", http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_account_positions_and_headers():
    seen = []

    def h(req):
        seen.append(req)
        if req.url.path == "/v2/account":
            return httpx.Response(200, json={"equity": "101000.5", "cash": "40000", "last_equity": "100000"})
        return httpx.Response(200, json=[
            {"symbol": "AAPL", "qty": "10", "side": "long", "avg_entry_price": "200", "current_price": "210",
             "market_value": "2100"},
            {"symbol": "TSLA", "qty": "-5", "side": "short", "avg_entry_price": "400", "current_price": "390",
             "market_value": "-1950"}])

    b = make(h)
    a = b.account()
    assert (a.equity, a.cash, a.sod_equity) == (101000.5, 40000.0, 100000.0)
    pos = b.positions()
    assert pos["AAPL"].notional == 2100 and pos["TSLA"].qty == -5
    assert seen[0].url.host == "paper-api.alpaca.markets"
    assert seen[0].headers["APCA-API-KEY-ID"] == "KEY" and seen[0].headers["APCA-API-SECRET-KEY"] == "SECRET"


def test_quote_and_paged_bars():
    def h(req):
        if req.url.path == "/v2/stocks/quotes/latest":
            assert req.url.params["symbols"] == "SPY" and req.url.params["feed"] == "iex"
            return httpx.Response(200, json={"quotes": {"SPY": {"bp": 99.98, "ap": 100.02}}})
        assert req.url.params["timeframe"] == "1Day" and req.url.params["adjustment"] == "all"
        if "page_token" not in req.url.params:
            return httpx.Response(200, json={"bars": {"SPY": [{"c": 1.0, "v": 10}, {"c": 2.0, "v": 20}]},
                                             "next_page_token": "abc"})
        return httpx.Response(200, json={"bars": {"SPY": [{"c": 3.0, "v": 30}]}, "next_page_token": None})

    b = make(h)
    q = b.quote("SPY")
    assert q.mid == pytest.approx(100.0) and q.spread_bps == pytest.approx(4.0)
    bars = b.history("SPY", 2)
    assert list(bars.closes) == [1.0, 2.0, 3.0] and bars.adv == 20


def test_order_payload_and_errors():
    bodies = []

    def h(req):
        if req.method == "POST":
            bodies.append(json.loads(req.content))
            return httpx.Response(200, json={"id": "o1", "status": "accepted", "filled_qty": "0",
                                             "filled_avg_price": None})
        return httpx.Response(403, text='{"message":"insufficient buying power"}')

    b = make(h)
    r = b.submit(OrderRequest("SPY", "buy", 3, "limit", 100.123, client_order_id="T-1"))
    assert r.id == "o1" and r.status == "accepted"
    assert bodies[0] == {"symbol": "SPY", "qty": "3", "side": "buy", "type": "limit", "time_in_force": "day",
                         "limit_price": "100.12", "client_order_id": "T-1"}
    with pytest.raises(BrokerError, match="403"):
        b.account()


def test_missing_quote_is_an_error():
    b = make(lambda req: httpx.Response(200, json={"quotes": {"SPY": {"bp": 0, "ap": 0}}}))
    with pytest.raises(BrokerError):
        b.quote("SPY")
