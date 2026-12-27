"""yfinance wrapper, with yfinance.Ticker replaced by a fake: no network."""

from typing import Any, ClassVar

import pandas as pd
import pytest

from invest_ai.sources import yahoo
from invest_ai.sources.yahoo import MarketDataError, YahooMarketData


class FakeTicker:
    info: ClassVar[dict[str, Any]] = {}
    history_frame = pd.DataFrame()
    dividend_series = pd.Series(dtype=float)
    fail = False

    def __init__(self, symbol: str) -> None:
        if FakeTicker.fail:
            raise RuntimeError("Too Many Requests")
        self.symbol = symbol
        self.info = FakeTicker.info
        self.dividends = FakeTicker.dividend_series

    def history(self, **_: Any) -> pd.DataFrame:
        return FakeTicker.history_frame


@pytest.fixture(autouse=True)
def fake_yfinance(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeTicker.fail = False
    monkeypatch.setattr(yahoo.yf, "Ticker", FakeTicker)


def test_quote() -> None:
    FakeTicker.info = {
        "currentPrice": 345.67,
        "regularMarketTime": 1798135201,
        "currency": "USD",
        "sharesOutstanding": 14_532_182_000,
        "marketCap": 5.02e12,
    }

    q = YahooMarketData().quote("AAPL")

    assert q.price == 345.67
    assert q.as_of.year == 2026
    assert q.shares_outstanding == 14_532_182_000


def test_quote_without_price_fails() -> None:
    FakeTicker.info = {"currentPrice": None}

    with pytest.raises(MarketDataError, match="no price"):
        YahooMarketData().quote("AAPL")


def test_quote_failure_is_wrapped() -> None:
    FakeTicker.fail = True

    with pytest.raises(MarketDataError, match="Too Many Requests"):
        YahooMarketData().quote("AAPL")


def test_monthly_closes_drop_nan() -> None:
    index = pd.DatetimeIndex(["2026-10-01", "2026-11-01", "2026-12-01"], tz="America/New_York")
    FakeTicker.history_frame = pd.DataFrame({"Close": [344.4, float("nan"), 345.7]}, index=index)

    closes = YahooMarketData().monthly_closes("AAPL", 6)

    assert [(c.month.isoformat(), c.close) for c in closes] == [
        ("2026-10-01", 344.4),
        ("2026-12-01", 345.7),
    ]


def test_empty_history_fails() -> None:
    FakeTicker.history_frame = pd.DataFrame({"Close": []})

    with pytest.raises(MarketDataError, match="empty"):
        YahooMarketData().monthly_closes("AAPL", 6)


def test_dividends() -> None:
    index = pd.DatetimeIndex(["2026-08-10 09:30", "2026-11-12 09:30"], tz="America/New_York")
    FakeTicker.dividend_series = pd.Series([0.27, 0.27], index=index)

    divs = YahooMarketData().dividends("AAPL")

    assert [(d.paid.isoformat(), d.amount) for d in divs] == [
        ("2026-08-10", 0.27),
        ("2026-11-12", 0.27),
    ]


def test_history_combines_closes_and_dividends() -> None:
    FakeTicker.history_frame = pd.DataFrame(
        {"Close": [100.0, 101.0]}, index=pd.to_datetime(["2026-11-01", "2026-12-01"])
    )
    FakeTicker.dividend_series = pd.Series([0.26], index=pd.to_datetime(["2026-11-14"]))

    history = YahooMarketData().history("KO", 6)

    assert history.source == "yahoo"
    assert len(history.closes) == 2 and history.dividends[0].amount == 0.26
