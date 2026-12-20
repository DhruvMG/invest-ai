"""Builders for valuation test inputs. Defaults match the V2 golden case."""

from dataclasses import replace
from typing import Any

from invest_ai.valuation.assumptions import Assumptions
from invest_ai.valuation.types import AssumedValue, CompanyInputs, Source


def av(value: float, source: Source = Source.DEFAULT) -> AssumedValue:
    return AssumedValue(value=value, source=source)


BASE_ASSUMPTIONS = Assumptions(
    rf=av(0.04, Source.FRED),
    erp=av(0.05),
    beta=av(1.0, Source.COMPUTED),
    cost_of_equity=av(0.10, Source.COMPUTED),
    cost_of_debt=av(0.05, Source.COMPUTED),
    tax_rate=av(0.21, Source.COMPUTED),
    wacc=av(0.09, Source.COMPUTED),
    g_terminal=av(0.025),
    starting_growth=av(0.10, Source.COMPUTED),
    fcff_margin=av(0.15, Source.COMPUTED),
    dividend_growth=av(0.06, Source.COMPUTED),
    roe=av(0.12, Source.COMPUTED),
    payout=av(0.50, Source.COMPUTED),
)

BASE_COMPANY = CompanyInputs(
    price=30.21,
    diluted_shares=100.0,
    net_debt=200.0,
    revenue_latest_fy=1000.0,
    revenue_ttm=1000.0,
    ebitda_ttm=500.0,
    eps_ttm=5.0,
    book_value_per_share=50.0,
    dps_latest_fy=2.0,
    revenue_cagr_5y=0.074,
)


def make_assumptions(**overrides: Any) -> Assumptions:
    return replace(BASE_ASSUMPTIONS, **overrides)


def make_company(**overrides: Any) -> CompanyInputs:
    return replace(BASE_COMPANY, **overrides)
