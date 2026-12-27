"""FallbackMarketData: first source that answers wins; failures are combined."""

from datetime import UTC, date, datetime

import pytest

from invest_ai.sources.market import (
    FallbackMarketData,
    MarketDataError,
    MonthlyClose,
    PriceHistory,
    PriceQuote,
    source_label,
)


class Source:
    def __init__(self, name: str, fail: bool = False) -> None:
        self.name = name
        self.fail = fail
        self.calls = 0

    def quote(self, ticker: str) -> PriceQuote:
        self.calls += 1
        if self.fail:
            raise MarketDataError(f"{self.name} refused")
        return PriceQuote(10.0, datetime(2026, 12, 24, tzinfo=UTC), None, None, None, self.name)

    def history(self, ticker: str, years: int) -> PriceHistory:
        self.calls += 1
        if self.fail:
            raise MarketDataError(f"{self.name} refused")
        return PriceHistory([MonthlyClose(date(2026, 12, 1), 10.0)], [], self.name)


def test_first_source_answers_and_the_second_is_not_called() -> None:
    yahoo, tiingo = Source("yahoo"), Source("tiingo")

    quote = FallbackMarketData([("yahoo", yahoo), ("tiingo", tiingo)]).quote("WEN")

    assert quote.source == "yahoo"
    assert tiingo.calls == 0


def test_falls_back_when_the_first_source_fails() -> None:
    market = FallbackMarketData(
        [("yahoo", Source("yahoo", fail=True)), ("tiingo", Source("tiingo"))]
    )

    assert market.quote("WEN").source == "tiingo"
    assert market.history("WEN", 6).source == "tiingo"


def test_all_failing_names_every_source() -> None:
    market = FallbackMarketData(
        [("yahoo", Source("yahoo", fail=True)), ("tiingo", Source("tiingo", fail=True))]
    )

    with pytest.raises(MarketDataError, match=r"Yahoo: yahoo refused; Tiingo: tiingo refused"):
        market.quote("WEN")


def test_needs_a_source() -> None:
    with pytest.raises(ValueError):
        FallbackMarketData([])


def test_source_labels() -> None:
    assert source_label("tiingo") == "Tiingo"
    assert source_label("yahoo") == "Yahoo"
    assert source_label(None) == "Yahoo"  # stored before the fallback existed
