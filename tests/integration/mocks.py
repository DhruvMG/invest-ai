"""Fakes shared by the integration tests: a clock, Yahoo, SEC submissions."""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from invest_ai.sources.market import (
    Dividend,
    MarketDataError,
    MonthlyClose,
    PriceHistory,
    PriceQuote,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "sec"
BUCKET = "test-bucket"
START = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
AAPL_CIK = 320193
ARCHIVE = f"https://www.sec.gov/Archives/edgar/data/{AAPL_CIK}"

# Peers that can be ingested in tests: ticker -> (CIK, SIC, price).
PEERS = {
    "KO": (21344, "2080", 70.0),
    "JPM": (19617, "6021", 300.0),
    "NVDA": (1045810, "3674", 180.0),
}

TEN_K_HTML = (
    "<html><body><p>Item 1. Business</p><p>We make phones.</p>"
    "<p>Item 1A. Risk Factors</p><p>Risks abound.</p>"
    "<p>Item 7. Management's Discussion and Analysis</p><p>Sales rose.</p>"
    "<p>Item 8. Financial Statements</p></body></html>"
)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


class FakeMarket:
    def __init__(self) -> None:
        self.calls = 0
        self.fail = False
        self.source = "yahoo"
        self.history_tickers: list[str] = []

    def _hit(self) -> None:
        self.calls += 1
        if self.fail:
            raise MarketDataError("Too Many Requests")

    def quote(self, ticker: str) -> PriceQuote:
        self._hit()
        price = PEERS[ticker][2] if ticker in PEERS else 345.67
        return PriceQuote(price, START, "USD", 14.5e9, 5.0e12, self.source)

    def history(self, ticker: str, years: int) -> PriceHistory:
        self._hit()
        self.history_tickers.append(ticker)
        closes, value, scale = [], 100.0, 1.5 if ticker != "SPY" else 1.0
        for i in range(72):
            y, m = 2021 + i // 12, i % 12 + 1
            value *= 1 + scale * (0.02 if i % 2 else -0.01)
            closes.append(MonthlyClose(date(y, m, 1), value))
        return PriceHistory(closes, [Dividend(date(2026, 11, 12), 0.27)], self.source)


def _payload(
    cik: int, name: str, ticker: str, sic: str, rows: list[tuple[str, str, str, str, str]]
) -> dict[str, Any]:
    return {
        "cik": str(cik),
        "name": name,
        "tickers": [ticker],
        "exchanges": ["NYSE"],
        "sic": sic,
        "sicDescription": "",
        "fiscalYearEnd": "1231",
        "filings": {
            "recent": {
                "accessionNumber": [r[0] for r in rows],
                "form": [r[1] for r in rows],
                "filingDate": [r[2] for r in rows],
                "reportDate": ["" for _ in rows],
                "acceptanceDateTime": [f"{r[2]}T20:00:00.000Z" for r in rows],
                "items": [r[3] for r in rows],
                "primaryDocument": [r[4] for r in rows],
            }
        },
    }


def submissions(extra_10q: bool = False) -> dict[str, Any]:
    """Apple: one 10-K and one earnings 8-K (plus a new 10-Q if asked)."""
    rows = [
        ("0000320193-26-000100", "10-K", "2026-10-30", "", "aapl-10k.htm"),
        ("0000320193-26-000090", "8-K", "2026-10-30", "2.02,9.01", "aapl-8k.htm"),
    ]
    if extra_10q:
        rows.append(("0000320193-27-000010", "10-Q", "2027-01-30", "", "aapl-10q.htm"))
    payload = _payload(AAPL_CIK, "Apple Inc.", "AAPL", "3571", rows)
    payload["exchanges"] = ["Nasdaq"]
    payload["fiscalYearEnd"] = "0926"
    return payload


def peer_submissions(ticker: str) -> dict[str, Any]:
    """A peer with one 10-K; peers are ingested without documents."""
    cik, sic, _ = PEERS[ticker]
    rows = [(f"{cik:010d}-26-000001", "10-K", "2026-02-15", "", f"{ticker.lower()}-10k.htm")]
    return _payload(cik, ticker, ticker, sic, rows)
