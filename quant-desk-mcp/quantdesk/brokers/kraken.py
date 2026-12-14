"""Live crypto prices from Kraken's public market data. No key, no account.

This is data only. Orders still go to the paper broker, so you can watch an
agent trade real prices with simulated money, at any hour of the week.
"""

from __future__ import annotations

import datetime as dt
import time
from typing import Any

import httpx
import numpy as np

from .base import Bars, BrokerError, Quote

URL = "https://api.kraken.com/0/public"
ALIAS = {"BTC": "XBT", "DOGE": "XDG"}


def pair(symbol: str) -> str:
    base, _, quote = symbol.upper().partition("-")
    if not base or not quote:
        raise BrokerError(f"write crypto symbols like BTC-USD, got {symbol}")
    return ALIAS.get(base, base) + ALIAS.get(quote, quote)


class KrakenMarket:
    def __init__(self, http: httpx.Client | None = None, quote_ttl: float = 2.0, bars_ttl: float = 1800.0):
        self.http = http or httpx.Client(timeout=10.0)
        self.quote_ttl, self.bars_ttl = quote_ttl, bars_ttl
        self._cache: dict[tuple[str, str], tuple[float, Any]] = {}

    def _get(self, path: str, symbol: str, ttl: float, **params) -> Any:
        key = (path, symbol)
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        try:
            r = self.http.get(f"{URL}/{path}", params={"pair": pair(symbol), **params})
            r.raise_for_status()
            j = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise BrokerError(f"kraken data: {type(e).__name__}") from e
        if j.get("error"):
            raise BrokerError(f"kraken data for {symbol}: {'; '.join(j['error'])}")
        value = next(v for k, v in j["result"].items() if k != "last")
        self._cache[key] = (time.monotonic(), value)
        return value

    def quote(self, symbol: str) -> Quote:
        t = self._get("Ticker", symbol, self.quote_ttl)
        return Quote(symbol, float(t["b"][0]), float(t["a"][0]))

    def price(self, symbol: str) -> float:
        return self.quote(symbol).mid

    def history(self, symbol: str, days: int) -> Bars:
        rows = self._get("OHLC", symbol, self.bars_ttl, interval=1440)[:-1]   # the last candle is still forming
        rows = rows[-(days + 1):]
        if not rows:
            raise BrokerError(f"no history for {symbol}")
        return Bars(np.array([float(r[4]) for r in rows]), np.array([float(r[6]) for r in rows]),
                    [dt.datetime.fromtimestamp(r[0], dt.UTC).date().isoformat() for r in rows])
