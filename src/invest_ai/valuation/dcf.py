"""Free-cash-flow-to-the-firm DCF: projection, scenarios and sensitivity table."""

from __future__ import annotations

from dataclasses import dataclass

from invest_ai.valuation.assumptions import (
    SPREAD_TOLERANCE,
    Assumptions,
    ValuationDefaults,
    check_spread,
)
from invest_ai.valuation.scenarios import DcfScenario, dcf_scenarios, sensitivity_axes
from invest_ai.valuation.types import CompanyInputs, InvalidAssumptions, MethodName, MethodResult

METHOD = MethodName.DCF
DEFAULTS = ValuationDefaults()


@dataclass(frozen=True)
class DcfYear:
    year: int
    growth: float
    revenue: float
    margin: float
    fcff: float
    pv: float


@dataclass(frozen=True)
class DcfResult:
    enterprise_value: float
    pv_explicit: float
    pv_terminal: float
    terminal_value_share: float
    value_per_share: float
    years: tuple[DcfYear, ...]


@dataclass(frozen=True)
class SensitivityTable:
    """Value per share by WACC (rows) and terminal growth (columns).

    `None` marks cells where WACC - terminal growth is below the minimum spread.
    `base_col` is `None` if the base terminal growth is not one of the columns.
    """

    wacc: tuple[float, ...]
    g_terminal: tuple[float, ...]
    values: tuple[tuple[float | None, ...], ...]
    base_row: int
    base_col: int | None


def _fade(start: float, end: float, horizon: int) -> list[float]:
    return [start + (end - start) * (t - 1) / (horizon - 1) for t in range(1, horizon + 1)]


def growth_path(g1: float, g_terminal: float, horizon: int) -> list[float]:
    """Revenue growth fading linearly from g1 in year 1 to g_terminal in the last year."""
    return _fade(g1, g_terminal, horizon)


def dcf_value(
    *,
    revenue0: float,
    g1: float,
    g_terminal: float,
    margin: float,
    wacc: float,
    net_debt: float,
    shares: float,
    target_margin: float | None = None,
    horizon: int = DEFAULTS.horizon,
    min_spread: float = DEFAULTS.min_spread,
) -> DcfResult:
    """Value per share from projected revenue x FCFF margin, end-of-year discounting.

    With `target_margin`, the margin fades linearly from `margin` in year 1 to
    the target in the last year (used for pre-profit reverse DCF).
    """
    if horizon < 2:
        raise InvalidAssumptions("projection horizon must be at least 2 years")
    if shares <= 0:
        raise InvalidAssumptions("diluted shares must be positive")
    check_spread(wacc, g_terminal, "WACC", "terminal growth", min_spread)

    margins = _fade(margin, target_margin if target_margin is not None else margin, horizon)
    years: list[DcfYear] = []
    revenue = revenue0
    for t, (growth, year_margin) in enumerate(
        zip(growth_path(g1, g_terminal, horizon), margins, strict=True), start=1
    ):
        revenue *= 1 + growth
        fcff = year_margin * revenue
        years.append(DcfYear(t, growth, revenue, year_margin, fcff, fcff / (1 + wacc) ** t))

    pv_explicit = sum(y.pv for y in years)
    terminal_value = years[-1].fcff * (1 + g_terminal) / (wacc - g_terminal)
    pv_terminal = terminal_value / (1 + wacc) ** horizon
    enterprise_value = pv_explicit + pv_terminal
    return DcfResult(
        enterprise_value=enterprise_value,
        pv_explicit=pv_explicit,
        pv_terminal=pv_terminal,
        terminal_value_share=pv_terminal / enterprise_value,
        value_per_share=(enterprise_value - net_debt) / shares,
        years=tuple(years),
    )


def sensitivity_table(
    *,
    revenue0: float,
    g1: float,
    g_terminal: float,
    margin: float,
    wacc: float,
    net_debt: float,
    shares: float,
    rf: float,
    defaults: ValuationDefaults,
) -> SensitivityTable:
    waccs, growths = sensitivity_axes(wacc=wacc, rf=rf, defaults=defaults)
    rows: list[tuple[float | None, ...]] = []
    for row_wacc in waccs:
        cells: list[float | None] = []
        for col_g in growths:
            try:
                result = dcf_value(
                    revenue0=revenue0,
                    g1=g1,
                    g_terminal=col_g,
                    margin=margin,
                    wacc=row_wacc,
                    net_debt=net_debt,
                    shares=shares,
                    horizon=defaults.horizon,
                    min_spread=defaults.min_spread,
                )
                cells.append(result.value_per_share)
            except InvalidAssumptions:
                cells.append(None)
        rows.append(tuple(cells))
    base_col = next(
        (i for i, g in enumerate(growths) if abs(g - g_terminal) < SPREAD_TOLERANCE), None
    )
    return SensitivityTable(
        wacc=tuple(waccs),
        g_terminal=tuple(growths),
        values=tuple(rows),
        base_row=defaults.sensitivity_wacc_steps,
        base_col=base_col,
    )


def _value_scenario(
    scenario: DcfScenario, company: CompanyInputs, revenue0: float, d: ValuationDefaults
) -> DcfResult:
    return dcf_value(
        revenue0=revenue0,
        g1=scenario.g1,
        g_terminal=scenario.g_terminal,
        margin=scenario.margin,
        wacc=scenario.wacc,
        net_debt=company.net_debt,
        shares=company.diluted_shares,
        horizon=d.horizon,
        min_spread=d.min_spread,
    )


def dcf_method(company: CompanyInputs, assumptions: Assumptions) -> MethodResult:
    """DCF low/base/high from the bear/base/bull scenarios.

    If the base case is invalid the method is not applicable. If only the bear
    or bull case breaks the minimum spread, that end of the range is `None`
    and a warning names the scenario.
    """
    d = assumptions.defaults
    if company.revenue_latest_fy is None:
        return MethodResult.not_applicable(METHOD, "latest fiscal-year revenue is not available")
    if assumptions.starting_growth is None:
        return MethodResult.not_applicable(METHOD, "starting growth is not available")
    if assumptions.fcff_margin is None:
        return MethodResult.not_applicable(METHOD, "FCFF margin is not available")

    revenue0 = company.revenue_latest_fy
    scenarios = dcf_scenarios(
        g1=assumptions.starting_growth.value,
        margin=assumptions.fcff_margin.value,
        wacc=assumptions.wacc.value,
        g_terminal=assumptions.g_terminal.value,
        rf=assumptions.rf.value,
        defaults=d,
    )
    bear, base, bull = scenarios
    try:
        base_result = _value_scenario(base, company, revenue0, d)
    except InvalidAssumptions as exc:
        return MethodResult.not_applicable(METHOD, str(exc))

    warnings: list[str] = []
    ends: dict[str, float | None] = {}
    for scenario in (bear, bull):
        try:
            ends[scenario.name] = _value_scenario(scenario, company, revenue0, d).value_per_share
        except InvalidAssumptions as exc:
            ends[scenario.name] = None
            warnings.append(f"{scenario.name} scenario skipped: {exc}")

    if base_result.terminal_value_share > d.terminal_share_warning:
        warnings.append(f"terminal value is {base_result.terminal_value_share:.0%} of EV")

    sensitivity = sensitivity_table(
        revenue0=revenue0,
        g1=base.g1,
        g_terminal=base.g_terminal,
        margin=base.margin,
        wacc=base.wacc,
        net_debt=company.net_debt,
        shares=company.diluted_shares,
        rf=assumptions.rf.value,
        defaults=d,
    )
    return MethodResult(
        method=METHOD,
        status="ok",
        low=ends["bear"],
        base=base_result.value_per_share,
        high=ends["bull"],
        warnings=tuple(warnings),
        details={"base": base_result, "scenarios": scenarios, "sensitivity": sensitivity},
    )
