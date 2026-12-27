"""Market data from yfinance: price, monthly adjusted closes, dividends.

yfinance is unofficial and often throttled from cloud servers, so every call
raises `MarketDataError` on failure; `FallbackMarketData` then tries the next
source. The shared types live in `invest_ai.sources.market`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import yfinance as yf

from invest_ai.sources.market import (
    MARKET_PROXY,
    Dividend,
    MarketData,
    MarketDataError,
    MonthlyClose,
    PriceHistory,
    PriceQuote,
)

__all__ = [
    "MARKET_PROXY",
    "Dividend",
    "MarketData",
    "MarketDataError",
    "MonthlyClose",
    "PriceHistory",
    "PriceQuote",
    "YahooMarketData",
]

SOURCE = "yahoo"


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
            source=SOURCE,
        )

    def history(self, ticker: str, years: int) -> PriceHistory:
        return PriceHistory(self.monthly_closes(ticker, years), self.dividends(ticker), SOURCE)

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
