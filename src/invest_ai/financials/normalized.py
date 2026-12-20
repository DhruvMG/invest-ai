"""Canonical line items and normalised financials: one value per item per period.

`FactValue` fields mirror the `financial_facts` table. Derived items (EBITDA,
FCF, net debt) are computed on read, never stored as facts.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum


class LineItem(StrEnum):
    REVENUE = "revenue"
    OPERATING_INCOME = "operating_income"
    NET_INCOME = "net_income"
    PRETAX_INCOME = "pretax_income"
    INCOME_TAX = "income_tax"
    INTEREST_EXPENSE = "interest_expense"
    D_AND_A = "d_and_a"
    CFO = "cfo"
    CAPEX = "capex"
    SBC = "sbc"
    CASH = "cash"
    ST_INVESTMENTS = "st_investments"
    TOTAL_DEBT = "total_debt"
    EQUITY = "equity"
    DILUTED_SHARES = "diluted_shares"
    EPS_DILUTED = "eps_diluted"
    DPS = "dps"


class Derived(StrEnum):
    EBITDA = "ebitda"  # operating_income + d_and_a
    FCF = "fcf"  # cfo - capex - sbc
    NET_DEBT = "net_debt"  # total_debt - cash - st_investments


class ItemKind(StrEnum):
    FLOW = "flow"  # additive over time: TTM = sum of 4 quarters, Q4 = FY - 9M
    AVERAGE = "average"  # weighted average over a period: not additive
    INSTANT = "instant"  # balance-sheet value at a date


INSTANT_ITEMS = frozenset(
    {LineItem.CASH, LineItem.ST_INVESTMENTS, LineItem.TOTAL_DEBT, LineItem.EQUITY}
)
AVERAGE_ITEMS = frozenset({LineItem.DILUTED_SHARES})


def item_kind(item: LineItem) -> ItemKind:
    if item in INSTANT_ITEMS:
        return ItemKind.INSTANT
    if item in AVERAGE_ITEMS:
        return ItemKind.AVERAGE
    return ItemKind.FLOW


@dataclass(frozen=True)
class FactValue:
    """One canonical value for one period, with where it came from."""

    line_item: LineItem
    period_start: date | None  # None for balance-sheet (instant) items
    period_end: date
    fiscal_year: int
    fiscal_period: str  # "FY", "Q1".."Q4"
    value: float
    unit: str
    xbrl_tag: str
    form: str
    accession: str
    derivation: str | None = None  # e.g. "FY - Q1 - Q2 - Q3"; None if reported


@dataclass(frozen=True)
class FiscalYear:
    year: int
    start: date
    end: date


@dataclass(frozen=True)
class TtmValue:
    """Trailing-twelve-month value: a sum of 4 quarters for flows, the latest
    reported value for balance-sheet and average items."""

    value: float
    period_end: date
    sources: tuple[FactValue, ...]


@dataclass(frozen=True)
class NormalizedFinancials:
    cik: int
    entity_name: str
    fiscal_years: tuple[FiscalYear, ...]  # oldest first, from 10-K annual periods
    annual: Mapping[LineItem, Mapping[int, FactValue]]
    quarterly: Mapping[LineItem, tuple[FactValue, ...]]  # oldest first
    ttm: Mapping[LineItem, TtmValue]
    warnings: tuple[str, ...] = ()
    tags_used: Mapping[LineItem, tuple[str, ...]] = field(default_factory=dict)

    # --- annual ---------------------------------------------------------------

    def years(self) -> list[int]:
        return [fy.year for fy in self.fiscal_years]

    def annual_value(self, item: LineItem | Derived, year: int) -> float | None:
        if isinstance(item, Derived):
            return _derive(item, lambda li: self.annual_value(li, year))
        fact = self.annual.get(item, {}).get(year)
        return fact.value if fact else None

    def annual_series(self, item: LineItem | Derived) -> dict[int, float]:
        """Year -> value, oldest first; years with no value are left out."""
        series: dict[int, float] = {}
        for year in self.years():
            value = self.annual_value(item, year)
            if value is not None:
                series[year] = value
        return series

    def years_of_history(self) -> int:
        """Fiscal years with both revenue and operating cash flow."""
        return sum(
            1
            for year in self.years()
            if self.annual_value(LineItem.REVENUE, year) is not None
            and self.annual_value(LineItem.CFO, year) is not None
        )

    # --- trailing twelve months -----------------------------------------------

    def ttm_value(self, item: LineItem | Derived) -> float | None:
        if isinstance(item, Derived):
            return _derive(item, self.ttm_value)
        entry = self.ttm.get(item)
        return entry.value if entry else None


def _derive(item: Derived, get: Callable[[LineItem], float | None]) -> float | None:
    if item is Derived.EBITDA:
        op, da = get(LineItem.OPERATING_INCOME), get(LineItem.D_AND_A)
        return None if op is None or da is None else op + da
    if item is Derived.FCF:
        cfo, capex, sbc = get(LineItem.CFO), get(LineItem.CAPEX), get(LineItem.SBC)
        if cfo is None or capex is None or sbc is None:
            return None
        return cfo - capex - sbc
    debt, cash = get(LineItem.TOTAL_DEBT), get(LineItem.CASH)
    if debt is None or cash is None:
        return None
    # Missing short-term investments count as zero; normalisation warns about it.
    return debt - cash - (get(LineItem.ST_INVESTMENTS) or 0.0)
