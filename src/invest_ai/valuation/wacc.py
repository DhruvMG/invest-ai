"""Cost of capital: beta, cost of equity and WACC."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

import numpy as np

from invest_ai.valuation.assumptions import ValuationDefaults, clamp
from invest_ai.valuation.types import AssumedValue, InvalidAssumptions, Source


@dataclass(frozen=True)
class BetaEstimate:
    raw: float | None
    adjusted: AssumedValue
    flags: tuple[str, ...] = ()


def simple_returns(prices: Sequence[float]) -> list[float]:
    """Simple period returns from a price series (e.g. monthly adjusted closes)."""
    return [curr / prev - 1 for prev, curr in pairwise(prices)]


def raw_beta(asset_returns: Sequence[float], market_returns: Sequence[float]) -> float:
    """Cov(r_i, r_m) / Var(r_m), both with ddof=1."""
    covariance = np.cov(asset_returns, market_returns, ddof=1)[0, 1]
    variance = np.var(market_returns, ddof=1)
    return float(covariance / variance)


def estimate_beta(
    asset_returns: Sequence[float], market_returns: Sequence[float], defaults: ValuationDefaults
) -> BetaEstimate:
    """Blume-adjusted beta over the last `beta_window` aligned returns, clamped.

    With fewer than `beta_min_observations` returns, beta is 1.0 and flagged.
    """
    if len(asset_returns) != len(market_returns):
        raise ValueError("asset and market returns must be the same length")
    asset = list(asset_returns)[-defaults.beta_window :]
    market = list(market_returns)[-defaults.beta_window :]
    if len(asset) < defaults.beta_min_observations:
        flag = (
            f"beta set to 1.0: only {len(asset)} monthly returns, "
            f"need {defaults.beta_min_observations}"
        )
        return BetaEstimate(None, AssumedValue(1.0, Source.DEFAULT, flag), (flag,))

    raw = raw_beta(asset, market)
    blume = defaults.blume_weight * raw + defaults.blume_anchor
    adjusted = clamp(blume, *defaults.beta_bounds)
    note = f"Blume-adjusted beta from {len(asset)} monthly returns vs SPY"
    if adjusted != blume:
        low, high = defaults.beta_bounds
        note = f"{note}; clamped from {blume:.4f} to [{low}, {high}]"
    return BetaEstimate(raw, AssumedValue(adjusted, Source.COMPUTED, note))


def cost_of_equity(rf: float, beta: float, erp: float) -> float:
    """Ke = rf + beta x ERP."""
    return rf + beta * erp


def wacc(
    *,
    equity_value: float,
    debt: float,
    cost_of_equity: float,
    cost_of_debt: float,
    tax_rate: float,
) -> float:
    """E/(D+E) x Ke + D/(D+E) x Kd x (1 - t). E = market cap, D = book debt."""
    capital = equity_value + debt
    if capital <= 0:
        raise InvalidAssumptions("equity value plus debt must be positive")
    return equity_value / capital * cost_of_equity + debt / capital * cost_of_debt * (1 - tax_rate)
