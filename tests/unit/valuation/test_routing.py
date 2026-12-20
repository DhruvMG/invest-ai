"""Routing: company type from SIC, then data-quality checks. One test per rule."""

from dataclasses import replace
from typing import Any

import pytest

from invest_ai.valuation.company_types import (
    ALLOWED_METHODS,
    SIC_CODES,
    CompanyType,
    company_type,
)
from invest_ai.valuation.dcf import dcf_method
from invest_ai.valuation.multiples import Multiple, PeerMultiple, multiple_method
from invest_ai.valuation.routing import RoutingInputs, route
from invest_ai.valuation.types import MethodName as M

from .helpers import av, make_assumptions, make_company

# A healthy, dividend-paying company: every check passes.
HEALTHY = RoutingInputs(
    sic=3571,
    years_of_history=10,
    fcf_last_3y=(100.0, 110.0, 120.0),
    net_income_ttm=150.0,
    ebitda_ttm=300.0,
    equity_latest=1000.0,
    dps_last_5y=(1.0, 1.1, 1.2, 1.3, 1.4),
    payout_3y_avg=0.50,
)


def inputs(**overrides: Any) -> RoutingInputs:
    return replace(HEALTHY, **overrides)


# --- Stage 1: company type ------------------------------------------------------


@pytest.mark.parametrize(
    ("sic", "expected"),
    [
        (6022, CompanyType.BANK),
        (6036, CompanyType.BANK),
        (6311, CompanyType.INSURER),
        (6798, CompanyType.REIT),
        (6770, CompanyType.SHELL),
        (4911, CompanyType.UTILITY),
        (3571, CompanyType.GENERAL),
        (None, CompanyType.GENERAL),
    ],
)
def test_company_type_from_sic(sic: int | None, expected: CompanyType) -> None:
    assert company_type(sic) is expected


def test_sic_lists_do_not_overlap() -> None:
    seen: set[int] = set()
    for codes in SIC_CODES.values():
        assert not (seen & codes)
        seen |= codes


def test_every_type_has_allowed_methods_entry() -> None:
    assert set(ALLOWED_METHODS) == set(CompanyType)


def test_general_company_methods() -> None:
    decision = route(HEALTHY)

    assert decision.company_type is CompanyType.GENERAL
    assert decision.methods == (M.DCF, M.REVERSE_DCF, M.PEER_PE, M.PEER_EV_EBITDA, M.DDM)
    assert decision.skipped == {
        M.PEER_EV_SALES: "used only when FCF or EBITDA is negative",
        M.PEER_PB: "not used for general companies",
        M.JUSTIFIED_PB: "not used for general companies",
    }
    assert decision.flags == ()
    assert decision.pre_profit is False


def test_bank_gets_book_value_methods_and_no_dcf() -> None:
    decision = route(inputs(sic=6022))

    assert decision.company_type is CompanyType.BANK
    assert decision.methods == (M.PEER_PE, M.PEER_PB, M.DDM, M.JUSTIFIED_PB)
    assert M.DCF not in decision.methods
    assert decision.skipped[M.DCF] == "not used for banks"
    assert decision.skipped[M.REVERSE_DCF] == "not used for banks"
    assert decision.skipped[M.PEER_EV_EBITDA] == "not used for banks"
    assert decision.skipped[M.PEER_EV_SALES] == "not used for banks"


def test_insurer_gets_same_methods_as_bank() -> None:
    decision = route(inputs(sic=6311))

    assert decision.company_type is CompanyType.INSURER
    assert decision.methods == (M.PEER_PE, M.PEER_PB, M.DDM, M.JUSTIFIED_PB)
    assert decision.skipped[M.DCF] == "not used for insurers"


def test_utility_methods() -> None:
    decision = route(inputs(sic=4911))

    assert decision.company_type is CompanyType.UTILITY
    assert decision.methods == (M.DCF, M.REVERSE_DCF, M.PEER_PE, M.PEER_EV_EBITDA, M.DDM)
    assert decision.skipped[M.PEER_PB] == "not used for utilities"


def test_reit_gets_no_methods() -> None:
    decision = route(inputs(sic=6798))
    reason = "REITs are valued on FFO, which isn't in XBRL; out of scope for v1."

    assert decision.company_type is CompanyType.REIT
    assert decision.methods == ()
    assert set(decision.skipped) == set(M)
    assert set(decision.skipped.values()) == {reason}


def test_shell_gets_no_methods() -> None:
    decision = route(inputs(sic=6770))
    reason = "Blank-check company; no operating business to value."

    assert decision.company_type is CompanyType.SHELL
    assert decision.methods == ()
    assert set(decision.skipped) == set(M)
    assert set(decision.skipped.values()) == {reason}


def test_every_method_is_either_run_or_skipped() -> None:
    for sic in (6022, 6798, 4911, 3571):
        decision = route(inputs(sic=sic))
        assert set(decision.methods) | set(decision.skipped) == set(M)
        assert not set(decision.methods) & set(decision.skipped)


# --- Stage 2: data-quality checks -----------------------------------------------


def test_limited_history_leaves_multiples_only() -> None:
    decision = route(inputs(years_of_history=2, fcf_last_3y=(100.0, 110.0)))
    reason = "limited history: 2 fiscal years of revenue and cash-flow data, need at least 3"

    assert decision.methods == (M.PEER_PE, M.PEER_EV_EBITDA)
    for method in (M.DCF, M.REVERSE_DCF, M.DDM):
        assert decision.skipped[method] == reason
    assert decision.flags == ("limited history",)


def test_limited_history_bank_skips_justified_pb() -> None:
    decision = route(inputs(sic=6022, years_of_history=1))

    assert decision.methods == (M.PEER_PE, M.PEER_PB)
    assert decision.skipped[M.JUSTIFIED_PB].startswith("limited history: 1 fiscal year ")


def test_negative_fcf_skips_dcf_and_keeps_reverse_dcf() -> None:
    decision = route(inputs(fcf_last_3y=(-50.0, 20.0, -10.0)))

    assert M.DCF not in decision.methods
    assert decision.skipped[M.DCF] == "FCF was negative in 2 of the last 3 fiscal years"
    assert M.REVERSE_DCF in decision.methods
    assert M.PEER_EV_SALES in decision.methods
    assert decision.pre_profit is True
    assert decision.flags == ("pre-profit / speculative",)


def test_one_negative_fcf_year_keeps_dcf() -> None:
    decision = route(inputs(fcf_last_3y=(-50.0, 20.0, 10.0)))

    assert M.DCF in decision.methods
    assert decision.pre_profit is False


def test_negative_fcf_ignored_for_banks() -> None:
    decision = route(inputs(sic=6022, fcf_last_3y=(-1.0, -1.0, -1.0)))

    assert decision.skipped[M.DCF] == "not used for banks"
    assert decision.skipped[M.PEER_EV_SALES] == "not used for banks"
    assert decision.pre_profit is False
    assert decision.flags == ()


def test_limited_history_reason_wins_over_negative_fcf() -> None:
    # Anthropic-style: newly listed and burning cash.
    decision = route(inputs(years_of_history=2, fcf_last_3y=(-10.0, -20.0)))

    assert decision.skipped[M.DCF].startswith("limited history")
    assert decision.skipped[M.REVERSE_DCF].startswith("limited history")
    assert decision.methods == (M.PEER_PE, M.PEER_EV_EBITDA, M.PEER_EV_SALES)
    assert decision.flags == ("limited history", "pre-profit / speculative")


@pytest.mark.parametrize(
    ("net_income", "reason"),
    [
        (0.0, "TTM net income is not positive"),
        (-5.0, "TTM net income is not positive"),
        (None, "TTM net income is not available"),
    ],
)
def test_negative_earnings_skips_pe(net_income: float | None, reason: str) -> None:
    decision = route(inputs(net_income_ttm=net_income))

    assert M.PEER_PE not in decision.methods
    assert decision.skipped[M.PEER_PE] == reason


def test_negative_ebitda_swaps_ev_ebitda_for_ev_sales() -> None:
    decision = route(inputs(ebitda_ttm=-1.0))

    assert decision.skipped[M.PEER_EV_EBITDA] == "TTM EBITDA is not positive"
    assert M.PEER_EV_SALES in decision.methods


def test_missing_ebitda_skips_ev_ebitda_without_ev_sales() -> None:
    decision = route(inputs(ebitda_ttm=None))

    assert decision.skipped[M.PEER_EV_EBITDA] == "TTM EBITDA is not available"
    assert M.PEER_EV_SALES not in decision.methods


def test_negative_equity_skips_pb() -> None:
    decision = route(inputs(sic=6022, equity_latest=-10.0))
    reason = "negative book value, often from large buybacks"

    assert decision.skipped[M.PEER_PB] == reason
    assert decision.skipped[M.JUSTIFIED_PB] == reason
    assert decision.methods == (M.PEER_PE, M.DDM)


def test_missing_equity_skips_pb() -> None:
    decision = route(inputs(sic=6022, equity_latest=None))

    assert decision.skipped[M.PEER_PB] == "latest equity is not available"


def test_dividends_in_only_4_of_5_years_skips_ddm() -> None:
    decision = route(inputs(dps_last_5y=(1.0, 0.0, 1.2, 1.3, 1.4)))

    assert M.DDM not in decision.methods
    assert decision.skipped[M.DDM] == "no dividends paid in 1 of the last 5 fiscal years"


def test_short_dividend_record_counts_missing_years() -> None:
    decision = route(inputs(dps_last_5y=(1.3, None, 1.4)))

    assert decision.skipped[M.DDM] == "no dividends paid in 3 of the last 5 fiscal years"


@pytest.mark.parametrize("payout", [0.25, 1.05])
def test_payout_outside_range_skips_ddm(payout: float) -> None:
    decision = route(inputs(payout_3y_avg=payout))

    assert decision.skipped[M.DDM] == (
        f"3-year payout ratio {payout:.0%} is not between 30% and 100%"
    )


@pytest.mark.parametrize("payout", [0.30, 1.00])
def test_payout_bounds_are_inclusive(payout: float) -> None:
    assert M.DDM in route(inputs(payout_3y_avg=payout)).methods


def test_missing_payout_skips_ddm() -> None:
    decision = route(inputs(payout_3y_avg=None))

    assert decision.skipped[M.DDM] == "3-year payout ratio is not available"


# --- Checks that run after routing, inside the methods --------------------------


def test_three_valid_peers_gives_insufficient_peers() -> None:
    peers = [PeerMultiple(f"P{i}", v) for i, v in enumerate((10.0, 12.0, 15.0))]
    result = multiple_method(Multiple.PE, peers, make_company())

    assert result.method == M.PEER_PE
    assert result.status == "not_applicable"
    assert result.reason == "insufficient peers: 3 with a valid P/E, need at least 4"


def test_large_terminal_share_keeps_dcf_with_warning() -> None:
    result = dcf_method(make_company(), make_assumptions(wacc=av(0.05)))

    assert result.method == M.DCF
    assert result.status == "ok"
    assert any(w.startswith("terminal value is ") for w in result.warnings)
