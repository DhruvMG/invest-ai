"""Period rules and tag priority on small hand-built companyfacts payloads."""

from collections import defaultdict
from datetime import date
from typing import Any

import pytest

from invest_ai.financials.normalized import Derived, LineItem
from invest_ai.financials.xbrl_mapping import normalize

L = LineItem

FY24 = ("2024-01-01", "2024-12-31")
Q1_24 = ("2024-01-01", "2024-03-31")
Q2_24 = ("2024-04-01", "2024-06-30")
Q3_24 = ("2024-07-01", "2024-09-30")
Q4_24 = ("2024-10-01", "2024-12-31")
H1_24 = ("2024-01-01", "2024-06-30")
M9_24 = ("2024-01-01", "2024-09-30")
Q1_25 = ("2025-01-01", "2025-03-31")


def row(
    tag: str,
    val: float,
    period: tuple[str, str] | str,
    form: str = "10-K",
    filed: str = "2025-02-01",
    unit: str = "USD",
    accn: str = "0000000000-25-000001",
    taxonomy: str = "us-gaap",
) -> dict[str, Any]:
    r: dict[str, Any] = {"val": val, "form": form, "filed": filed, "accn": accn}
    if isinstance(period, tuple):
        r["start"], r["end"] = period
    else:
        r["end"] = period
    return {"taxonomy": taxonomy, "tag": tag, "unit": unit, "row": r}


def payload(*rows: dict[str, Any]) -> dict[str, Any]:
    facts: dict[str, Any] = defaultdict(lambda: defaultdict(lambda: {"units": defaultdict(list)}))
    for r in rows:
        facts[r["taxonomy"]][r["tag"]]["units"][r["unit"]].append(r["row"])
    return {"cik": 1, "entityName": "Test Co", "facts": facts}


def q(tag: str, val: float, period: tuple[str, str], filed: str = "2024-11-01") -> dict[str, Any]:
    return row(tag, val, period, form="10-Q", filed=filed)


# --- annual periods and tag priority ------------------------------------------------


def test_first_tag_with_data_wins_per_period() -> None:
    n = normalize(
        payload(
            row("SalesRevenueNet", 90, ("2023-01-01", "2023-12-31"), filed="2024-02-01"),
            row("RevenueFromContractWithCustomerExcludingAssessedTax", 99, FY24),
            row("Revenues", 100, FY24),
        )
    )

    assert n.years() == [2023, 2024]
    assert n.annual_series(L.REVENUE) == {2023: 90, 2024: 100}
    assert n.annual[L.REVENUE][2024].xbrl_tag == "Revenues"
    assert n.tags_used[L.REVENUE] == ("SalesRevenueNet", "Revenues")


def test_latest_filing_wins_for_restatements() -> None:
    n = normalize(
        payload(
            row("Revenues", 100, FY24, filed="2025-02-01", accn="A-2025"),
            row("Revenues", 95, FY24, filed="2026-02-01", accn="A-2026"),  # restated
        )
    )

    assert n.annual_value(L.REVENUE, 2024) == 95
    assert n.annual[L.REVENUE][2024].accession == "A-2026"


def test_annual_needs_10k_and_350_to_380_days() -> None:
    n = normalize(
        payload(
            row("Revenues", 100, FY24, form="10-Q"),
            row("Revenues", 100, ("2022-01-01", "2022-12-01"), form="10-K"),  # 334 days
            row("Revenues", 100, FY24, form="8-K"),
            row("NetIncomeLoss", 10, ("2023-01-01", "2023-12-31"), form="10-K/A"),
        )
    )

    assert n.years() == [2023]


def test_fiscal_year_is_labelled_by_end_year() -> None:
    n = normalize(payload(row("Revenues", 130, ("2024-01-29", "2025-01-26"))))

    assert n.years() == [2025]
    assert n.fiscal_years[0].start == date(2024, 1, 29)


def test_non_usd_units_are_skipped_and_flagged() -> None:
    n = normalize(
        payload(
            row("Revenues", 100, FY24),
            row("Revenues", 90, FY24, unit="EUR"),
            row("EarningsPerShareDiluted", 2.0, FY24, unit="pure"),
        )
    )

    assert n.annual_value(L.REVENUE, 2024) == 100
    assert n.annual_value(L.EPS_DILUTED, 2024) is None
    assert "skipped 1 Revenues value(s) in unit 'EUR'; only USD is used" in n.warnings
    assert "skipped 1 EarningsPerShareDiluted value(s) in unit 'pure'; only USD is used" in (
        n.warnings
    )


# --- quarters and TTM ---------------------------------------------------------------


def test_q4_is_fy_minus_first_three_quarters() -> None:
    n = normalize(
        payload(
            row("Revenues", 100, FY24),
            q("Revenues", 20, Q1_24),
            q("Revenues", 25, Q2_24),
            q("Revenues", 30, Q3_24),
        )
    )

    q4 = n.quarterly[L.REVENUE][-1]
    assert (q4.fiscal_period, q4.value) == ("Q4", 25)
    assert q4.derivation == "FY - Q1 - Q2 - Q3"
    assert (q4.period_start, q4.period_end) == (date(2024, 10, 1), date(2024, 12, 31))


def test_quarters_derived_from_year_to_date_totals() -> None:
    # Cash-flow statements in 10-Qs report 3, 6 and 9 months year to date.
    n = normalize(
        payload(
            row("NetCashProvidedByUsedInOperatingActivities", 100, FY24),
            q("NetCashProvidedByUsedInOperatingActivities", 20, Q1_24),
            q("NetCashProvidedByUsedInOperatingActivities", 45, H1_24),
            q("NetCashProvidedByUsedInOperatingActivities", 75, M9_24),
        )
    )

    quarters = n.quarterly[L.CFO]
    assert [(f.fiscal_period, f.value) for f in quarters] == [
        ("Q1", 20),
        ("Q2", 25),
        ("Q3", 30),
        ("Q4", 25),
    ]
    assert [f.derivation for f in quarters] == [
        None,
        "H1 - Q1",
        "9M - Q1 - Q2",
        "FY - Q1 - Q2 - Q3",
    ]
    assert n.ttm_value(L.CFO) == 100


def test_reported_quarter_beats_derived_one() -> None:
    n = normalize(
        payload(
            row("Revenues", 100, FY24),
            q("Revenues", 20, Q1_24),
            q("Revenues", 26, Q2_24),
            q("Revenues", 45, H1_24),
        )
    )

    assert n.quarterly[L.REVENUE][1].value == 26
    assert n.quarterly[L.REVENUE][1].derivation is None


def test_ttm_sums_last_four_quarters_across_years() -> None:
    n = normalize(
        payload(
            row("Revenues", 100, FY24),
            q("Revenues", 20, Q1_24),
            q("Revenues", 25, Q2_24),
            q("Revenues", 30, Q3_24),
            q("Revenues", 40, Q1_25, filed="2025-05-01"),
        )
    )

    ttm = n.ttm[L.REVENUE]
    assert ttm.value == 25 + 30 + 25 + 40
    assert ttm.period_end == date(2025, 3, 31)
    assert [f.fiscal_period for f in ttm.sources] == ["Q2", "Q3", "Q4", "Q1"]


def test_ttm_needs_four_consecutive_quarters() -> None:
    n = normalize(
        payload(
            row("Revenues", 100, FY24),
            q("Revenues", 20, Q1_24),
            q("Revenues", 30, Q3_24),  # Q2 missing, so Q4 can't be derived either
        )
    )

    assert n.ttm_value(L.REVENUE) is None
    assert "TTM revenue: the last 4 quarters are missing or not consecutive" in n.warnings


def test_stale_ttm_is_left_out() -> None:
    n = normalize(
        payload(
            row("Revenues", 100, FY24),
            q("Revenues", 20, Q1_24),
            q("Revenues", 25, Q2_24),
            q("Revenues", 30, Q3_24),
            q("Revenues", 40, Q1_25, filed="2025-05-01"),
            row("InterestExpense", 8, FY24),
            q("InterestExpense", 2, Q1_24),
            q("InterestExpense", 2, Q2_24),
            q("InterestExpense", 2, Q3_24),
        )
    )

    assert n.ttm_value(L.INTEREST_EXPENSE) is None
    assert any(
        w.startswith("TTM interest_expense: latest value ends 2024-12-31") for w in n.warnings
    )


def test_diluted_shares_are_not_summed_or_derived() -> None:
    tag = "WeightedAverageNumberOfDilutedSharesOutstanding"
    n = normalize(
        payload(
            row(tag, 100, FY24, unit="shares"),
            row(tag, 101, Q1_24, form="10-Q", unit="shares"),
            row(tag, 102, H1_24, form="10-Q", unit="shares"),
            row(tag, 99, Q1_25, form="10-Q", unit="shares", filed="2025-05-01"),
        )
    )

    assert [f.fiscal_period for f in n.quarterly[L.DILUTED_SHARES]] == ["Q1", "Q1"]
    assert n.annual_value(L.DILUTED_SHARES, 2024) == 100
    assert n.ttm_value(L.DILUTED_SHARES) == 99


def test_diluted_shares_fall_back_to_cover_page() -> None:
    n = normalize(
        payload(
            row("Revenues", 100, FY24),
            row(
                "EntityCommonStockSharesOutstanding",
                500,
                "2025-01-20",
                unit="shares",
                taxonomy="dei",
            ),
        )
    )

    assert n.ttm_value(L.DILUTED_SHARES) == 500
    assert any("dei:EntityCommonStockSharesOutstanding" in w for w in n.warnings)


def test_stale_cover_page_shares_are_not_used() -> None:
    # COKE: share facts stopped in 2019; its cover-page value is from 2016.
    n = normalize(
        payload(
            row("Revenues", 100, FY24),
            row(
                "EntityCommonStockSharesOutstanding",
                7_141_447,
                "2016-03-04",
                unit="shares",
                taxonomy="dei",
            ),
        )
    )

    assert n.ttm_value(L.DILUTED_SHARES) is None
    assert any("cover-page shares outstanding are from 2016-03-04" in w for w in n.warnings)


# --- fallbacks added for peers ---------------------------------------------------------


def test_net_income_falls_back_to_profit_loss() -> None:
    # AVGO and MNST report ProfitLoss; available-to-common comes before it.
    n = normalize(
        payload(
            row("NetIncomeLoss", 80, ("2022-01-01", "2022-12-31"), filed="2023-02-01"),
            row("ProfitLoss", 91, ("2023-01-01", "2023-12-31"), filed="2024-02-01"),
            row("ProfitLoss", 101, FY24),
            row("NetIncomeLossAvailableToCommonStockholdersBasic", 100, FY24),
        )
    )

    assert n.annual_series(L.NET_INCOME) == {2022: 80, 2023: 91, 2024: 100}
    assert (
        n.annual[L.NET_INCOME][2024].xbrl_tag == "NetIncomeLossAvailableToCommonStockholdersBasic"
    )


def test_d_and_a_sums_depreciation_and_amortisation_without_a_combined_tag() -> None:
    # INTC, AVGO, KDP: depreciation and intangible amortisation are separate tags.
    n = normalize(
        payload(
            row("Depreciation", 60, FY24),
            row("AmortizationOfIntangibleAssets", 40, FY24),
            q("Depreciation", 16, Q1_25, filed="2025-05-01"),
            q("AmortizationOfIntangibleAssets", 9, Q1_25, filed="2025-05-01"),
        )
    )

    assert n.annual_value(L.D_AND_A, 2024) == 100
    assert n.annual[L.D_AND_A][2024].xbrl_tag == "Depreciation+AmortizationOfIntangibleAssets"
    assert [f.value for f in n.quarterly[L.D_AND_A]] == [25]


def test_d_and_a_sum_needs_both_parts_and_a_combined_tag_wins() -> None:
    only_depreciation = normalize(
        payload(row("Revenues", 500, FY24), row("Depreciation", 60, FY24))
    )
    both = normalize(
        payload(
            row("DepreciationDepletionAndAmortization", 110, FY24),
            row("Depreciation", 60, FY24),
            row("AmortizationOfIntangibleAssets", 40, FY24),
        )
    )

    assert only_depreciation.annual_value(L.D_AND_A, 2024) is None  # AMD, MRVL: no D&A
    assert both.annual_value(L.D_AND_A, 2024) == 110


def test_d_and_a_parts_must_come_from_the_same_filing_period() -> None:
    n = normalize(
        payload(
            row("Depreciation", 60, FY24),
            row("AmortizationOfIntangibleAssets", 40, ("2023-01-01", "2023-12-31")),
        )
    )

    assert n.annual_series(L.D_AND_A) == {}


# --- balance sheet and derived items -------------------------------------------------


def test_balance_sheet_annual_and_latest() -> None:
    n = normalize(
        payload(
            row("Revenues", 100, FY24),
            row("StockholdersEquity", 500, "2024-12-31"),
            row("StockholdersEquity", 480, "2023-12-31"),
            q("Revenues", 40, Q1_25, filed="2025-05-01"),
            row("StockholdersEquity", 520, "2025-03-31", form="10-Q", filed="2025-05-01"),
        )
    )

    assert n.annual_value(L.EQUITY, 2024) == 500
    assert n.ttm_value(L.EQUITY) == 520


def test_total_debt_sums_long_and_short_term_parts() -> None:
    end = "2024-12-31"
    n = normalize(
        payload(
            row("Revenues", 100, FY24),
            row("LongTermDebtNoncurrent", 70, end),
            row("LongTermDebtCurrent", 10, end),
            row("CommercialPaper", 5, end),
            row("ShortTermBorrowings", 2, end),
        )
    )

    fact = n.annual[L.TOTAL_DEBT][2024]
    assert fact.value == 87
    assert (
        fact.xbrl_tag
        == "LongTermDebtNoncurrent+LongTermDebtCurrent+ShortTermBorrowings+CommercialPaper"
    )


def test_total_debt_prefers_long_term_debt_total() -> None:
    end = "2024-12-31"
    n = normalize(
        payload(
            row("Revenues", 100, FY24),
            row("LongTermDebt", 80, end),
            row("LongTermDebtNoncurrent", 70, end),
            row("LongTermDebtCurrent", 10, end),
        )
    )

    assert n.annual_value(L.TOTAL_DEBT, 2024) == 80


def test_total_debt_falls_back_to_lease_inclusive_tag() -> None:
    n = normalize(
        payload(
            row("Revenues", 100, FY24),
            row(
                "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities", 44, "2024-12-31"
            ),
        )
    )

    assert n.annual_value(L.TOTAL_DEBT, 2024) == 44


def test_derived_items() -> None:
    end = "2024-12-31"
    n = normalize(
        payload(
            row("Revenues", 1000, FY24),
            row("OperatingIncomeLoss", 200, FY24),
            row("DepreciationDepletionAndAmortization", 50, FY24),
            row("NetCashProvidedByUsedInOperatingActivities", 300, FY24),
            row("PaymentsToAcquirePropertyPlantAndEquipment", 60, FY24),
            row("ShareBasedCompensation", 40, FY24),
            row("LongTermDebt", 400, end),
            row("CashAndCashEquivalentsAtCarryingValue", 100, end),
            row("MarketableSecuritiesCurrent", 50, end),
        )
    )

    assert n.annual_value(Derived.EBITDA, 2024) == 250
    assert n.annual_value(Derived.FCF, 2024) == 200
    assert n.annual_value(Derived.NET_DEBT, 2024) == 250
    assert n.years_of_history() == 1


def test_missing_short_term_investments_count_as_zero_with_warning() -> None:
    end = "2024-12-31"
    n = normalize(
        payload(
            row("Revenues", 1000, FY24),
            row("LongTermDebt", 400, end),
            row("CashAndCashEquivalentsAtCarryingValue", 100, end),
        )
    )

    assert n.ttm_value(Derived.NET_DEBT) == 300
    assert "short-term investments not found; treated as 0 in net debt" in n.warnings


def test_missing_component_gives_no_derived_value() -> None:
    n = normalize(
        payload(
            row("Revenues", 1000, FY24),
            row("NetCashProvidedByUsedInOperatingActivities", 300, FY24),
            row("ShareBasedCompensation", 40, FY24),
        )
    )

    assert n.annual_value(Derived.FCF, 2024) is None
    assert n.annual_value(Derived.EBITDA, 2024) is None
    assert n.annual_value(Derived.NET_DEBT, 2024) is None


def test_no_us_gaap_data() -> None:
    n = normalize({"cik": 9, "entityName": "New Co", "facts": {"ffd": {}}})

    assert n.years() == []
    assert n.years_of_history() == 0
    assert n.ttm == {}
    assert n.warnings == ("companyfacts has no us-gaap financial data",)


@pytest.mark.parametrize("form", ["10-K/A", "10-Q/A"])
def test_amended_filings_count(form: str) -> None:
    period = FY24 if form == "10-K/A" else Q1_24
    n = normalize(
        payload(
            row("Revenues", 100, FY24), row("Revenues", 90, period, form=form, filed="2026-01-01")
        )
    )

    if form == "10-K/A":
        assert n.annual_value(L.REVENUE, 2024) == 90
    else:
        assert n.quarterly[L.REVENUE][0].value == 90


# --- debt-free companies ------------------------------------------------------------

DEBT_FREE_BASE = (
    row("Revenues", 100, FY24),
    row("StockholdersEquity", 500, "2024-12-31"),
    q("Revenues", 40, Q1_25, filed="2025-05-01"),
    row("StockholdersEquity", 520, "2025-03-31", form="10-Q", filed="2025-05-01"),
    row("CashAndCashEquivalentsAtCarryingValue", 60, "2025-03-31", form="10-Q", filed="2025-05-01"),
)


def test_no_debt_on_the_10k_balance_sheet_counts_as_zero() -> None:
    # Debt repaid during 2024 (a 10-Q value), none on the 10-K balance sheet or since.
    old_debt = row("LongTermDebt", 750, "2024-03-31", form="10-Q", filed="2024-05-01")
    n = normalize(payload(*DEBT_FREE_BASE, old_debt))

    debt = n.ttm[L.TOTAL_DEBT]
    assert debt.value == 0
    assert debt.period_end.isoformat() == "2025-03-31"
    source = debt.sources[0]
    assert source.xbrl_tag == "none reported"
    assert source.form == "10-K"
    assert source.derivation == (
        "no debt on the 10-K balance sheet for FY ending 2024-12-31; treated as 0"
    )
    assert n.ttm_value(Derived.NET_DEBT) is not None
    assert not any("net debt is unavailable" in w for w in n.warnings)


@pytest.mark.parametrize(
    "borrowing",
    [
        # Unmapped convertible notes on the 10-K balance sheet.
        row("ConvertibleLongTermNotesPayable", 167, "2024-12-31"),
        # A borrowing reported in a 10-Q after the year end.
        row("LineOfCredit", 50, "2025-03-31", form="10-Q", filed="2025-05-01"),
    ],
)
def test_borrowing_like_tags_block_the_zero(borrowing: dict[str, Any]) -> None:
    n = normalize(payload(*DEBT_FREE_BASE, borrowing))

    assert L.TOTAL_DEBT not in n.ttm
    assert any("net debt is unavailable" in w for w in n.warnings)


def test_debt_securities_held_and_credit_capacity_do_not_block_the_zero() -> None:
    n = normalize(
        payload(
            *DEBT_FREE_BASE,
            row("AvailableForSaleSecuritiesDebtSecurities", 900, "2024-12-31"),
            row("LineOfCreditFacilityMaximumBorrowingCapacity", 750, "2024-12-31"),
            row("LongTermDebt", 0, "2024-12-31"),  # a zero balance is not debt
        )
    )

    assert n.ttm[L.TOTAL_DEBT].value == 0


def test_no_zero_without_a_10k_balance_sheet() -> None:
    n = normalize(payload(row("Revenues", 100, FY24)))

    assert L.TOTAL_DEBT not in n.ttm
