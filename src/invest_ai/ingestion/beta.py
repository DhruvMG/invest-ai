"""Beta from monthly adjusted closes of the stock and SPY (pure)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from invest_ai.sources.market import MonthlyClose
from invest_ai.valuation.assumptions import ValuationDefaults
from invest_ai.valuation.wacc import BetaEstimate, estimate_beta, simple_returns


def _next_month(day: date) -> date:
    return date(day.year + day.month // 12, day.month % 12 + 1, 1)


def aligned_returns(
    stock: Sequence[MonthlyClose], market: Sequence[MonthlyClose], today: date
) -> tuple[list[float], list[float]]:
    """Simple monthly returns over the longest run of consecutive complete months
    both series have. The current (incomplete) month is left out."""
    current_month = today.replace(day=1)
    stock_by_month = {c.month: c.close for c in stock if c.month < current_month}
    market_by_month = {c.month: c.close for c in market if c.month < current_month}
    months = sorted(stock_by_month.keys() & market_by_month.keys())

    # Keep the most recent unbroken run of months, so no return spans a gap.
    run: list[date] = []
    for month in months:
        if run and month != _next_month(run[-1]):
            run = []
        run.append(month)
    return (
        simple_returns([stock_by_month[m] for m in run]),
        simple_returns([market_by_month[m] for m in run]),
    )


def beta_from_closes(
    stock: Sequence[MonthlyClose],
    market: Sequence[MonthlyClose],
    today: date,
    defaults: ValuationDefaults | None = None,
) -> BetaEstimate:
    asset, mkt = aligned_returns(stock, market, today)
    return estimate_beta(asset, mkt, defaults or ValuationDefaults())
