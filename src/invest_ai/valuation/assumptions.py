"""Valuation defaults, the `Assumptions` bundle, and pure helpers that derive
assumptions from historical figures following SPEC.md "Default assumptions".

Series arguments are ordered oldest to newest; the helpers use the most recent
values. Each helper returns an `AssumedValue` recording its source, or `None`
when there isn't enough data (callers then mark the method not applicable).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from statistics import fmean

from invest_ai.valuation.types import AssumedValue, InvalidAssumptions, Source

logger = logging.getLogger(__name__)

# Absorbs float noise such as 0.03 - 0.02 = 0.009999999999999998.
SPREAD_TOLERANCE = 1e-9


@dataclass(frozen=True)
class ValuationDefaults:
    """Every default from the spec in one place; override per run with `replace`."""

    # Cost of capital
    rf_fallback: float = 0.042
    erp: float = 0.050
    beta_window: int = 60
    beta_min_observations: int = 36
    blume_weight: float = 0.67
    blume_anchor: float = 0.33
    beta_bounds: tuple[float, float] = (0.5, 2.5)
    kd_max_spread: float = 0.08
    kd_fallback_spread: float = 0.02
    tax_bounds: tuple[float, float] = (0.10, 0.30)
    tax_fallback: float = 0.21

    # Growth and DCF
    g1_bounds: tuple[float, float] = (-0.10, 0.25)
    g_terminal: float = 0.025
    horizon: int = 10
    min_spread: float = 0.01
    terminal_share_warning: float = 0.75

    # DCF scenarios
    scenario_g1_shift: float = 0.05
    scenario_g1_floor: float = -0.10
    scenario_g1_cap: float = 0.30
    scenario_margin_factor: float = 0.15
    scenario_wacc_shift: float = 0.01
    scenario_g_terminal_shift: float = 0.005

    # DCF sensitivity table
    sensitivity_wacc_step: float = 0.005
    sensitivity_wacc_steps: int = 2
    sensitivity_g_terminal: tuple[float, ...] = (0.015, 0.020, 0.025, 0.030, 0.035)

    # Reverse DCF
    reverse_bracket: tuple[float, float] = (-0.20, 0.60)
    pre_profit_target_margin: float = 0.10

    # Peer multiples
    min_peers: int = 4
    iqr_k: float = 1.5

    # DDM
    dps_growth_bounds: tuple[float, float] = (0.0, 0.10)
    ddm_stage1_years: int = 5
    ddm_rate_shift: float = 0.01
    ddm_growth_shift: float = 0.005

    # Justified P/B
    jpb_roe_shift: float = 0.02
    jpb_ke_shift: float = 0.01

    # Routing data-quality checks
    min_history_years: int = 3
    negative_fcf_window: int = 3
    negative_fcf_min_years: int = 2
    ddm_dividend_years: int = 5
    ddm_payout_bounds: tuple[float, float] = (0.30, 1.00)


@dataclass(frozen=True)
class Assumptions:
    """Resolved assumptions for one valuation run, each with its source."""

    rf: AssumedValue
    erp: AssumedValue
    beta: AssumedValue
    cost_of_equity: AssumedValue
    cost_of_debt: AssumedValue
    tax_rate: AssumedValue
    wacc: AssumedValue
    g_terminal: AssumedValue
    starting_growth: AssumedValue | None = None
    fcff_margin: AssumedValue | None = None
    dividend_growth: AssumedValue | None = None
    roe: AssumedValue | None = None
    payout: AssumedValue | None = None
    target_margin: AssumedValue | None = None
    defaults: ValuationDefaults = field(default_factory=ValuationDefaults)

    def __post_init__(self) -> None:
        if self.g_terminal.value > self.rf.value + SPREAD_TOLERANCE:
            raise InvalidAssumptions(
                f"terminal growth {self.g_terminal.value:.4f} must not exceed "
                f"the risk-free rate {self.rf.value:.4f}"
            )


# Guards


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def check_spread(
    rate: float, growth: float, rate_name: str, growth_name: str, min_spread: float
) -> None:
    """Raise `InvalidAssumptions` if rate - growth is below the minimum spread."""
    spread = rate - growth
    if spread < min_spread - SPREAD_TOLERANCE:
        raise InvalidAssumptions(
            f"{rate_name} - {growth_name} is {spread:.4f}; must be at least {min_spread:.2f}"
        )


def _clamped(value: float, bounds: tuple[float, float], note: str) -> AssumedValue:
    bounded = clamp(value, *bounds)
    if bounded != value:
        note = f"{note}; clamped from {value:.4f} to [{bounds[0]}, {bounds[1]}]"
    return AssumedValue(bounded, Source.COMPUTED, note)


# Cost of capital inputs


def risk_free_rate(
    fred_value: float | None, as_of: str | None, defaults: ValuationDefaults
) -> AssumedValue:
    """10-year Treasury yield (decimal) from FRED DGS10, or the fallback."""
    if fred_value is None:
        logger.warning(
            "FRED DGS10 unavailable; using fallback risk-free rate %.4f", defaults.rf_fallback
        )
        return AssumedValue(defaults.rf_fallback, Source.DEFAULT, "FRED unavailable; fallback")
    note = f"FRED DGS10 {as_of}" if as_of else "FRED DGS10"
    return AssumedValue(fred_value, Source.FRED, note)


def cost_of_debt(
    interest_expense: float | None,
    debt_begin: float | None,
    debt_end: float | None,
    rf: float,
    defaults: ValuationDefaults,
) -> AssumedValue:
    """Interest expense / average total debt, clamped to [rf, rf + 0.08]."""
    debts = [d for d in (debt_begin, debt_end) if d is not None]
    average_debt = fmean(debts) if debts else 0.0
    if interest_expense is None or interest_expense <= 0 or average_debt <= 0:
        return AssumedValue(
            rf + defaults.kd_fallback_spread,
            Source.DEFAULT,
            "no usable interest expense or debt; rf + fallback spread",
        )
    bounds = (rf, rf + defaults.kd_max_spread)
    return _clamped(interest_expense / average_debt, bounds, "interest expense / average debt")


def tax_rate(
    pretax: Sequence[float], income_tax: Sequence[float], defaults: ValuationDefaults
) -> AssumedValue:
    """Average of income tax / pretax income over the last 3 years, clamped.

    Falls back to the default rate if there is no data or any year's pretax
    income is zero or negative (the ratio is meaningless then).
    """
    pairs = list(zip(pretax, income_tax, strict=True))[-3:]
    if not pairs or any(p <= 0 for p, _ in pairs):
        return AssumedValue(
            defaults.tax_fallback, Source.DEFAULT, "pretax income not positive; fallback rate"
        )
    rate = fmean(t / p for p, t in pairs)
    return _clamped(rate, defaults.tax_bounds, f"{len(pairs)}-year average effective tax rate")


# Growth and margin


def revenue_cagr(values: Sequence[float], years: int) -> float | None:
    """CAGR between the value `years` before the latest and the latest."""
    if len(values) < years + 1:
        return None
    start, end = values[-years - 1], values[-1]
    if start <= 0 or end <= 0:
        return None
    return float((end / start) ** (1 / years) - 1)


def starting_growth(revenues: Sequence[float], defaults: ValuationDefaults) -> AssumedValue | None:
    """g1: 5-year revenue CAGR (3-year if fewer years), clamped."""
    for years in (5, 3):
        cagr = revenue_cagr(revenues, years)
        if cagr is not None:
            return _clamped(cagr, defaults.g1_bounds, f"{years}-year revenue CAGR")
    return None


def fcff_margin(
    cfo: Sequence[float],
    capex: Sequence[float],
    sbc: Sequence[float],
    interest_expense: Sequence[float] | None,
    revenue: Sequence[float],
    tax_rate: float,
    years: int = 3,
) -> AssumedValue | None:
    """3-year sum of (cfo - capex - sbc + interest x (1 - t)) / 3-year sum of revenue."""
    interest = interest_expense if interest_expense is not None else [0.0] * len(revenue)
    series = (cfo, capex, sbc, interest, revenue)
    if any(len(s) < years for s in series):
        return None
    total_revenue = sum(revenue[-years:])
    if total_revenue <= 0:
        return None
    total_fcff = sum(
        c - x - s + i * (1 - tax_rate)
        for c, x, s, i in zip(
            cfo[-years:], capex[-years:], sbc[-years:], interest[-years:], strict=True
        )
    )
    return AssumedValue(total_fcff / total_revenue, Source.COMPUTED, f"{years}-year FCFF margin")


# DDM and justified P/B inputs


def dividend_growth(dps: Sequence[float], defaults: ValuationDefaults) -> AssumedValue | None:
    """gs: 5-year DPS CAGR, clamped to [0, 0.10]."""
    cagr = revenue_cagr(dps, 5)
    if cagr is None:
        return None
    return _clamped(cagr, defaults.dps_growth_bounds, "5-year DPS CAGR")


def roe_average(
    net_income: Sequence[float], equity: Sequence[float], max_years: int = 5, min_years: int = 3
) -> AssumedValue | None:
    """Average of net income / average equity over the last 3-5 years."""
    ratios: list[float] = []
    for i in range(1, len(net_income)):
        average_equity = (equity[i] + equity[i - 1]) / 2
        ratios.append(net_income[i] / average_equity if average_equity > 0 else float("nan"))
    recent = ratios[-max_years:]
    if len(recent) < min_years or any(r != r for r in recent):  # r != r: NaN
        return None
    return AssumedValue(fmean(recent), Source.COMPUTED, f"{len(recent)}-year average ROE")


def payout_average(
    dps: Sequence[float], eps: Sequence[float], years: int = 3
) -> AssumedValue | None:
    """Average of DPS / diluted EPS over the last 3 years."""
    pairs = list(zip(dps, eps, strict=True))[-years:]
    if len(pairs) < years or any(e <= 0 for _, e in pairs):
        return None
    ratio = fmean(d / e for d, e in pairs)
    return AssumedValue(ratio, Source.COMPUTED, f"{years}-year average payout ratio")


def sustainable_growth(roe: float, payout: float, g_terminal: float) -> float:
    """g = min(ROE x (1 - payout), terminal growth)."""
    return min(roe * (1 - payout), g_terminal)
