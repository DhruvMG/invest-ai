import pytest

from invest_ai.valuation.assumptions import ValuationDefaults
from invest_ai.valuation.scenarios import dcf_scenarios, sensitivity_axes

D = ValuationDefaults()


def test_dcf_scenarios_move_together() -> None:
    bear, base, bull = dcf_scenarios(
        g1=0.10, margin=0.15, wacc=0.09, g_terminal=0.025, rf=0.04, defaults=D
    )

    assert (bear.name, base.name, bull.name) == ("bear", "base", "bull")
    assert (bear.g1, bear.margin, bear.wacc, bear.g_terminal) == pytest.approx(
        (0.05, 0.1275, 0.10, 0.020)
    )
    assert (base.g1, base.margin, base.wacc, base.g_terminal) == (0.10, 0.15, 0.09, 0.025)
    assert (bull.g1, bull.margin, bull.wacc, bull.g_terminal) == pytest.approx(
        (0.15, 0.1725, 0.08, 0.030)
    )


def test_dcf_scenarios_floor_and_caps() -> None:
    bear, _, _ = dcf_scenarios(
        g1=-0.08, margin=0.1, wacc=0.09, g_terminal=0.025, rf=0.04, defaults=D
    )
    _, _, bull = dcf_scenarios(
        g1=0.28, margin=0.1, wacc=0.09, g_terminal=0.025, rf=0.027, defaults=D
    )

    assert bear.g1 == pytest.approx(-0.10)
    assert bull.g1 == pytest.approx(0.30)
    assert bull.g_terminal == pytest.approx(0.027)


def test_sensitivity_axes() -> None:
    waccs, gts = sensitivity_axes(wacc=0.09, rf=0.04, defaults=D)
    assert waccs == pytest.approx([0.08, 0.085, 0.09, 0.095, 0.10])
    assert gts == pytest.approx([0.015, 0.020, 0.025, 0.030, 0.035])


def test_sensitivity_axes_drop_growth_above_rf() -> None:
    _, gts = sensitivity_axes(wacc=0.09, rf=0.028, defaults=D)
    assert gts == pytest.approx([0.015, 0.020, 0.025])
