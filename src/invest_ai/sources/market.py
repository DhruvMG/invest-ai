"""Market data: the interface ingestion uses, and a fallback across sources.

Yahoo is tried first; when it fails (it often refuses cloud servers), the next
source is tried, currently Tiingo when a key is set. Each result says which
source supplied it, so the price and beta record where they came from.
Every source raises `MarketDataError` on failure; tests pass a fake.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol, TypeVar

MARKET_PROXY = "SPY"

T = TypeVar("T")


class MarketDataError(RuntimeError):
    pass


@dataclass(frozen=True)
class PriceQuote:
    price: float
    as_of: datetime  # time of the quote (UTC)
    currency: str | None
    shares_outstanding: float | None
    market_cap: float | None
    source: str  # yahoo, tiingo


@dataclass(frozen=True)
class MonthlyClose:
    month: date  # first day of the month
    close: float  # adjusted for splits and dividends


@dataclass(frozen=True)
class Dividend:
    paid: date
    amount: float


@dataclass(frozen=True)
class PriceHistory:
    closes: list[MonthlyClose]
    dividends: list[Dividend]
    source: str  # yahoo, tiingo


class MarketData(Protocol):
    def quote(self, ticker: str) -> PriceQuote: ...

    def history(self, ticker: str, years: int) -> PriceHistory: ...


SOURCE_LABELS = {"yahoo": "Yahoo", "tiingo": "Tiingo"}


def source_label(source: str | None) -> str:
    """Display name for a stored source id. Rows from before the fallback are Yahoo."""
    return SOURCE_LABELS.get(source or "yahoo", source or "Yahoo")


class FallbackMarketData:
    """Tries each source in order and returns the first answer."""

    def __init__(self, sources: Sequence[tuple[str, MarketData]]) -> None:
        if not sources:
            raise ValueError("at least one market data source is needed")
        self.sources = list(sources)

    def quote(self, ticker: str) -> PriceQuote:
        return self._first(lambda source: source.quote(ticker))

    def history(self, ticker: str, years: int) -> PriceHistory:
        return self._first(lambda source: source.history(ticker, years))

    def _first(self, call: Callable[[MarketData], T]) -> T:
        errors = []
        for name, source in self.sources:
            try:
                return call(source)
            except MarketDataError as exc:
                errors.append(f"{source_label(name)}: {exc}")
        raise MarketDataError("; ".join(errors))


def default_market() -> MarketData:
    """The sources in order: Yahoo, then Tiingo when a key is set. The one place
    that names concrete sources; everything else sees only `MarketData`."""
    from invest_ai.config import get_settings
    from invest_ai.sources.tiingo import TiingoMarketData
    from invest_ai.sources.yahoo import YahooMarketData

    sources: list[tuple[str, MarketData]] = [("yahoo", YahooMarketData())]
    if get_settings().tiingo_api_key:
        sources.append(("tiingo", TiingoMarketData.from_settings()))
    return FallbackMarketData(sources)
