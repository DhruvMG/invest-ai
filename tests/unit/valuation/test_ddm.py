import pytest

from invest_ai.valuation.ddm import ddm_method, ddm_value
from invest_ai.valuation.types import InvalidAssumptions

from .helpers import av, make_assumptions, make_company


def test_ddm_value_rejects_thin_spread() -> None:
    with pytest.raises(InvalidAssumptions, match="cost of equity"):
        ddm_value(d0=2.0, gs=0.05, gl=0.03, r=0.035)


def test_ddm_method_range() -> None:
    # gL = min(0.12 x (1 - 0.5), 0.025) = 0.025; r = Ke = 0.10.
    result = ddm_method(make_company(), make_assumptions())

    assert result.method == "ddm"
    assert result.status == "ok"
    assert result.base == pytest.approx(ddm_value(d0=2.0, gs=0.06, gl=0.025, r=0.10).value)
    assert result.low == pytest.approx(ddm_value(d0=2.0, gs=0.06, gl=0.020, r=0.11).value)
    # High: gL + 0.005 is capped at gT = 0.025.
    assert result.high == pytest.approx(ddm_value(d0=2.0, gs=0.06, gl=0.025, r=0.09).value)
    assert result.details["long_term_growth"] == pytest.approx(0.025)


def test_ddm_method_skips_broken_high_case() -> None:
    # Base r 0.04 - gL 0.025 = 0.015; high r 0.03 - gL 0.025 = 0.005.
    result = ddm_method(make_company(), make_assumptions(cost_of_equity=av(0.04)))

    assert result.status == "ok"
    assert result.high is None
    assert result.low is not None
    assert any(w.startswith("high case skipped") for w in result.warnings)


def test_ddm_method_not_applicable_when_base_invalid() -> None:
    result = ddm_method(make_company(), make_assumptions(cost_of_equity=av(0.03)))
    assert result.status == "not_applicable"
    assert result.reason is not None and "cost of equity" in result.reason


@pytest.mark.parametrize(
    ("company_kw", "assumption_kw", "reason"),
    [
        ({"dps_latest_fy": None}, {}, "no dividend per share for the latest fiscal year"),
        ({"dps_latest_fy": 0.0}, {}, "no dividend per share for the latest fiscal year"),
        ({}, {"dividend_growth": None}, "5-year dividend growth is not available"),
        ({}, {"roe": None}, "average ROE is not available"),
        ({}, {"payout": None}, "average payout ratio is not available"),
    ],
)
def test_ddm_method_missing_inputs(
    company_kw: dict[str, object], assumption_kw: dict[str, object], reason: str
) -> None:
    result = ddm_method(make_company(**company_kw), make_assumptions(**assumption_kw))
    assert result.status == "not_applicable"
    assert result.reason == reason
