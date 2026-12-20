import pytest

from invest_ai.valuation.assumptions import ValuationDefaults
from invest_ai.valuation.types import InvalidAssumptions, Source
from invest_ai.valuation.wacc import (
    cost_of_equity,
    estimate_beta,
    raw_beta,
    simple_returns,
    wacc,
)

DEFAULTS = ValuationDefaults()


def market(n: int) -> list[float]:
    """Deterministic, non-constant monthly market returns."""
    return [0.01 * ((i * 7) % 11 - 5) for i in range(n)]


def test_simple_returns() -> None:
    assert simple_returns([100.0, 110.0, 99.0]) == pytest.approx([0.10, -0.10])


def test_raw_beta_is_cov_over_var() -> None:
    m = market(40)
    assert raw_beta([2 * r for r in m], m) == pytest.approx(2.0)


def test_estimate_beta_applies_blume() -> None:
    m = market(40)
    est = estimate_beta([1.5 * r for r in m], m, DEFAULTS)

    assert est.raw == pytest.approx(1.5)
    assert est.adjusted.value == pytest.approx(0.67 * 1.5 + 0.33)
    assert est.adjusted.source == Source.COMPUTED
    assert est.flags == ()


@pytest.mark.parametrize(("scale", "expected"), [(4.0, 2.5), (0.1, 0.5)])
def test_estimate_beta_clamps(scale: float, expected: float) -> None:
    m = market(40)
    est = estimate_beta([scale * r for r in m], m, DEFAULTS)
    assert est.adjusted.value == pytest.approx(expected)
    assert "clamped" in est.adjusted.note


def test_estimate_beta_uses_last_60_returns() -> None:
    m = market(80)
    asset = [-r for r in m[:20]] + [2 * r for r in m[20:]]
    assert estimate_beta(asset, m, DEFAULTS).raw == pytest.approx(2.0)


def test_estimate_beta_short_history_defaults_to_one() -> None:
    m = market(35)
    est = estimate_beta(m, m, DEFAULTS)

    assert est.raw is None
    assert est.adjusted.value == 1.0
    assert est.adjusted.source == Source.DEFAULT
    assert est.flags == ("beta set to 1.0: only 35 monthly returns, need 36",)


def test_estimate_beta_rejects_mismatched_series() -> None:
    with pytest.raises(ValueError, match="same length"):
        estimate_beta([0.01] * 40, [0.01] * 39, DEFAULTS)


def test_cost_of_equity() -> None:
    assert cost_of_equity(rf=0.04, beta=1.2, erp=0.05) == pytest.approx(0.10)


def test_wacc_rejects_zero_capital() -> None:
    with pytest.raises(InvalidAssumptions):
        wacc(equity_value=0, debt=0, cost_of_equity=0.1, cost_of_debt=0.05, tax_rate=0.21)
