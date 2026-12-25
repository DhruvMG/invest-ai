"""Market data from yfinance: price, monthly adjusted closes, dividends.

yfinance is unofficial and often throttled from cloud servers, so every call
raises `MarketDataError` on failure and callers fall back to stored data.
`MarketData` is the interface the ingestion service uses; tests pass a fake.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Protocol

import yfinance as yf

MARKET_PROXY = "SPY"


class MarketDataError(RuntimeError):
    pass


@dataclass(frozen=True)
class PriceQuote:
    price: float
    as_of: datetime  # time of the quote (UTC)
    currency: str | None
    shares_outstanding: float | None
    market_cap: float | None


@dataclass(frozen=True)
class MonthlyClose:
    month: date  # first day of the month
    close: float  # adjusted for splits and dividends


@dataclass(frozen=True)
class Dividend:
    paid: date
    amount: float


class MarketData(Protocol):
    def quote(self, ticker: str) -> PriceQuote: ...

    def monthly_closes(self, ticker: str, years: int) -> list[MonthlyClose]: ...

    def dividends(self, ticker: str) -> list[Dividend]: ...


def _float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result else None  # drop NaN


class YahooMarketData:
    def quote(self, ticker: str) -> PriceQuote:
        try:
            info: dict[str, Any] = yf.Ticker(ticker).info
        except Exception as exc:  # yfinance raises many types
            raise MarketDataError(f"price for {ticker} unavailable: {exc}") from exc
        price = _float(info.get("currentPrice")) or _float(info.get("regularMarketPrice"))
        if price is None:
            raise MarketDataError(f"price for {ticker} unavailable: no price in the response")
        stamp = info.get("regularMarketTime")
        as_of = datetime.fromtimestamp(stamp, UTC) if isinstance(stamp, int) else datetime.now(UTC)
        return PriceQuote(
            price=price,
            as_of=as_of,
            currency=info.get("currency"),
            shares_outstanding=_float(info.get("sharesOutstanding")),
            market_cap=_float(info.get("marketCap")),
        )

    def monthly_closes(self, ticker: str, years: int) -> list[MonthlyClose]:
        try:
            frame = yf.Ticker(ticker).history(period=f"{years}y", interval="1mo", auto_adjust=True)
        except Exception as exc:
            raise MarketDataError(f"price history for {ticker} unavailable: {exc}") from exc
        closes = [
            MonthlyClose(stamp.date().replace(day=1), value)
            for stamp, raw in frame["Close"].items()
            if (value := _float(raw)) is not None
        ]
        if not closes:
            raise MarketDataError(f"price history for {ticker} unavailable: empty response")
        return closes

    def dividends(self, ticker: str) -> list[Dividend]:
        try:
            series = yf.Ticker(ticker).dividends
        except Exception as exc:
            raise MarketDataError(f"dividends for {ticker} unavailable: {exc}") from exc
        return [
            Dividend(stamp.date(), value)
            for stamp, raw in series.items()
            if (value := _float(raw)) is not None
        ]
