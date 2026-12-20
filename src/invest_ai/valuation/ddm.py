"""Two-stage dividend discount model."""

from __future__ import annotations

from dataclasses import dataclass

from invest_ai.valuation.assumptions import (
    Assumptions,
    ValuationDefaults,
    check_spread,
    sustainable_growth,
)
from invest_ai.valuation.types import CompanyInputs, InvalidAssumptions, MethodName, MethodResult

METHOD = MethodName.DDM
DEFAULTS = ValuationDefaults()


@dataclass(frozen=True)
class DdmResult:
    stage1_pv: float
    terminal_pv: float
    value: float


def ddm_value(
    *,
    d0: float,
    gs: float,
    gl: float,
    r: float,
    years: int = DEFAULTS.ddm_stage1_years,
    min_spread: float = DEFAULTS.min_spread,
) -> DdmResult:
    """Dividends grow at gs for `years`, then at gL forever; discounted at r."""
    check_spread(r, gl, "cost of equity", "long-term growth", min_spread)
    stage1_pv = sum(d0 * (1 + gs) ** t / (1 + r) ** t for t in range(1, years + 1))
    terminal_dividend = d0 * (1 + gs) ** years * (1 + gl)
    terminal_pv = terminal_dividend / ((r - gl) * (1 + r) ** years)
    return DdmResult(stage1_pv, terminal_pv, stage1_pv + terminal_pv)


def ddm_method(company: CompanyInputs, assumptions: Assumptions) -> MethodResult:
    """Base uses r = Ke and gL = min(ROE x (1 - payout), gT).

    Low: r + 0.01, gL - 0.005. High: r - 0.01, gL + 0.005 (capped at gT).
    A low or high case that breaks the minimum spread becomes `None` with a warning.
    """
    d = assumptions.defaults
    d0 = company.dps_latest_fy
    if d0 is None or d0 <= 0:
        return MethodResult.not_applicable(
            METHOD, "no dividend per share for the latest fiscal year"
        )
    if assumptions.dividend_growth is None:
        return MethodResult.not_applicable(METHOD, "5-year dividend growth is not available")
    if assumptions.roe is None:
        return MethodResult.not_applicable(METHOD, "average ROE is not available")
    if assumptions.payout is None:
        return MethodResult.not_applicable(METHOD, "average payout ratio is not available")

    gs = assumptions.dividend_growth.value
    g_terminal = assumptions.g_terminal.value
    r = assumptions.cost_of_equity.value
    gl = sustainable_growth(assumptions.roe.value, assumptions.payout.value, g_terminal)

    def value(rate: float, growth: float) -> float:
        return ddm_value(
            d0=d0, gs=gs, gl=growth, r=rate, years=d.ddm_stage1_years, min_spread=d.min_spread
        ).value

    try:
        base = value(r, gl)
    except InvalidAssumptions as exc:
        return MethodResult.not_applicable(METHOD, str(exc))

    cases = {
        "low": (r + d.ddm_rate_shift, gl - d.ddm_growth_shift),
        "high": (r - d.ddm_rate_shift, min(gl + d.ddm_growth_shift, g_terminal)),
    }
    ends: dict[str, float | None] = {}
    warnings: list[str] = []
    for name, (rate, growth) in cases.items():
        try:
            ends[name] = value(rate, growth)
        except InvalidAssumptions as exc:
            ends[name] = None
            warnings.append(f"{name} case skipped: {exc}")

    return MethodResult(
        method=METHOD,
        status="ok",
        low=ends["low"],
        base=base,
        high=ends["high"],
        warnings=tuple(warnings),
        details={"d0": d0, "dividend_growth": gs, "long_term_growth": gl, "discount_rate": r},
    )
