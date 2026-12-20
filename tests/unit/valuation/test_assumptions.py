import logging

import pytest

from invest_ai.valuation.assumptions import (
    ValuationDefaults,
    check_spread,
    cost_of_debt,
    dividend_growth,
    fcff_margin,
    payout_average,
    revenue_cagr,
    risk_free_rate,
    roe_average,
    starting_growth,
    sustainable_growth,
    tax_rate,
)
from invest_ai.valuation.types import InvalidAssumptions, Source

from .helpers import av, make_assumptions

D = ValuationDefaults()


# Risk-free rate


def test_risk_free_rate_from_fred() -> None:
    rf = risk_free_rate(0.0431, "2026-12-18", D)
    assert (rf.value, rf.source, rf.note) == (0.0431, Source.FRED, "FRED DGS10 2026-12-18")


def test_risk_free_rate_fallback_logs_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        rf = risk_free_rate(None, None, D)
    assert (rf.value, rf.source) == (0.042, Source.DEFAULT)
    assert "FRED" in caplog.text


# Cost of debt


def test_cost_of_debt_uses_average_debt() -> None:
    kd = cost_of_debt(interest_expense=60, debt_begin=1000, debt_end=1400, rf=0.04, defaults=D)
    assert kd.value == pytest.approx(0.05)
    assert kd.source == Source.COMPUTED


@pytest.mark.parametrize(("interest", "expected"), [(10, 0.04), (500, 0.12)])
def test_cost_of_debt_clamped_to_rf_band(interest: float, expected: float) -> None:
    kd = cost_of_debt(
        interest_expense=interest, debt_begin=1000, debt_end=1000, rf=0.04, defaults=D
    )
    assert kd.value == pytest.approx(expected)
    assert "clamped" in kd.note


@pytest.mark.parametrize(
    ("interest", "begin", "end"), [(None, 100, 100), (5, 0, 0), (5, None, None), (0, 100, 100)]
)
def test_cost_of_debt_fallback(
    interest: float | None, begin: float | None, end: float | None
) -> None:
    kd = cost_of_debt(
        interest_expense=interest, debt_begin=begin, debt_end=end, rf=0.04, defaults=D
    )
    assert kd.value == pytest.approx(0.06)
    assert kd.source == Source.DEFAULT


def test_cost_of_debt_with_one_debt_value() -> None:
    kd = cost_of_debt(interest_expense=50, debt_begin=None, debt_end=1000, rf=0.04, defaults=D)
    assert kd.value == pytest.approx(0.05)


# Tax rate


def test_tax_rate_is_three_year_average_of_ratios() -> None:
    t = tax_rate(pretax=[999, 100, 200, 400], income_tax=[999, 20, 40, 100], defaults=D)
    assert t.value == pytest.approx((0.20 + 0.20 + 0.25) / 3)
    assert t.source == Source.COMPUTED


@pytest.mark.parametrize(("tax", "expected"), [(5, 0.10), (50, 0.30)])
def test_tax_rate_clamped(tax: float, expected: float) -> None:
    t = tax_rate(pretax=[100, 100, 100], income_tax=[tax, tax, tax], defaults=D)
    assert t.value == pytest.approx(expected)


@pytest.mark.parametrize("pretax", [[100, -5, 100], []])
def test_tax_rate_fallback(pretax: list[float]) -> None:
    t = tax_rate(pretax=pretax, income_tax=[20] * len(pretax), defaults=D)
    assert (t.value, t.source) == (0.21, Source.DEFAULT)


# Growth


def test_revenue_cagr() -> None:
    assert revenue_cagr([100, 110, 121], 2) == pytest.approx(0.10)


@pytest.mark.parametrize(("values", "years"), [([100, 110], 2), ([0, 100, 110], 2), ([100, -1], 1)])
def test_revenue_cagr_none_when_not_computable(values: list[float], years: int) -> None:
    assert revenue_cagr(values, years) is None


def test_starting_growth_prefers_five_years() -> None:
    g = starting_growth([100, 999, 999, 999, 999, 100 * 1.08**5], D)
    assert g is not None
    assert g.value == pytest.approx(0.08)
    assert "5-year" in g.note


def test_starting_growth_falls_back_to_three_years() -> None:
    g = starting_growth([100, 999, 999, 100 * 1.05**3], D)
    assert g is not None
    assert g.value == pytest.approx(0.05)
    assert "3-year" in g.note


def test_starting_growth_none_with_short_history() -> None:
    assert starting_growth([100, 110, 120], D) is None


@pytest.mark.parametrize(("end", "expected"), [(100 * 2.0**3, 0.25), (100 * 0.5**3, -0.10)])
def test_starting_growth_clamped(end: float, expected: float) -> None:
    g = starting_growth([100, 1, 1, end], D)
    assert g is not None
    assert g.value == pytest.approx(expected)


# FCFF margin


def test_fcff_margin() -> None:
    m = fcff_margin(
        cfo=[999, 200, 220, 240],
        capex=[999, 50, 50, 50],
        sbc=[999, 10, 10, 10],
        interest_expense=[999, 20, 20, 20],
        revenue=[999, 1000, 1100, 1200],
        tax_rate=0.25,
    )
    assert m is not None
    expected = (200 + 220 + 240 - 150 - 30 + 60 * 0.75) / 3300
    assert m.value == pytest.approx(expected)


def test_fcff_margin_treats_missing_interest_as_zero() -> None:
    m = fcff_margin(
        cfo=[100, 100, 100],
        capex=[0, 0, 0],
        sbc=[0, 0, 0],
        interest_expense=None,
        revenue=[1000, 1000, 1000],
        tax_rate=0.21,
    )
    assert m is not None
    assert m.value == pytest.approx(0.10)


@pytest.mark.parametrize("revenue", [[1000, 1000], [0, 0, 0]])
def test_fcff_margin_none(revenue: list[float]) -> None:
    n = len(revenue)
    assert fcff_margin([1] * n, [0] * n, [0] * n, [0] * n, revenue, 0.21) is None


# DDM and justified P/B inputs


@pytest.mark.parametrize(
    ("dps", "expected"),
    [
        ([1.0, 0, 0, 0, 0, 1.05**5], 0.05),
        ([1.0, 0, 0, 0, 0, 2.0], 0.10),
        ([1.0, 0, 0, 0, 0, 0.9], 0.0),
    ],
)
def test_dividend_growth_five_year_cagr_clamped(dps: list[float], expected: float) -> None:
    g = dividend_growth(dps, D)
    assert g is not None
    assert g.value == pytest.approx(expected)


def test_dividend_growth_none_with_short_history() -> None:
    assert dividend_growth([1.0, 1.1, 1.2], D) is None


def test_roe_average_uses_average_equity() -> None:
    roe = roe_average(net_income=[0, 10, 12, 15], equity=[90, 110, 130, 170])
    assert roe is not None
    assert roe.value == pytest.approx((10 / 100 + 12 / 120 + 15 / 150) / 3)


def test_roe_average_uses_at_most_five_years() -> None:
    ni = [0, 1000, 10, 10, 10, 10, 10]
    eq = [100] * 7
    roe = roe_average(net_income=ni, equity=eq)
    assert roe is not None
    assert roe.value == pytest.approx(0.10)


@pytest.mark.parametrize(
    ("ni", "eq"), [([0, 10, 12], [100, 100, 100]), ([0, 10, 10, 10], [100, -300, 100, 100])]
)
def test_roe_average_none(ni: list[float], eq: list[float]) -> None:
    assert roe_average(net_income=ni, equity=eq) is None


def test_payout_average() -> None:
    p = payout_average(dps=[9, 1.0, 1.0, 2.0], eps=[9, 2.0, 4.0, 4.0])
    assert p is not None
    assert p.value == pytest.approx((0.5 + 0.25 + 0.5) / 3)


@pytest.mark.parametrize("eps", [[2.0, -1.0, 2.0], [2.0, 2.0]])
def test_payout_average_none(eps: list[float]) -> None:
    assert payout_average(dps=[1.0] * len(eps), eps=eps) is None


def test_sustainable_growth_capped_at_terminal() -> None:
    assert sustainable_growth(roe=0.12, payout=0.5, g_terminal=0.025) == 0.025
    assert sustainable_growth(roe=0.10, payout=0.9, g_terminal=0.025) == pytest.approx(0.01)


# Guards


def test_check_spread_tolerates_float_noise() -> None:
    check_spread(0.03, 0.02, "WACC", "terminal growth", 0.01)


def test_check_spread_raises() -> None:
    with pytest.raises(InvalidAssumptions, match=r"WACC - terminal growth is 0\.0090"):
        check_spread(0.029, 0.02, "WACC", "terminal growth", 0.01)


def test_terminal_growth_above_rf_rejected() -> None:
    with pytest.raises(InvalidAssumptions, match="risk-free"):
        make_assumptions(rf=av(0.02), g_terminal=av(0.025))
