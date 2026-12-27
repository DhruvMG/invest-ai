"""Valuation engine: assumptions with sources, routing, methods, result JSON.

Runs offline on the recorded companyfacts for the 5 demo companies, with
made-up market data (price, beta, risk-free rate).
"""

import json
from dataclasses import replace
from datetime import date
from functools import cache
from pathlib import Path

import pytest

from invest_ai.financials.normalized import (
    LineItem,
    NormalizedFinancials,
    TtmValue,
)
from invest_ai.financials.xbrl_mapping import normalize
from invest_ai.valuation.company_types import CompanyType
from invest_ai.valuation.engine import (
    DISPERSION_NOTE,
    NO_PEERS_REASON,
    MarketInputs,
    Overrides,
    PeerData,
    ValuationInputs,
    ValuationRun,
    dispersion_note,
    reverse_dcf_sentence,
    run_valuation,
)
from invest_ai.valuation.reverse_dcf import ReverseDcfResult
from invest_ai.valuation.types import InvalidAssumptions, MethodName, MethodResult, Source

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "sec"
M = MethodName
SICS = {"AAPL": 3571, "KO": 2080, "JPM": 6021, "NVDA": 3674, "ANT": 7372}
PRICES = {"AAPL": 250.0, "KO": 70.0, "JPM": 300.0, "NVDA": 180.0, "ANT": 120.0}


@cache
def financials(ticker: str) -> NormalizedFinancials:
    path = FIXTURES / f"companyfacts_{ticker}.json"
    return normalize(json.loads(path.read_text(encoding="utf-8")))


def market(ticker: str, **overrides: object) -> MarketInputs:
    base = MarketInputs(
        price=PRICES[ticker],
        price_date=date(2026, 12, 24),
        shares_outstanding=None,
        beta=1.1,
        beta_note="Blume-adjusted beta from 60 monthly returns vs SPY",
        rf=0.045,
        rf_date=date(2026, 12, 22),
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


def inputs(ticker: str, **overrides: object) -> ValuationInputs:
    base = ValuationInputs(
        ticker=ticker,
        sic=SICS[ticker],
        financials=financials(ticker),
        market=market(ticker),
        valuation_date=date(2026, 12, 25),
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


def method(run: ValuationRun, name: MethodName) -> MethodResult:
    return next(m for m in run.methods if m.method == name)


def ok_methods(run: ValuationRun) -> set[str]:
    return {m.method for m in run.methods if m.status == "ok"}


# --- the 5 demo companies get the right methods ---------------------------------


def test_apple_general_path() -> None:
    run = run_valuation(inputs("AAPL"))

    assert run.company_type is CompanyType.GENERAL
    assert ok_methods(run) == {M.DCF}
    assert run.reverse_dcf is not None and run.reverse_dcf.status == "ok"
    assert method(run, M.PEER_PE).reason == NO_PEERS_REASON
    assert method(run, M.PEER_EV_EBITDA).reason == NO_PEERS_REASON
    assert (method(run, M.DDM).reason or "").startswith("3-year payout ratio")
    assert method(run, M.JUSTIFIED_PB).reason == "not used for general companies"


def test_apple_interest_add_back_warning() -> None:
    # Apple stopped tagging interest expense after FY2023.
    run = run_valuation(inputs("AAPL"))

    assert any("interest expense not reported" in w for w in run.warnings)
    assert run.assumptions.fcff_margin is not None


def test_coca_cola_runs_dcf_and_ddm_side_by_side() -> None:
    run = run_valuation(inputs("KO"))

    assert ok_methods(run) == {M.DCF, M.DDM}


def test_jpmorgan_bank_path_without_ddm() -> None:
    run = run_valuation(inputs("JPM"))

    assert run.company_type is CompanyType.BANK
    assert ok_methods(run) == {M.JUSTIFIED_PB}
    assert method(run, M.DCF).reason == "not used for banks"
    assert method(run, M.PEER_PB).reason == NO_PEERS_REASON
    reason = method(run, M.DDM).reason or ""
    assert reason.startswith("3-year payout ratio") and "not between 30% and 100%" in reason
    assert run.reverse_dcf is None


def test_nvidia_general_path() -> None:
    run = run_valuation(inputs("NVDA"))

    assert ok_methods(run) == {M.DCF}
    assert run.reverse_dcf is not None and run.reverse_dcf.status == "ok"


def test_anthropic_limited_history_gets_no_methods() -> None:
    run = run_valuation(inputs("ANT", market=market("ANT", shares_outstanding=1.5e9)))

    assert ok_methods(run) == set()
    assert "limited history" in run.flags
    assert method(run, M.DCF).reason == (
        "limited history: 0 fiscal years of revenue and cash-flow data, need at least 3"
    )
    assert run.company.diluted_shares == 1.5e9
    assert run.assumptions_sources["diluted_shares"] == "Yahoo shares outstanding"


def test_no_shares_anywhere_makes_every_method_not_applicable() -> None:
    run = run_valuation(inputs("ANT"))

    assert ok_methods(run) == set()
    assert all(m.reason == "diluted shares are not available" for m in run.methods)


# --- assumptions and their sources ----------------------------------------------


def test_assumptions_record_their_sources() -> None:
    run = run_valuation(inputs("KO"))
    a = run.assumptions

    assert a.rf.source is Source.FRED and a.rf.note == "FRED DGS10 2026-12-22"
    assert a.erp.source is Source.DEFAULT and a.erp.value == 0.05
    assert a.beta.source is Source.COMPUTED and a.beta.value == 1.1
    assert a.cost_of_equity.value == pytest.approx(0.045 + 1.1 * 0.05)
    assert a.g_terminal.source is Source.DEFAULT
    assert a.starting_growth is not None and a.starting_growth.source is Source.COMPUTED


def test_user_overrides() -> None:
    run = run_valuation(inputs("KO", overrides=Overrides(erp=0.055, g_terminal=0.02)))

    assert run.assumptions.erp.source is Source.USER_OVERRIDE
    assert run.assumptions.erp.value == 0.055
    assert run.assumptions.g_terminal.source is Source.USER_OVERRIDE
    assert run.assumptions.g_terminal.value == 0.02


def test_cost_of_equity_override_drives_ddm_and_wacc() -> None:
    base = run_valuation(inputs("KO"))
    # The fixture's computed Ke is 4.5% + 1.1 x 5% = 10%; override it with 12%.
    run = run_valuation(inputs("KO", overrides=Overrides(cost_of_equity=0.12)))
    a = run.assumptions

    assert a.cost_of_equity.value == 0.12
    assert a.cost_of_equity.source is Source.USER_OVERRIDE
    assert a.wacc.value > base.assumptions.wacc.value  # WACC is recomputed from Ke
    ddm, base_ddm = method(run, M.DDM), method(base, M.DDM)
    assert ddm.details["discount_rate"] == 0.12
    assert ddm.base is not None and base_ddm.base is not None and ddm.base < base_ddm.base


def test_cost_of_equity_override_replaces_the_erp_build_up() -> None:
    run = run_valuation(inputs("KO", overrides=Overrides(erp=0.08, cost_of_equity=0.09)))

    assert run.assumptions.cost_of_equity.value == 0.09
    assert "ERP not used" in run.assumptions.cost_of_equity.note


def test_cost_of_equity_must_exceed_terminal_growth() -> None:
    with pytest.raises(InvalidAssumptions, match="cost of equity"):
        run_valuation(inputs("KO", overrides=Overrides(cost_of_equity=0.02)))


def test_growth_and_margin_adjustments() -> None:
    base = run_valuation(inputs("KO")).assumptions
    run = run_valuation(inputs("KO", overrides=Overrides(growth_adj=0.02, margin_mult=1.1)))
    a = run.assumptions

    assert base.starting_growth is not None and base.fcff_margin is not None
    assert a.starting_growth is not None and a.fcff_margin is not None
    assert a.starting_growth.value == pytest.approx(base.starting_growth.value + 0.02)
    assert a.starting_growth.source is Source.USER_OVERRIDE
    assert a.fcff_margin.value == pytest.approx(base.fcff_margin.value * 1.1)
    assert a.fcff_margin.source is Source.USER_OVERRIDE
    adjusted, default = method(run, M.DCF).base, method(run_valuation(inputs("KO")), M.DCF).base
    assert adjusted is not None and default is not None and adjusted > default


def test_growth_adjustment_stays_within_scenario_bounds() -> None:
    run = run_valuation(inputs("KO", overrides=Overrides(growth_adj=0.50)))

    assert run.assumptions.starting_growth is not None
    assert run.assumptions.starting_growth.value == 0.30


def test_zero_adjustments_change_nothing() -> None:
    run = run_valuation(inputs("KO", overrides=Overrides(growth_adj=0.0, margin_mult=1.0)))

    assert run.assumptions.starting_growth is not None
    assert run.assumptions.starting_growth.source is Source.COMPUTED


def test_terminal_growth_above_rf_is_rejected() -> None:
    with pytest.raises(InvalidAssumptions, match="must not exceed the risk-free rate"):
        run_valuation(inputs("KO", overrides=Overrides(g_terminal=0.05)))


def test_short_history_beta_is_a_default() -> None:
    note = "beta set to 1.0: only 0 monthly returns, need 36"
    mkt = market("KO", beta=1.0, beta_note=note, beta_is_default=True)

    run = run_valuation(inputs("KO", market=mkt))

    assert run.assumptions.beta.source is Source.DEFAULT
    assert run.assumptions.beta.note == note


def test_missing_rate_and_beta_fall_back_with_flags() -> None:
    run = run_valuation(inputs("KO", market=market("KO", rf=None, rf_date=None, beta=None)))

    assert run.assumptions.rf.value == 0.042 and run.assumptions.rf.source is Source.DEFAULT
    assert run.assumptions.beta.value == 1.0 and run.assumptions.beta.source is Source.DEFAULT


# --- peers ----------------------------------------------------------------------


def peers_for_apple() -> tuple[PeerData, ...]:
    # Four peers from the fixtures; NVDA appears twice under another ticker.
    return (
        PeerData("KO", financials("KO"), price=PRICES["KO"], shares_outstanding=None),
        PeerData("JPM", financials("JPM"), price=PRICES["JPM"], shares_outstanding=None),
        PeerData("NVDA", financials("NVDA"), price=PRICES["NVDA"], shares_outstanding=None),
        PeerData("NVDX", financials("NVDA"), price=150.0, shares_outstanding=None),
    )


def test_peer_multiples_run_with_four_peers() -> None:
    run = run_valuation(inputs("AAPL", peers=peers_for_apple()))

    pe = method(run, M.PEER_PE)
    assert pe.status == "ok"
    peers = pe.details["peers"]
    assert isinstance(peers, list) and {row["ticker"] for row in peers} == {
        "KO",
        "JPM",
        "NVDA",
        "NVDX",
    }
    # JPM has no EBITDA, so only 3 valid EV/EBITDA values remain.
    ev = method(run, M.PEER_EV_EBITDA)
    assert ev.status == "not_applicable"
    assert ev.reason == "insufficient peers: 3 with a valid EV/EBITDA, need at least 4"


def without(fin: NormalizedFinancials, *items: LineItem) -> NormalizedFinancials:
    return replace(fin, ttm={k: v for k, v in fin.ttm.items() if k not in items})


def test_reported_eps_is_used_when_current() -> None:
    run = run_valuation(inputs("KO"))

    assert run.company.eps_ttm == financials("KO").ttm_value(LineItem.EPS_DILUTED)
    assert run.assumptions_sources["eps_ttm"] == "XBRL diluted EPS"


def test_missing_eps_is_computed_from_net_income_and_diluted_shares() -> None:
    fin = without(financials("KO"), LineItem.EPS_DILUTED)
    run = run_valuation(inputs("KO", financials=fin))

    net_income = fin.ttm_value(LineItem.NET_INCOME)
    shares = fin.ttm_value(LineItem.DILUTED_SHARES)
    assert net_income is not None and shares is not None
    assert run.company.eps_ttm == pytest.approx(net_income / shares)
    assert run.assumptions_sources["eps_ttm"] == "computed: TTM net income / XBRL diluted"
    assert method(run, M.PEER_PE).reason == NO_PEERS_REASON  # still runs to the peer step


def test_eps_not_available_without_net_income() -> None:
    fin = without(financials("KO"), LineItem.EPS_DILUTED, LineItem.NET_INCOME)
    run = run_valuation(inputs("KO", financials=fin))

    assert run.company.eps_ttm is None
    assert run.assumptions_sources["eps_ttm"] == "not available"


def test_peer_pe_uses_computed_eps_with_yahoo_shares() -> None:
    # COKE's diluted EPS and share count are stale (2019), so both are left out:
    # P/E comes from TTM net income over Yahoo's shares outstanding.
    coke = financials("COKE")
    yahoo_shares = 8.7e6
    peers = (*peers_for_apple()[:3], PeerData("COKE", coke, 226.66, yahoo_shares))
    run = run_valuation(inputs("AAPL", peers=peers))

    rows = method(run, M.PEER_PE).details["peers"]
    assert isinstance(rows, list)
    row = next(r for r in rows if r["ticker"] == "COKE")
    net_income = coke.ttm_value(LineItem.NET_INCOME)
    assert net_income is not None
    assert row["multiple"] == pytest.approx(226.66 / (net_income / yahoo_shares))


def test_debt_free_note_from_the_10k_is_the_net_debt_source() -> None:
    fin = financials("KO")
    debt = fin.ttm[LineItem.TOTAL_DEBT]
    note = "no debt on the 10-K balance sheet for FY ending 2025-12-31; treated as 0"
    zero = replace(debt.sources[0], value=0.0, xbrl_tag="none reported", derivation=note)
    fin = replace(
        fin, ttm={**fin.ttm, LineItem.TOTAL_DEBT: TtmValue(0.0, debt.period_end, (zero,))}
    )
    run = run_valuation(inputs("KO", financials=fin))

    assert run.assumptions_sources["net_debt"] == note
    assert not any("total debt not reported" in w for w in run.warnings)


# --- result JSON ----------------------------------------------------------------


def test_result_json_follows_the_spec_schema() -> None:
    run = run_valuation(inputs("KO"))

    result = run.to_json()
    text = json.dumps(result)  # must be serialisable

    assert {"company_type", "price", "methods", "reverse_dcf", "sensitivity", "assumptions"} <= (
        result.keys()
    )
    assert result["company_type"] == "general"
    dcf = next(m for m in result["methods"] if m["method"] == "dcf")
    assert dcf["status"] == "ok" and dcf["low"] < dcf["base"] < dcf["high"]
    skipped = next(m for m in result["methods"] if m["method"] == "justified_pb")
    assert skipped == {
        "method": "justified_pb",
        "status": "not_applicable",
        "reason": "not used for general companies",
    }
    assert result["assumptions"]["rf"] == {
        "value": 0.045,
        "source": "FRED",
        "note": "FRED DGS10 2026-12-22",
    }
    assert len(result["sensitivity"]["wacc"]) == 5
    assert "NaN" not in text


def test_reverse_dcf_sentence() -> None:
    result = ReverseDcfResult(
        status="ok", implied_g1=0.15, implied_cagr_10y=0.112, historical_cagr_5y=0.074
    )

    assert reverse_dcf_sentence(result) == (
        "The current price implies 11.2% revenue growth a year for 10 years, "
        "against 7.4% over the last 5 years."
    )
    assert reverse_dcf_sentence(ReverseDcfResult(status="not_applicable", reason="x")) is None


def test_dispersion_note() -> None:
    ok = MethodResult(method="dcf", status="ok", low=1, base=100, high=2)
    other = MethodResult(method="ddm", status="ok", low=1, base=40, high=2)
    close = MethodResult(method="ddm", status="ok", low=1, base=60, high=2)

    assert dispersion_note([ok, other]) == DISPERSION_NOTE
    assert dispersion_note([ok, close]) is None
    assert dispersion_note([ok]) is None


def test_price_source_is_recorded() -> None:
    yahoo = run_valuation(inputs("KO"))
    tiingo = run_valuation(inputs("KO", market=market("KO", price_source="Tiingo")))

    assert yahoo.assumptions_sources["price"] == "Yahoo 2026-12-24"
    assert tiingo.assumptions_sources["price"] == "Tiingo 2026-12-24"


def test_market_shares_are_labelled_with_their_source() -> None:
    other = market("ANT", shares_outstanding=1.5e9, price_source="Other feed")

    run = run_valuation(inputs("ANT", market=other))

    assert run.assumptions_sources["diluted_shares"] == "Other feed shares outstanding"
