"""Beta from monthly closes: alignment, incomplete month, gaps."""

from datetime import date

import pytest

from invest_ai.ingestion.beta import aligned_returns, beta_from_closes
from invest_ai.sources.yahoo import MonthlyClose


def months(start: date, count: int) -> list[date]:
    result = []
    y, m = start.year, start.month
    for _ in range(count):
        result.append(date(y, m, 1))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return result


def series(dates: list[date], values: list[float]) -> list[MonthlyClose]:
    return [MonthlyClose(d, v) for d, v in zip(dates, values, strict=True)]


def test_current_month_is_left_out() -> None:
    ds = months(date(2026, 9, 1), 4)  # Sep..Dec 2026
    stock = series(ds, [100, 110, 121, 999])
    market = series(ds, [50, 55, 55, 999])

    asset, mkt = aligned_returns(stock, market, today=date(2026, 12, 25))

    assert asset == pytest.approx([0.10, 0.10])
    assert mkt == pytest.approx([0.10, 0.0])


def test_only_shared_consecutive_months_are_used() -> None:
    ds = months(date(2026, 1, 1), 6)
    stock = series(ds, [1, 2, 3, 4, 5, 6])
    market = series([d for d in ds if d.month != 3], [1, 2, 4, 5, 6])  # March missing

    asset, _ = aligned_returns(stock, market, today=date(2026, 12, 1))

    assert len(asset) == 2  # April..June only: no return spans the gap


def test_beta_of_a_stock_that_moves_twice_the_market() -> None:
    ds = months(date(2020, 1, 1), 72)
    market_values, stock_values = [100.0], [100.0]
    for i in range(1, 72):
        r = 0.02 if i % 2 else -0.01
        market_values.append(market_values[-1] * (1 + r))
        stock_values.append(stock_values[-1] * (1 + 2 * r))

    beta = beta_from_closes(series(ds, stock_values), series(ds, market_values), date(2026, 12, 25))

    assert beta.raw == pytest.approx(2.0)
    assert beta.adjusted.value == pytest.approx(0.67 * 2.0 + 0.33)


def test_short_history_gives_beta_one_with_flag() -> None:
    ds = months(date(2025, 1, 1), 12)
    beta = beta_from_closes(
        series(ds, list(range(1, 13))), series(ds, list(range(2, 14))), date(2026, 1, 15)
    )

    assert beta.adjusted.value == 1.0
    assert beta.flags == ("beta set to 1.0: only 11 monthly returns, need 36",)
