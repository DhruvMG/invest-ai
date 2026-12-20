"""Decide which valuation methods run, before any maths happens.

SPEC.md "Valuation routing rules": stage 1 picks the company type from the SIC
code; stage 2 runs the data-quality checks in order. When several checks rule
out the same method, the first reason wins. A missing figure fails its check.

The peer-count and terminal-value-share checks need numbers that only exist
after routing, so they live in `multiple_method` and `dcf_method`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from invest_ai.valuation.assumptions import ValuationDefaults
from invest_ai.valuation.company_types import (
    ALLOWED_METHODS,
    NO_METHODS_REASONS,
    PLURAL_LABELS,
    CompanyType,
    company_type,
)
from invest_ai.valuation.multiples import NEGATIVE_BOOK_REASON
from invest_ai.valuation.types import MethodName as M

LIMITED_HISTORY_FLAG = "limited history"
PRE_PROFIT_FLAG = "pre-profit / speculative"
EV_SALES_UNUSED_REASON = "used only when FCF or EBITDA is negative"

# Types the negative-FCF and negative-EBITDA checks apply to.
_CASH_FLOW_TYPES = frozenset({CompanyType.GENERAL, CompanyType.UTILITY})


@dataclass(frozen=True)
class RoutingInputs:
    """Annual facts routing needs, already pulled from the financials.

    Sequences run oldest to newest. A `None` entry means the figure is missing.
    """

    sic: int | None
    years_of_history: int  # fiscal years with both revenue and cash-flow data
    fcf_last_3y: Sequence[float | None]
    net_income_ttm: float | None
    ebitda_ttm: float | None
    equity_latest: float | None
    dps_last_5y: Sequence[float | None]
    payout_3y_avg: float | None  # DPS / diluted EPS, 3-year average


@dataclass(frozen=True)
class RoutingDecision:
    company_type: CompanyType
    methods: tuple[M, ...]
    skipped: Mapping[M, str]
    flags: tuple[str, ...] = ()
    pre_profit: bool = False  # reverse DCF solves on revenue growth at a target margin


@dataclass
class _Draft:
    """Working state while the checks run."""

    candidates: tuple[M, ...]
    skipped: dict[M, str] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)
    use_ev_sales: bool = False
    pre_profit: bool = False

    def skip(self, method: M, reason: str) -> None:
        if method in self.candidates and method not in self.skipped:
            self.skipped[method] = reason


def route(inputs: RoutingInputs, defaults: ValuationDefaults | None = None) -> RoutingDecision:
    d = defaults or ValuationDefaults()
    kind = company_type(inputs.sic)

    if kind in NO_METHODS_REASONS:
        reason = NO_METHODS_REASONS[kind]
        return RoutingDecision(kind, methods=(), skipped=dict.fromkeys(M, reason))

    allowed = ALLOWED_METHODS[kind]
    draft = _Draft(candidates=allowed)
    _check_history(draft, inputs, d)
    if kind in _CASH_FLOW_TYPES:
        _check_fcf(draft, inputs, d)
    _check_earnings(draft, inputs)
    if kind in _CASH_FLOW_TYPES:
        _check_ebitda(draft, inputs)
    _check_equity(draft, inputs)
    _check_dividends(draft, inputs, d)
    if not draft.use_ev_sales:
        draft.skip(M.PEER_EV_SALES, EV_SALES_UNUSED_REASON)

    not_used = f"not used for {PLURAL_LABELS[kind]}"
    skipped = {
        m: draft.skipped.get(m, not_used) for m in M if m not in allowed or m in draft.skipped
    }
    return RoutingDecision(
        company_type=kind,
        methods=tuple(m for m in M if m in allowed and m not in skipped),
        skipped=skipped,
        flags=tuple(draft.flags),
        pre_profit=draft.pre_profit,
    )


def _check_history(draft: _Draft, inputs: RoutingInputs, d: ValuationDefaults) -> None:
    years = inputs.years_of_history
    if years >= d.min_history_years:
        return
    unit = "fiscal year" if years == 1 else "fiscal years"
    reason = (
        f"limited history: {years} {unit} of revenue and cash-flow data, "
        f"need at least {d.min_history_years}"
    )
    for method in (M.DCF, M.REVERSE_DCF, M.DDM, M.JUSTIFIED_PB):
        draft.skip(method, reason)
    draft.flags.append(LIMITED_HISTORY_FLAG)


def _check_fcf(draft: _Draft, inputs: RoutingInputs, d: ValuationDefaults) -> None:
    window = list(inputs.fcf_last_3y)[-d.negative_fcf_window :]
    negatives = sum(1 for fcf in window if fcf is not None and fcf < 0)
    if negatives < d.negative_fcf_min_years:
        return
    draft.skip(
        M.DCF,
        f"FCF was negative in {negatives} of the last {d.negative_fcf_window} fiscal years",
    )
    draft.use_ev_sales = True
    draft.pre_profit = True
    draft.flags.append(PRE_PROFIT_FLAG)


def _check_earnings(draft: _Draft, inputs: RoutingInputs) -> None:
    reason = _positive_reason("TTM net income", inputs.net_income_ttm)
    if reason:
        draft.skip(M.PEER_PE, reason)


def _check_ebitda(draft: _Draft, inputs: RoutingInputs) -> None:
    reason = _positive_reason("TTM EBITDA", inputs.ebitda_ttm)
    if reason:
        draft.skip(M.PEER_EV_EBITDA, reason)
    if inputs.ebitda_ttm is not None and inputs.ebitda_ttm <= 0:
        draft.use_ev_sales = True


def _check_equity(draft: _Draft, inputs: RoutingInputs) -> None:
    equity = inputs.equity_latest
    if equity is not None and equity > 0:
        return
    reason = "latest equity is not available" if equity is None else NEGATIVE_BOOK_REASON
    draft.skip(M.PEER_PB, reason)
    draft.skip(M.JUSTIFIED_PB, reason)


def _check_dividends(draft: _Draft, inputs: RoutingInputs, d: ValuationDefaults) -> None:
    years = d.ddm_dividend_years
    recent = list(inputs.dps_last_5y)[-years:]
    paid = sum(1 for dps in recent if dps is not None and dps > 0)
    if paid < years:
        draft.skip(M.DDM, f"no dividends paid in {years - paid} of the last {years} fiscal years")
        return

    payout = inputs.payout_3y_avg
    low, high = d.ddm_payout_bounds
    if payout is None:
        draft.skip(M.DDM, "3-year payout ratio is not available")
    elif not low <= payout <= high:
        draft.skip(
            M.DDM, f"3-year payout ratio {payout:.0%} is not between {low:.0%} and {high:.0%}"
        )


def _positive_reason(name: str, value: float | None) -> str | None:
    if value is None:
        return f"{name} is not available"
    if value <= 0:
        return f"{name} is not positive"
    return None
