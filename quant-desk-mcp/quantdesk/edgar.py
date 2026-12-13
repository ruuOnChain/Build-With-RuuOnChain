"""SEC filings and reported numbers, as they were known on a given day.

EDGAR keeps the date every number was filed. Asking for a value `as_of` a day
returns only what had been filed by then, so later restatements do not leak into
a backtest. The SEC asks automated clients to identify themselves: set
SEC_USER_AGENT to something like "Your Name you@example.com".
"""

from __future__ import annotations

import os
import time
from typing import Any

import httpx

CONCEPTS = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"],
    "net_income": ["NetIncomeLoss"],
    "eps": ["EarningsPerShareDiluted"],
    "operating_income": ["OperatingIncomeLoss"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities"],
    "assets": ["Assets"],
    "liabilities": ["Liabilities"],
    "equity": ["StockholdersEquity"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue"],
    "long_term_debt": ["LongTermDebtNoncurrent", "LongTermDebt"],
}


class Edgar:
    def __init__(self, http: httpx.Client | None = None, user_agent: str | None = None):
        self.agent = user_agent or os.environ.get("SEC_USER_AGENT", "")
        self.http = http or httpx.Client(timeout=15.0)
        self._cik: dict[str, int] = {}
        self._last = 0.0

    def _get(self, url: str) -> Any:
        if not self.agent:
            raise ValueError("set SEC_USER_AGENT to your name and email, the SEC requires it")
        time.sleep(max(0.0, 0.12 - (time.monotonic() - self._last)))      # the SEC allows ten requests a second
        self._last = time.monotonic()
        try:
            r = self.http.get(url, headers={"User-Agent": self.agent})
        except httpx.HTTPError as e:
            raise ValueError(f"SEC EDGAR did not answer: {type(e).__name__}") from e
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise ValueError(f"SEC EDGAR returned {r.status_code}")
        return r.json()

    def cik(self, symbol: str) -> int:
        if not self._cik:
            rows = self._get("https://www.sec.gov/files/company_tickers.json") or {}
            self._cik = {r["ticker"].upper(): int(r["cik_str"]) for r in rows.values()}
        hit = self._cik.get(symbol.upper().replace(".", "-"))
        if hit is None:
            raise ValueError(f"{symbol} is not in the SEC's ticker list")
        return hit

    def filings(self, symbol: str, forms: list[str] | None = None, n: int = 10) -> list[dict[str, Any]]:
        cik = self.cik(symbol)
        rec = (self._get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json") or {}).get("filings", {}).get("recent", {})
        want = {f.upper() for f in forms or []}
        out = []
        for form, filed, acc, doc, period in zip(*(rec.get(k, []) for k in (
                "form", "filingDate", "accessionNumber", "primaryDocument", "reportDate"))):
            if want and form.upper() not in want:
                continue
            out.append({"form": form, "filed": filed, "period": period,
                        "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}"})
            if len(out) == n:
                break
        return out

    def fundamental(self, symbol: str, concept: str, as_of: str | None = None, n: int = 8) -> dict[str, Any]:
        """The last n reported periods, each with the newest value filed on or before `as_of`."""
        if concept not in CONCEPTS:
            raise ValueError(f"concept must be one of {sorted(CONCEPTS)}")
        cik = self.cik(symbol)
        best: list[dict[str, Any]] = []
        for tag in CONCEPTS[concept]:
            j = self._get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/us-gaap/{tag}.json")
            if not j:
                continue
            known: dict[tuple, dict[str, Any]] = {}
            for unit, rows in j["units"].items():
                for r in rows:
                    if as_of and r["filed"] > as_of:
                        continue
                    key = (r.get("start"), r["end"], unit)
                    if key not in known or r["filed"] >= known[key]["filed"]:
                        known[key] = {"start": r.get("start"), "end": r["end"], "value": r["val"], "unit": unit,
                                      "filed": r["filed"], "form": r["form"], "tag": tag}
            rows = sorted(known.values(), key=lambda r: (r["end"], r["start"] or ""))
            if rows and (not best or rows[-1]["end"] > best[-1]["end"]):
                best = rows                                    # companies switch tags, keep the one still in use
        return {"symbol": symbol.upper(), "concept": concept, "as_of": as_of or "today", "periods": best[-n:],
                "note": "periods can be a quarter or a year to date, compare start and end"}
