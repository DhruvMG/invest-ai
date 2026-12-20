import pytest

from invest_ai.valuation.dcf import dcf_value, growth_path
from invest_ai.valuation.reverse_dcf import implied_growth, reverse_dcf_method
from invest_ai.valuation.types import Source

from .helpers import av, make_assumptions, make_company

BASE = {
    "revenue0": 1000.0,
    "g_terminal": 0.025,
    "margin": 0.15,
    "wacc": 0.09,
    "net_debt": 200.0,
    "shares": 100.0,
}


def test_implied_cagr_matches_growth_path() -> None:
    result = implied_growth(price=30.21, **BASE)
    assert result.status == "ok"
    assert result.implied_g1 is not None

    growth = 1.0
    for g in growth_path(result.implied_g1, 0.025, 10):
        growth *= 1 + g
    assert result.implied_cagr_10y == pytest.approx(growth**0.1 - 1)


def test_price_above_bracket() -> None:
    result = implied_growth(price=10_000.0, **BASE)
    assert result.status == "not_applicable"
    assert result.implied_g1 is None
    assert result.reason == "implied growth above 60%"


def test_price_below_bracket() -> None:
    result = implied_growth(price=0.01, **BASE)
    assert result.status == "not_applicable"
    assert result.reason == "implied growth below -20%"


def test_pre_profit_fades_margin_to_target() -> None:
    inputs = {**BASE, "margin": -0.05}
    target_price = dcf_value(g1=0.30, target_margin=0.10, **inputs).value_per_share

    result = implied_growth(price=target_price, target_margin=0.10, **inputs)

    assert result.implied_g1 == pytest.approx(0.30, abs=1e-6)
    assert result.target_margin == 0.10


def test_non_positive_margin_without_target_not_applicable() -> None:
    result = implied_growth(price=30.0, **{**BASE, "margin": -0.05})
    assert result.status == "not_applicable"
    assert result.reason is not None and "target margin" in result.reason


# Method


def test_reverse_dcf_method_reports_historical_cagr() -> None:
    result = reverse_dcf_method(make_company(price=30.21), make_assumptions(), pre_profit=False)

    assert result.implied_g1 == pytest.approx(0.10, abs=0.0005)
    assert result.historical_cagr_5y == 0.074
    assert result.target_margin is None


def test_reverse_dcf_method_pre_profit_uses_default_target() -> None:
    result = reverse_dcf_method(
        make_company(), make_assumptions(fcff_margin=av(-0.05)), pre_profit=True
    )
    assert result.target_margin == 0.10
    assert result.target_margin_source == Source.DEFAULT


def test_reverse_dcf_method_pre_profit_uses_peer_target() -> None:
    result = reverse_dcf_method(
        make_company(),
        make_assumptions(fcff_margin=av(-0.05), target_margin=av(0.18, Source.COMPUTED)),
        pre_profit=True,
    )
    assert result.target_margin == 0.18
    assert result.target_margin_source == Source.COMPUTED


def test_reverse_dcf_method_missing_inputs() -> None:
    result = reverse_dcf_method(make_company(revenue_latest_fy=None), make_assumptions(), False)
    assert result.status == "not_applicable"
    assert result.reason is not None and "revenue" in result.reason


def test_reverse_dcf_method_invalid_spread() -> None:
    result = reverse_dcf_method(make_company(), make_assumptions(wacc=av(0.03)), False)
    assert result.status == "not_applicable"
    assert result.reason is not None and "WACC" in result.reason
