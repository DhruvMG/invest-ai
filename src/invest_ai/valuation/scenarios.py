"""DCF scenario inputs and sensitivity-table axes. Parameter shifts only, no valuing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from invest_ai.valuation.assumptions import SPREAD_TOLERANCE, ValuationDefaults

ScenarioName = Literal["bear", "base", "bull"]


@dataclass(frozen=True)
class DcfScenario:
    name: ScenarioName
    g1: float
    margin: float
    wacc: float
    g_terminal: float


def dcf_scenarios(
    *,
    g1: float,
    margin: float,
    wacc: float,
    g_terminal: float,
    rf: float,
    defaults: ValuationDefaults,
) -> tuple[DcfScenario, DcfScenario, DcfScenario]:
    """Bear, base and bull inputs; all inputs move together in one direction."""
    d = defaults
    bear = DcfScenario(
        name="bear",
        g1=max(g1 - d.scenario_g1_shift, d.scenario_g1_floor),
        margin=margin * (1 - d.scenario_margin_factor),
        wacc=wacc + d.scenario_wacc_shift,
        g_terminal=g_terminal - d.scenario_g_terminal_shift,
    )
    base = DcfScenario("base", g1, margin, wacc, g_terminal)
    bull = DcfScenario(
        name="bull",
        g1=min(g1 + d.scenario_g1_shift, d.scenario_g1_cap),
        margin=margin * (1 + d.scenario_margin_factor),
        wacc=wacc - d.scenario_wacc_shift,
        g_terminal=min(g_terminal + d.scenario_g_terminal_shift, rf),
    )
    return bear, base, bull


def sensitivity_axes(
    *, wacc: float, rf: float, defaults: ValuationDefaults
) -> tuple[list[float], list[float]]:
    """WACC rows (base +/- steps) and terminal-growth columns at or below rf."""
    d = defaults
    steps = range(-d.sensitivity_wacc_steps, d.sensitivity_wacc_steps + 1)
    waccs = [round(wacc + k * d.sensitivity_wacc_step, 10) for k in steps]
    growths = [g for g in d.sensitivity_g_terminal if g <= rf + SPREAD_TOLERANCE]
    return waccs, growths
