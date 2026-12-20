"""Justified price-to-book for banks and insurers."""

from __future__ import annotations

from invest_ai.valuation.assumptions import (
    Assumptions,
    ValuationDefaults,
    check_spread,
    sustainable_growth,
)
from invest_ai.valuation.multiples import NEGATIVE_BOOK_REASON
from invest_ai.valuation.types import CompanyInputs, InvalidAssumptions, MethodName, MethodResult

METHOD = MethodName.JUSTIFIED_PB
DEFAULTS = ValuationDefaults()


def justified_pb_ratio(
    *, roe: float, g: float, ke: float, min_spread: float = DEFAULTS.min_spread
) -> float:
    """(P/B)* = (ROE - g) / (Ke - g). Below 1 when ROE is below Ke."""
    check_spread(ke, g, "cost of equity", "growth", min_spread)
    return (roe - g) / (ke - g)


def justified_pb_value(
    *, roe: float, g: float, ke: float, bvps: float, min_spread: float = DEFAULTS.min_spread
) -> float:
    return justified_pb_ratio(roe=roe, g=g, ke=ke, min_spread=min_spread) * bvps


def justified_pb_method(company: CompanyInputs, assumptions: Assumptions) -> MethodResult:
    """Base: ROE and Ke as given. Low: ROE - 0.02, Ke + 0.01. High: ROE + 0.02, Ke - 0.01.

    g = min(ROE x (1 - payout), gT) is recomputed from each case's ROE.
    """
    d = assumptions.defaults
    bvps = company.book_value_per_share
    if bvps is None:
        return MethodResult.not_applicable(METHOD, "book value per share is not available")
    if bvps <= 0:
        return MethodResult.not_applicable(METHOD, NEGATIVE_BOOK_REASON)
    if assumptions.roe is None:
        return MethodResult.not_applicable(METHOD, "average ROE is not available")
    if assumptions.payout is None:
        return MethodResult.not_applicable(METHOD, "average payout ratio is not available")

    roe = assumptions.roe.value
    payout = assumptions.payout.value
    ke = assumptions.cost_of_equity.value
    g_terminal = assumptions.g_terminal.value

    def value(case_roe: float, case_ke: float) -> float:
        g = sustainable_growth(case_roe, payout, g_terminal)
        return justified_pb_value(roe=case_roe, g=g, ke=case_ke, bvps=bvps, min_spread=d.min_spread)

    try:
        base = value(roe, ke)
    except InvalidAssumptions as exc:
        return MethodResult.not_applicable(METHOD, str(exc))

    cases = {
        "low": (roe - d.jpb_roe_shift, ke + d.jpb_ke_shift),
        "high": (roe + d.jpb_roe_shift, ke - d.jpb_ke_shift),
    }
    ends: dict[str, float | None] = {}
    warnings: list[str] = []
    for name, (case_roe, case_ke) in cases.items():
        try:
            ends[name] = value(case_roe, case_ke)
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
        details={
            "roe": roe,
            "payout": payout,
            "growth": sustainable_growth(roe, payout, g_terminal),
            "cost_of_equity": ke,
            "book_value_per_share": bvps,
        },
    )
