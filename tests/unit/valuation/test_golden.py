"""Golden valuation tests V1-V9 from SPEC.md. The expected values are fixed."""

import pytest

from invest_ai.valuation.dcf import dcf_value
from invest_ai.valuation.ddm import ddm_value
from invest_ai.valuation.justified_pb import justified_pb_value
from invest_ai.valuation.multiples import Multiple, PeerMultiple, implied_price, multiple_method
from invest_ai.valuation.reverse_dcf import implied_growth
from invest_ai.valuation.types import InvalidAssumptions
from invest_ai.valuation.wacc import wacc

from .helpers import make_company

V2_INPUTS = {
    "revenue0": 1000.0,
    "g1": 0.10,
    "g_terminal": 0.025,
    "margin": 0.15,
    "wacc": 0.09,
    "net_debt": 200.0,
    "shares": 100.0,
}


def test_v1_wacc() -> None:
    result = wacc(equity_value=800, debt=200, cost_of_equity=0.10, cost_of_debt=0.05, tax_rate=0.21)
    assert round(result, 4) == 0.0879


def test_v2_dcf() -> None:
    result = dcf_value(**V2_INPUTS)

    assert round(result.pv_explicit, 2) == 1394.01
    assert round(result.pv_terminal, 2) == 1827.36
    assert round(result.enterprise_value, 2) == 3221.37
    assert round(result.value_per_share, 2) == 30.21
    assert round(result.terminal_value_share, 4) == 0.5673


def _reverse(price: float) -> float | None:
    inputs = {k: v for k, v in V2_INPUTS.items() if k != "g1"}
    return implied_growth(price=price, **inputs).implied_g1


def test_v3_reverse_dcf_at_dcf_value() -> None:
    implied = _reverse(30.21)
    assert implied is not None
    assert implied == pytest.approx(0.1000, abs=0.0005)


def test_v4_reverse_dcf_below_dcf_value() -> None:
    implied = _reverse(30.00)
    assert implied is not None
    assert implied == pytest.approx(0.0984, abs=0.0005)


def test_v5_peer_pe_drops_outlier() -> None:
    peers = [PeerMultiple(f"P{i}", v) for i, v in enumerate([10, 12, 15, 18, 20, 60])]

    result = multiple_method(Multiple.PE, peers, make_company(eps_ttm=5.00))

    assert result.status == "ok"
    assert result.details["dropped_outliers"] == ["P5"]
    assert (round(result.low or 0, 2), round(result.base or 0, 2), round(result.high or 0, 2)) == (
        60.00,
        75.00,
        90.00,
    )


def test_v6_peer_ev_ebitda() -> None:
    company = make_company(ebitda_ttm=500.0, net_debt=1000.0, diluted_shares=200.0)
    assert round(implied_price(Multiple.EV_EBITDA, 10.0, company), 2) == 20.00


def test_v7_ddm_two_stage() -> None:
    result = ddm_value(d0=2.00, gs=0.06, gl=0.03, r=0.08)

    assert round(result.stage1_pv, 2) == 9.46
    assert round(result.terminal_pv, 2) == 37.52
    assert round(result.value, 2) == 46.98


def test_v8_justified_pb() -> None:
    assert round(justified_pb_value(roe=0.12, g=0.025, ke=0.10, bvps=50), 2) == 63.33


def test_v9_dcf_guard() -> None:
    with pytest.raises(InvalidAssumptions):
        dcf_value(**{**V2_INPUTS, "wacc": 0.03, "g_terminal": 0.025})
