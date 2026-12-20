"""Reverse DCF: the starting growth g1 the current price implies."""

from __future__ import annotations

from dataclasses import dataclass

from scipy.optimize import brentq

from invest_ai.valuation.assumptions import Assumptions, ValuationDefaults, check_spread
from invest_ai.valuation.dcf import dcf_value, growth_path
from invest_ai.valuation.types import CompanyInputs, InvalidAssumptions, Source, Status

DEFAULTS = ValuationDefaults()


@dataclass(frozen=True)
class ReverseDcfResult:
    status: Status
    implied_g1: float | None = None
    implied_cagr_10y: float | None = None
    historical_cagr_5y: float | None = None
    target_margin: float | None = None
    target_margin_source: Source | None = None
    reason: str | None = None


def _bracket_label(rate: float) -> str:
    return f"{rate:.0%}"


def implied_growth(
    *,
    price: float,
    revenue0: float,
    margin: float,
    wacc: float,
    g_terminal: float,
    net_debt: float,
    shares: float,
    target_margin: float | None = None,
    horizon: int = DEFAULTS.horizon,
    min_spread: float = DEFAULTS.min_spread,
    bracket: tuple[float, float] = DEFAULTS.reverse_bracket,
) -> ReverseDcfResult:
    """Solve for g1 so DCF value per share equals `price`, holding the rest fixed.

    Raises `InvalidAssumptions` if WACC - terminal growth is too small.
    """
    check_spread(wacc, g_terminal, "WACC", "terminal growth", min_spread)
    if margin <= 0 and target_margin is None:
        return ReverseDcfResult(
            status="not_applicable",
            reason="FCFF margin is not positive; reverse DCF needs a target margin",
        )

    def gap(g1: float) -> float:
        value = dcf_value(
            revenue0=revenue0,
            g1=g1,
            g_terminal=g_terminal,
            margin=margin,
            wacc=wacc,
            net_debt=net_debt,
            shares=shares,
            target_margin=target_margin,
            horizon=horizon,
            min_spread=min_spread,
        ).value_per_share
        return value - price

    low, high = bracket
    gap_low, gap_high = gap(low), gap(high)
    if gap_low > 0:
        return ReverseDcfResult(
            status="not_applicable",
            target_margin=target_margin,
            reason=f"implied growth below {_bracket_label(low)}",
        )
    if gap_high < 0:
        return ReverseDcfResult(
            status="not_applicable",
            target_margin=target_margin,
            reason=f"implied growth above {_bracket_label(high)}",
        )

    implied = float(brentq(gap, low, high, xtol=1e-10))
    total_growth = 1.0
    for g in growth_path(implied, g_terminal, horizon):
        total_growth *= 1 + g
    return ReverseDcfResult(
        status="ok",
        implied_g1=implied,
        implied_cagr_10y=total_growth ** (1 / horizon) - 1,
        target_margin=target_margin,
    )


def reverse_dcf_method(
    company: CompanyInputs, assumptions: Assumptions, pre_profit: bool
) -> ReverseDcfResult:
    """Reverse DCF for a company. Pre-profit companies fade the margin to a target:
    `assumptions.target_margin` (median peer FCFF margin) or the 0.10 default.
    """
    d = assumptions.defaults
    historical = company.revenue_cagr_5y
    if company.revenue_latest_fy is None:
        return ReverseDcfResult(
            status="not_applicable",
            historical_cagr_5y=historical,
            reason="latest fiscal-year revenue is not available",
        )
    if assumptions.fcff_margin is None:
        return ReverseDcfResult(
            status="not_applicable",
            historical_cagr_5y=historical,
            reason="FCFF margin is not available",
        )

    target: float | None = None
    target_source: Source | None = None
    if pre_profit:
        if assumptions.target_margin is not None:
            target, target_source = (
                assumptions.target_margin.value,
                assumptions.target_margin.source,
            )
        else:
            target, target_source = d.pre_profit_target_margin, Source.DEFAULT

    try:
        result = implied_growth(
            price=company.price,
            revenue0=company.revenue_latest_fy,
            margin=assumptions.fcff_margin.value,
            wacc=assumptions.wacc.value,
            g_terminal=assumptions.g_terminal.value,
            net_debt=company.net_debt,
            shares=company.diluted_shares,
            target_margin=target,
            horizon=d.horizon,
            min_spread=d.min_spread,
            bracket=d.reverse_bracket,
        )
    except InvalidAssumptions as exc:
        return ReverseDcfResult(
            status="not_applicable", historical_cagr_5y=historical, reason=str(exc)
        )
    return ReverseDcfResult(
        status=result.status,
        implied_g1=result.implied_g1,
        implied_cagr_10y=result.implied_cagr_10y,
        historical_cagr_5y=historical,
        target_margin=target,
        target_margin_source=target_source,
        reason=result.reason,
    )
