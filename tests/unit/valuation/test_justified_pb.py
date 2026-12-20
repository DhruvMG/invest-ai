import pytest

from invest_ai.valuation.justified_pb import (
    justified_pb_method,
    justified_pb_ratio,
    justified_pb_value,
)
from invest_ai.valuation.types import InvalidAssumptions

from .helpers import av, make_assumptions, make_company


def test_bank_below_cost_of_equity_trades_below_book() -> None:
    assert justified_pb_ratio(roe=0.08, g=0.025, ke=0.10) < 1


def test_ratio_rejects_thin_spread() -> None:
    with pytest.raises(InvalidAssumptions, match="cost of equity"):
        justified_pb_ratio(roe=0.12, g=0.025, ke=0.03)


def test_method_recomputes_growth_with_roe() -> None:
    # payout 0.9: g = ROE x 0.1, below gT, so it moves with ROE.
    result = justified_pb_method(make_company(), make_assumptions(payout=av(0.9)))

    assert result.method == "justified_pb"
    assert result.status == "ok"
    assert result.base == pytest.approx(justified_pb_value(roe=0.12, g=0.012, ke=0.10, bvps=50))
    assert result.low == pytest.approx(justified_pb_value(roe=0.10, g=0.010, ke=0.11, bvps=50))
    assert result.high == pytest.approx(justified_pb_value(roe=0.14, g=0.014, ke=0.09, bvps=50))
    assert result.details["growth"] == pytest.approx(0.012)


def test_method_skips_broken_high_case() -> None:
    # Base Ke 0.04 - g 0.025 = 0.015; high Ke 0.03 - g 0.025 = 0.005.
    result = justified_pb_method(make_company(), make_assumptions(cost_of_equity=av(0.04)))

    assert result.status == "ok"
    assert result.high is None
    assert any(w.startswith("high case skipped") for w in result.warnings)


def test_method_not_applicable_when_base_invalid() -> None:
    result = justified_pb_method(make_company(), make_assumptions(cost_of_equity=av(0.03)))
    assert result.status == "not_applicable"


@pytest.mark.parametrize(
    ("company_kw", "assumption_kw", "reason"),
    [
        ({"book_value_per_share": -1.0}, {}, "negative book value, often from large buybacks"),
        ({"book_value_per_share": None}, {}, "book value per share is not available"),
        ({}, {"roe": None}, "average ROE is not available"),
        ({}, {"payout": None}, "average payout ratio is not available"),
    ],
)
def test_method_missing_inputs(
    company_kw: dict[str, object], assumption_kw: dict[str, object], reason: str
) -> None:
    result = justified_pb_method(make_company(**company_kw), make_assumptions(**assumption_kw))
    assert result.status == "not_applicable"
    assert result.reason == reason
