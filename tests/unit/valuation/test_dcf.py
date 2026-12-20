import pytest

from invest_ai.valuation.assumptions import ValuationDefaults
from invest_ai.valuation.dcf import dcf_method, dcf_value, growth_path, sensitivity_table
from invest_ai.valuation.types import InvalidAssumptions

from .helpers import av, make_assumptions, make_company

D = ValuationDefaults()
V2 = {
    "revenue0": 1000.0,
    "g1": 0.10,
    "g_terminal": 0.025,
    "margin": 0.15,
    "wacc": 0.09,
    "net_debt": 200.0,
    "shares": 100.0,
}


def test_growth_path_fades_linearly() -> None:
    path = growth_path(0.10, 0.025, 10)
    assert len(path) == 10
    assert path[0] == pytest.approx(0.10)
    assert path[-1] == pytest.approx(0.025)
    assert path[1] - path[0] == pytest.approx((0.025 - 0.10) / 9)


def test_dcf_year_table() -> None:
    result = dcf_value(**V2)
    first = result.years[0]

    assert len(result.years) == 10
    assert (first.year, first.growth, first.revenue, first.margin) == (1, 0.10, 1100.0, 0.15)
    assert first.fcff == pytest.approx(165.0)
    assert first.pv == pytest.approx(165.0 / 1.09)
    assert sum(y.pv for y in result.years) == pytest.approx(result.pv_explicit)


def test_dcf_margin_fade() -> None:
    result = dcf_value(**{**V2, "margin": -0.05}, target_margin=0.10)
    assert result.years[0].margin == pytest.approx(-0.05)
    assert result.years[-1].margin == pytest.approx(0.10)


@pytest.mark.parametrize("shares", [0.0, -1.0])
def test_dcf_rejects_non_positive_shares(shares: float) -> None:
    with pytest.raises(InvalidAssumptions, match="shares"):
        dcf_value(**{**V2, "shares": shares})


def test_dcf_rejects_short_horizon() -> None:
    with pytest.raises(InvalidAssumptions, match="horizon"):
        dcf_value(**V2, horizon=1)


# Method


def test_dcf_method_low_base_high() -> None:
    result = dcf_method(make_company(), make_assumptions())

    assert result.method == "dcf"
    assert result.status == "ok"
    assert result.base == pytest.approx(dcf_value(**V2).value_per_share)
    assert result.low is not None and result.high is not None
    assert result.low < result.base < result.high
    assert result.warnings == ()
    assert set(result.details) == {"base", "scenarios", "sensitivity"}


def test_dcf_method_warns_on_large_terminal_share() -> None:
    result = dcf_method(make_company(), make_assumptions(wacc=av(0.05)))
    share = dcf_value(**{**V2, "wacc": 0.05}).terminal_value_share

    assert share > 0.75
    assert f"terminal value is {share:.0%} of EV" in result.warnings


def test_dcf_method_skips_broken_bull_scenario() -> None:
    # Bull case: WACC 0.035, terminal growth 0.03 -> spread 0.005.
    result = dcf_method(make_company(), make_assumptions(wacc=av(0.045)))

    assert result.status == "ok"
    assert result.base is not None
    assert result.high is None
    assert result.low is not None
    assert any(w.startswith("bull scenario skipped") for w in result.warnings)


def test_dcf_method_not_applicable_when_base_invalid() -> None:
    result = dcf_method(make_company(), make_assumptions(wacc=av(0.03), rf=av(0.04)))
    assert result.status == "not_applicable"
    assert result.reason is not None and "WACC" in result.reason


@pytest.mark.parametrize(
    ("company_kw", "assumption_kw", "missing"),
    [
        ({"revenue_latest_fy": None}, {}, "revenue"),
        ({}, {"starting_growth": None}, "starting growth"),
        ({}, {"fcff_margin": None}, "FCFF margin"),
    ],
)
def test_dcf_method_missing_inputs(
    company_kw: dict[str, object], assumption_kw: dict[str, object], missing: str
) -> None:
    result = dcf_method(make_company(**company_kw), make_assumptions(**assumption_kw))
    assert result.status == "not_applicable"
    assert result.reason is not None and missing in result.reason


# Sensitivity


def test_sensitivity_table_base_cell_matches_dcf() -> None:
    table = sensitivity_table(**V2, rf=0.04, defaults=D)

    assert table.wacc == pytest.approx((0.08, 0.085, 0.09, 0.095, 0.10))
    assert table.g_terminal == pytest.approx((0.015, 0.02, 0.025, 0.03, 0.035))
    assert (table.base_row, table.base_col) == (2, 2)
    assert table.values[2][2] == pytest.approx(dcf_value(**V2).value_per_share)
    assert all(v is not None for row in table.values for v in row)


def test_sensitivity_table_nulls_thin_spreads() -> None:
    table = sensitivity_table(**{**V2, "wacc": 0.04}, rf=0.04, defaults=D)

    # Row WACC 0.03: only gT 0.015 and 0.02 keep a spread of at least 0.01.
    first_row = table.values[0]
    assert first_row[0] is not None and first_row[1] is not None
    assert first_row[2:] == (None, None, None)


def test_sensitivity_table_base_col_missing_when_gt_not_on_grid() -> None:
    table = sensitivity_table(**{**V2, "g_terminal": 0.022}, rf=0.04, defaults=D)
    assert table.base_col is None
