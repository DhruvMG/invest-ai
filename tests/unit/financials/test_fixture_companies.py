"""The 5 demo companies (and 2 peers) normalise correctly from saved companyfacts.

Expected figures are from each company's 10-K, in USD (shares in units). Record
the fixtures with `python scripts/record_fixtures.py`.
"""

import json
from functools import cache
from pathlib import Path

import pytest

from invest_ai.financials.normalized import Derived, LineItem, NormalizedFinancials
from invest_ai.financials.xbrl_mapping import normalize

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "sec"
M = 1_000_000


@cache
def company(ticker: str) -> NormalizedFinancials:
    path = FIXTURES / f"companyfacts_{ticker}.json"
    return normalize(json.loads(path.read_text(encoding="utf-8")))


# ticker, fiscal year, revenue, FCF (CFO - capex - SBC), weighted diluted shares
TEN_K_FIGURES = [
    # Apple FY2024 (ended 2024-09-28): revenue 391,035; CFO 118,254, capex 9,447, SBC 11,688
    ("AAPL", 2024, 391_035 * M, (118_254 - 9_447 - 11_688) * M, 15_408_095_000),
    # Coca-Cola FY2024: revenue 47,061; CFO 6,805, capex 2,064, SBC 286
    ("KO", 2024, 47_061 * M, (6_805 - 2_064 - 286) * M, 4_320 * M),
    # NVIDIA FY2025 (ended 2025-01-26): revenue 130,497; CFO 64,089, capex 3,236, SBC 4,737
    ("NVDA", 2025, 130_497 * M, (64_089 - 3_236 - 4_737) * M, 24_804 * M),
    # JPMorgan FY2024: total net revenue 177,556. No capex line in the cash-flow
    # statement, so FCF is not available (banks don't use DCF).
    ("JPM", 2024, 177_556 * M, None, 2_879 * M),
]


@pytest.mark.parametrize(("ticker", "year", "revenue", "fcf", "shares"), TEN_K_FIGURES)
def test_10k_figures(
    ticker: str, year: int, revenue: float, fcf: float | None, shares: float
) -> None:
    n = company(ticker)

    assert n.annual_value(LineItem.REVENUE, year) == pytest.approx(revenue)
    if fcf is None:
        assert n.annual_value(Derived.FCF, year) is None
    else:
        assert n.annual_value(Derived.FCF, year) == pytest.approx(fcf)
    assert n.annual_value(LineItem.DILUTED_SHARES, year) == pytest.approx(shares)


@pytest.mark.parametrize("ticker", ["AAPL", "KO", "JPM", "NVDA"])
def test_established_companies_have_full_history_and_ttm(ticker: str) -> None:
    n = company(ticker)

    assert n.years_of_history() >= 5
    assert n.ttm_value(LineItem.REVENUE) is not None
    assert n.ttm_value(LineItem.NET_INCOME) is not None
    assert n.ttm_value(LineItem.DILUTED_SHARES) is not None
    assert n.ttm_value(LineItem.EQUITY) is not None


def test_ttm_revenue_is_four_consecutive_quarters() -> None:
    ttm = company("AAPL").ttm[LineItem.REVENUE]

    assert len(ttm.sources) == 4
    assert sum(f.value for f in ttm.sources) == pytest.approx(ttm.value)


def test_revenue_tag_changes_are_followed() -> None:
    # Apple moved from SalesRevenueNet to the ASC 606 revenue tag in FY2018.
    tags = company("AAPL").tags_used[LineItem.REVENUE]

    assert "SalesRevenueNet" in tags
    assert "RevenueFromContractWithCustomerExcludingAssessedTax" in tags


def test_coca_cola_non_usd_eps_rows_are_flagged() -> None:
    assert any("unit 'pure'" in w for w in company("KO").warnings)


def test_anthropic_has_no_xbrl_financials_yet() -> None:
    # Listed November 2026: only the S-1 and prospectus so far, which carry no
    # us-gaap facts. Routing's limited-history rule will apply.
    n = company("ANT")

    assert n.entity_name == "Anthropic, PBC"
    assert n.years_of_history() == 0
    assert n.ttm == {}
    assert n.warnings == ("companyfacts has no us-gaap financial data",)


# Peers that exercise the fallbacks (record with `record_fixtures.py --peers`).


def test_broadcom_net_income_and_d_and_a_use_fallback_tags() -> None:
    # Broadcom reports ProfitLoss, not NetIncomeLoss, and D&A as Depreciation plus
    # AmortizationOfIntangibleAssets. TTM to FY2026 (ended 2026-11-01).
    n = company("AVGO")
    net_income = n.ttm[LineItem.NET_INCOME]
    d_and_a = n.ttm[LineItem.D_AND_A]

    assert net_income.value == 45_466 * M
    assert {s.xbrl_tag for s in net_income.sources} == {"ProfitLoss"}
    assert d_and_a.value == 8_617 * M
    assert {s.xbrl_tag for s in d_and_a.sources} == {"Depreciation+AmortizationOfIntangibleAssets"}


def test_coke_consolidated_stale_share_counts_are_left_out() -> None:
    # Coca-Cola Consolidated stopped tagging diluted shares after 2019 and its
    # cover-page count is from 2016: neither is used, so the engine uses Yahoo's.
    n = company("COKE")

    assert LineItem.DILUTED_SHARES not in n.ttm
    assert any("cover-page shares outstanding are from 2016-03-04" in w for w in n.warnings)
    assert n.ttm[LineItem.NET_INCOME].value == 583_486_000
