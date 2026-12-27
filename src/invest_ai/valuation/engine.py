"""Valuation engine: from normalised financials and market data to a result.

Pure: dataclasses in, dataclasses out. Steps:
1. Derive every assumption, each with its source (FRED, computed, default, override).
2. Route (company type, data-quality checks).
3. Run each chosen method; every skipped method gets its reason.
4. Build the result in the shape stored in `valuation_runs.results`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import date
from enum import Enum
from statistics import median
from typing import Any

from invest_ai.financials.normalized import Derived, LineItem, NormalizedFinancials
from invest_ai.valuation import assumptions as A
from invest_ai.valuation.company_types import CompanyType
from invest_ai.valuation.dcf import dcf_method
from invest_ai.valuation.ddm import ddm_method
from invest_ai.valuation.justified_pb import justified_pb_method
from invest_ai.valuation.multiples import Multiple, PeerMultiple, multiple_method
from invest_ai.valuation.reverse_dcf import ReverseDcfResult, reverse_dcf_method
from invest_ai.valuation.routing import RoutingDecision, RoutingInputs, route
from invest_ai.valuation.types import (
    AssumedValue,
    CompanyInputs,
    InvalidAssumptions,
    MethodName,
    MethodResult,
    Source,
)
from invest_ai.valuation.wacc import cost_of_equity, wacc

L = LineItem
M = MethodName

NO_PEERS_REASON = "no peer set yet; peers come from the research step"
NO_SHARES_REASON = "diluted shares are not available"
DISPERSION_NOTE = "Methods disagree widely; see the reasons."
DISPERSION_RATIO = 2.0

MULTIPLE_FOR_METHOD = {
    M.PEER_PE: Multiple.PE,
    M.PEER_EV_EBITDA: Multiple.EV_EBITDA,
    M.PEER_EV_SALES: Multiple.EV_SALES,
    M.PEER_PB: Multiple.PB,
}


# --- inputs ---------------------------------------------------------------------


@dataclass(frozen=True)
class MarketInputs:
    price: float
    price_date: date | None
    shares_outstanding: float | None  # from the price source; last fallback for diluted shares
    beta: float | None  # Blume-adjusted, from stored price history
    beta_note: str | None
    rf: float | None  # DGS10 on (or before) the valuation date, as a decimal
    rf_date: date | None
    beta_is_default: bool = False  # True when history was too short and beta was set to 1.0
    price_source: str = "Yahoo"  # who supplied the price: Yahoo, or Tiingo as the fallback


@dataclass(frozen=True)
class Overrides:
    erp: float | None = None
    g_terminal: float | None = None
    cost_of_equity: float | None = None  # replaces rf + beta x ERP (ERP then unused)
    growth_adj: float | None = None  # added to starting growth g1, e.g. 0.02 = +2 pp
    margin_mult: float | None = None  # multiplies the FCFF margin, e.g. 1.1


@dataclass(frozen=True)
class PeerData:
    ticker: str
    financials: NormalizedFinancials
    price: float | None
    shares_outstanding: float | None


@dataclass(frozen=True)
class ValuationInputs:
    ticker: str
    sic: int | None
    financials: NormalizedFinancials
    market: MarketInputs
    valuation_date: date
    peers: tuple[PeerData, ...] = ()
    overrides: Overrides = Overrides()
    defaults: A.ValuationDefaults = field(default_factory=A.ValuationDefaults)


# --- output ---------------------------------------------------------------------


@dataclass(frozen=True)
class ValuationRun:
    ticker: str
    valuation_date: date
    company_type: CompanyType
    company: CompanyInputs
    assumptions: A.Assumptions
    assumptions_sources: Mapping[str, str]  # company inputs: where each came from
    routing: RoutingDecision
    methods: tuple[MethodResult, ...]
    reverse_dcf: ReverseDcfResult | None
    flags: tuple[str, ...]
    warnings: tuple[str, ...]
    price_date: date | None = None

    def to_json(self) -> dict[str, Any]:
        """The result as stored in `valuation_runs.results` (SPEC.md schema)."""
        dcf = next((m for m in self.methods if m.method == M.DCF and m.status == "ok"), None)
        sensitivity = dcf.details.get("sensitivity") if dcf else None
        return {
            "ticker": self.ticker,
            "valuation_date": self.valuation_date.isoformat(),
            "company_type": self.company_type.value,
            "price": self.company.price,
            "price_date": self.price_date.isoformat() if self.price_date else None,
            "methods": [_method_json(m) for m in self.methods],
            "reverse_dcf": jsonable(self.reverse_dcf) if self.reverse_dcf else None,
            "reverse_dcf_sentence": reverse_dcf_sentence(self.reverse_dcf),
            "sensitivity": jsonable(sensitivity) if sensitivity else None,
            "assumptions": assumptions_json(self.assumptions),
            "company_inputs": {
                "values": jsonable(self.company),
                "sources": dict(self.assumptions_sources),
            },
            "skipped": {str(k): v for k, v in self.routing.skipped.items()},
            "flags": list(self.flags),
            "warnings": list(self.warnings),
        }


def _method_json(m: MethodResult) -> dict[str, Any]:
    if m.status != "ok":
        return {"method": str(m.method), "status": m.status, "reason": m.reason}
    return {
        "method": str(m.method),
        "status": m.status,
        "low": m.low,
        "base": m.base,
        "high": m.high,
        "warnings": list(m.warnings),
        "details": jsonable(dict(m.details)),
    }


def assumptions_json(a: A.Assumptions) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for f in fields(a):
        value = getattr(a, f.name)
        if isinstance(value, AssumedValue):
            result[f.name] = {
                "value": value.value,
                "source": value.source.value,
                "note": value.note,
            }
    return result


def jsonable(obj: Any) -> Any:
    """Dataclasses, enums, dates and tuples to JSON-safe values; NaN/inf to None."""
    if isinstance(obj, Enum):
        return obj.value
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: jsonable(getattr(obj, f.name)) for f in fields(obj) if f.name != "defaults"}
    if isinstance(obj, Mapping):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


def reverse_dcf_sentence(result: ReverseDcfResult | None) -> str | None:
    if result is None or result.status != "ok" or result.implied_cagr_10y is None:
        return None
    sentence = (
        f"The current price implies {result.implied_cagr_10y:.1%} revenue growth a year "
        "for 10 years"
    )
    if result.historical_cagr_5y is not None:
        sentence += f", against {result.historical_cagr_5y:.1%} over the last 5 years"
    return sentence + "."


def dispersion_note(methods: Sequence[MethodResult]) -> str | None:
    bases = [m.base for m in methods if m.status == "ok" and m.base is not None and m.base > 0]
    if len(bases) < 2:
        return None
    return DISPERSION_NOTE if max(bases) > DISPERSION_RATIO * min(bases) else None


# --- annual series helpers --------------------------------------------------------


def _series(fin: NormalizedFinancials, *items: LineItem | Derived) -> dict[str, list[float]]:
    """Values for the fiscal years where every item is present, oldest first."""
    complete: list[list[float]] = []
    for year in fin.years():
        row = [fin.annual_value(item, year) for item in items]
        values = [v for v in row if v is not None]
        if len(values) == len(items):
            complete.append(values)
    return {str(item): [r[i] for r in complete] for i, item in enumerate(items)}


def _last(values: Sequence[float]) -> float | None:
    return values[-1] if values else None


# --- assumptions ----------------------------------------------------------------


@dataclass
class _Context:
    inputs: ValuationInputs
    warnings: list[str] = field(default_factory=list)

    @property
    def fin(self) -> NormalizedFinancials:
        return self.inputs.financials

    @property
    def d(self) -> A.ValuationDefaults:
        return self.inputs.defaults


def _diluted_shares(ctx: _Context) -> tuple[float | None, str]:
    ttm = ctx.fin.ttm.get(L.DILUTED_SHARES)
    if ttm is not None:
        tag = ttm.sources[0].xbrl_tag if ttm.sources else ""
        label = "XBRL cover-page shares outstanding" if tag.startswith("Entity") else "XBRL diluted"
        return ttm.value, label
    if ctx.inputs.market.shares_outstanding:
        market = ctx.inputs.market
        return market.shares_outstanding, f"{market.price_source} shares outstanding"
    return None, "not available"


def _net_debt(ctx: _Context) -> tuple[float, float, str]:
    """(total debt, net debt, source note). Missing debt counts as zero, with a warning."""
    fin = ctx.fin
    debt = fin.ttm_value(L.TOTAL_DEBT)
    cash = fin.ttm_value(L.CASH) or 0.0
    st = fin.ttm_value(L.ST_INVESTMENTS) or 0.0
    note = "XBRL latest balance sheet"
    reported = fin.ttm.get(L.TOTAL_DEBT)
    if reported is not None and reported.sources and reported.sources[0].derivation:
        note = reported.sources[0].derivation  # e.g. no debt on the 10-K balance sheet
    if debt is None:
        debt = 0.0
        note = "total debt not reported; treated as zero"
        ctx.warnings.append("total debt not reported; WACC and net debt assume no debt")
    if fin.ttm_value(L.CASH) is None:
        ctx.warnings.append("cash not reported; net debt excludes cash")
    return debt, debt - cash - st, note


def _eps_ttm(
    fin: NormalizedFinancials, shares: float | None, shares_source: str
) -> tuple[float | None, str]:
    """Reported TTM diluted EPS; if missing or stale, TTM net income / shares."""
    eps = fin.ttm_value(L.EPS_DILUTED)
    if eps is not None:
        return eps, "XBRL diluted EPS"
    net_income = fin.ttm_value(L.NET_INCOME)
    if net_income is None or not shares:
        return None, "not available"
    return net_income / shares, f"computed: TTM net income / {shares_source}"


def _fcff_margin(ctx: _Context, tax: float) -> AssumedValue | None:
    fin = ctx.fin
    core = _series(fin, L.REVENUE, L.CFO, L.CAPEX, L.SBC)
    years = [
        y
        for y in fin.years()
        if all(fin.annual_value(i, y) is not None for i in (L.REVENUE, L.CFO, L.CAPEX, L.SBC))
    ][-3:]
    if len(years) < 3:
        return None
    interest = [fin.annual_value(L.INTEREST_EXPENSE, y) for y in years]
    if any(i is None for i in interest):
        ctx.warnings.append(
            "interest expense not reported for some years; FCFF margin excludes the "
            "interest add-back for those years"
        )
    return A.fcff_margin(
        cfo=core[str(L.CFO)][-3:],
        capex=core[str(L.CAPEX)][-3:],
        sbc=core[str(L.SBC)][-3:],
        interest_expense=[i or 0.0 for i in interest],
        revenue=core[str(L.REVENUE)][-3:],
        tax_rate=tax,
    )


def _payout(fin: NormalizedFinancials) -> AssumedValue | None:
    years = [y for y in fin.years() if fin.annual_value(L.EPS_DILUTED, y) is not None]
    eps = [fin.annual_value(L.EPS_DILUTED, y) or 0.0 for y in years]
    dps = [fin.annual_value(L.DPS, y) or 0.0 for y in years]
    return A.payout_average(dps, eps)


def _target_margin(ctx: _Context) -> AssumedValue | None:
    margins = []
    for peer in ctx.inputs.peers:
        peer_ctx = _Context(replace_financials(ctx.inputs, peer.financials))
        tax = _tax(peer_ctx)
        margin = _fcff_margin(peer_ctx, tax.value)
        if margin is not None:
            margins.append(margin.value)
    if not margins:
        return None
    return AssumedValue(
        median(margins), Source.COMPUTED, f"median FCFF margin of {len(margins)} peers"
    )


def replace_financials(inputs: ValuationInputs, fin: NormalizedFinancials) -> ValuationInputs:
    return ValuationInputs(
        ticker=inputs.ticker,
        sic=inputs.sic,
        financials=fin,
        market=inputs.market,
        valuation_date=inputs.valuation_date,
        defaults=inputs.defaults,
    )


def _tax(ctx: _Context) -> AssumedValue:
    s = _series(ctx.fin, L.PRETAX_INCOME, L.INCOME_TAX)
    return A.tax_rate(s[str(L.PRETAX_INCOME)], s[str(L.INCOME_TAX)], ctx.d)


def _adjust_growth(
    g1: AssumedValue | None, o: Overrides, d: A.ValuationDefaults
) -> AssumedValue | None:
    if g1 is None or not o.growth_adj:
        return g1
    value = min(max(g1.value + o.growth_adj, d.scenario_g1_floor), d.scenario_g1_cap)
    note = f"computed {g1.value:.2%} {o.growth_adj * 100:+.1f} pp (user adjustment)"
    return AssumedValue(value, Source.USER_OVERRIDE, note)


def _adjust_margin(m: AssumedValue | None, o: Overrides) -> AssumedValue | None:
    if m is None or o.margin_mult is None or o.margin_mult == 1.0:
        return m
    note = f"computed {m.value:.2%} x {o.margin_mult:.2f} (user adjustment)"
    return AssumedValue(m.value * o.margin_mult, Source.USER_OVERRIDE, note)


def _assumptions(
    ctx: _Context, shares: float | None, debt: float, pre_profit_hint: bool
) -> A.Assumptions:
    inp, fin, d = ctx.inputs, ctx.fin, ctx.d
    mkt = inp.market

    rf = A.risk_free_rate(mkt.rf, mkt.rf_date.isoformat() if mkt.rf_date else None, d)
    erp = (
        AssumedValue(inp.overrides.erp, Source.USER_OVERRIDE, "--erp")
        if inp.overrides.erp is not None
        else AssumedValue(d.erp, Source.DEFAULT, "config default")
    )
    if mkt.beta is None:
        beta = AssumedValue(1.0, Source.DEFAULT, "no stored price history; beta set to 1.0")
    else:
        source = Source.DEFAULT if mkt.beta_is_default else Source.COMPUTED
        beta = AssumedValue(mkt.beta, source, mkt.beta_note or "stored beta")
    if inp.overrides.cost_of_equity is not None:
        ke = AssumedValue(
            inp.overrides.cost_of_equity, Source.USER_OVERRIDE, "user override; ERP not used"
        )
    else:
        ke = AssumedValue(
            cost_of_equity(rf.value, beta.value, erp.value), Source.COMPUTED, "rf + beta x ERP"
        )
    tax = _tax(ctx)

    years = fin.years()
    interest = fin.annual_value(L.INTEREST_EXPENSE, years[-1]) if years else None
    debt_end = fin.annual_value(L.TOTAL_DEBT, years[-1]) if years else None
    debt_begin = fin.annual_value(L.TOTAL_DEBT, years[-2]) if len(years) > 1 else None
    kd = A.cost_of_debt(interest, debt_begin, debt_end, rf.value, d)

    equity_value = mkt.price * shares if shares else 0.0
    try:
        wacc_value = wacc(
            equity_value=equity_value,
            debt=debt,
            cost_of_equity=ke.value,
            cost_of_debt=kd.value,
            tax_rate=tax.value,
        )
    except InvalidAssumptions:
        wacc_value = ke.value
    wacc_av = AssumedValue(
        wacc_value, Source.COMPUTED, "E/(D+E) x Ke + D/(D+E) x Kd x (1 - t); E = market cap"
    )
    g_terminal = (
        AssumedValue(inp.overrides.g_terminal, Source.USER_OVERRIDE, "--gT")
        if inp.overrides.g_terminal is not None
        else AssumedValue(d.g_terminal, Source.DEFAULT, "config default")
    )
    if inp.overrides.cost_of_equity is not None:
        A.check_spread(
            ke.value, g_terminal.value, "cost of equity", "terminal growth", d.min_spread
        )

    revenues = _series(fin, L.REVENUE)[str(L.REVENUE)]
    dps_series = [v for v in fin.annual_series(L.DPS).values()]
    roe_s = _series(fin, L.NET_INCOME, L.EQUITY)
    return A.Assumptions(
        rf=rf,
        erp=erp,
        beta=beta,
        cost_of_equity=ke,
        cost_of_debt=kd,
        tax_rate=tax,
        wacc=wacc_av,
        g_terminal=g_terminal,
        starting_growth=_adjust_growth(A.starting_growth(revenues, d), inp.overrides, d),
        fcff_margin=_adjust_margin(_fcff_margin(ctx, tax.value), inp.overrides),
        dividend_growth=A.dividend_growth(dps_series[-6:], d),
        roe=A.roe_average(roe_s[str(L.NET_INCOME)], roe_s[str(L.EQUITY)]),
        payout=_payout(fin),
        target_margin=_target_margin(ctx) if pre_profit_hint else None,
        defaults=d,
    )


# --- routing and methods ----------------------------------------------------------


def _routing_inputs(
    fin: NormalizedFinancials, sic: int | None, payout: float | None
) -> RoutingInputs:
    years = fin.years()
    return RoutingInputs(
        sic=sic,
        years_of_history=fin.years_of_history(),
        fcf_last_3y=tuple(fin.annual_value(Derived.FCF, y) for y in years[-3:]),
        net_income_ttm=fin.ttm_value(L.NET_INCOME),
        ebitda_ttm=fin.ttm_value(Derived.EBITDA),
        equity_latest=fin.ttm_value(L.EQUITY),
        dps_last_5y=tuple(fin.annual_value(L.DPS, y) for y in years[-5:]),
        payout_3y_avg=payout,
    )


def _peer_multiple(kind: Multiple, peer: PeerData) -> float | None:
    fin = peer.financials
    shares = fin.ttm_value(L.DILUTED_SHARES) or peer.shares_outstanding
    if peer.price is None or not shares:
        return None
    market_cap = peer.price * shares
    net_debt = fin.ttm_value(Derived.NET_DEBT)
    metric: float | None
    if kind is Multiple.PE:
        metric, _ = _eps_ttm(fin, shares, "peer shares")
        return peer.price / metric if metric else None
    if kind is Multiple.PB:
        equity = fin.ttm_value(L.EQUITY)
        return peer.price / (equity / shares) if equity else None
    if net_debt is None:
        return None
    metric = fin.ttm_value(Derived.EBITDA if kind is Multiple.EV_EBITDA else L.REVENUE)
    return (market_cap + net_debt) / metric if metric else None


def _run_method(
    name: MethodName, company: CompanyInputs, a: A.Assumptions, peers: Sequence[PeerData]
) -> MethodResult:
    if name is M.DCF:
        return dcf_method(company, a)
    if name is M.DDM:
        return ddm_method(company, a)
    if name is M.JUSTIFIED_PB:
        return justified_pb_method(company, a)
    kind = MULTIPLE_FOR_METHOD[name]
    if not peers:
        return MethodResult.not_applicable(name, NO_PEERS_REASON)
    values = [PeerMultiple(p.ticker, _peer_multiple(kind, p)) for p in peers]
    return multiple_method(kind, values, company, a.defaults)


# --- entry point ----------------------------------------------------------------


def run_valuation(inputs: ValuationInputs) -> ValuationRun:
    ctx = _Context(inputs)
    fin = inputs.financials
    shares, shares_source = _diluted_shares(ctx)
    debt, net_debt, debt_note = _net_debt(ctx)

    payout = _payout(fin)
    routing_inputs = _routing_inputs(fin, inputs.sic, payout.value if payout else None)
    decision = route(routing_inputs, inputs.defaults)
    a = _assumptions(ctx, shares, debt, decision.pre_profit)

    years = fin.years()
    revenues = _series(fin, L.REVENUE)[str(L.REVENUE)]
    equity = fin.ttm_value(L.EQUITY)
    eps, eps_source = _eps_ttm(fin, shares, shares_source)
    company = CompanyInputs(
        price=inputs.market.price,
        diluted_shares=shares or 0.0,
        net_debt=net_debt,
        revenue_latest_fy=fin.annual_value(L.REVENUE, years[-1]) if years else None,
        revenue_ttm=fin.ttm_value(L.REVENUE),
        ebitda_ttm=fin.ttm_value(Derived.EBITDA),
        eps_ttm=eps,
        book_value_per_share=equity / shares if equity is not None and shares else None,
        dps_latest_fy=fin.annual_value(L.DPS, years[-1]) if years else None,
        revenue_cagr_5y=A.revenue_cagr(revenues, 5),
    )

    methods: list[MethodResult] = []
    for name in MethodName:
        if name is M.REVERSE_DCF:
            continue  # reported separately: it gives an implied growth rate, not a value
        if shares is None:
            methods.append(MethodResult.not_applicable(name, NO_SHARES_REASON))
        elif name in decision.skipped:
            methods.append(MethodResult.not_applicable(name, decision.skipped[name]))
        else:
            methods.append(_run_method(name, company, a, inputs.peers))

    reverse: ReverseDcfResult | None = None
    if M.REVERSE_DCF in decision.methods and shares is not None:
        reverse = reverse_dcf_method(company, a, decision.pre_profit)

    flags = list(decision.flags)
    note = dispersion_note(methods)
    if note:
        flags.append(note)
    warnings = [*fin.warnings, *ctx.warnings]
    for m in methods:
        warnings.extend(f"{m.method}: {w}" for w in m.warnings)

    return ValuationRun(
        ticker=inputs.ticker.upper(),
        valuation_date=inputs.valuation_date,
        company_type=decision.company_type,
        company=company,
        assumptions=a,
        assumptions_sources={
            "price": " ".join(
                str(part) for part in (inputs.market.price_source, inputs.market.price_date) if part
            ),
            "diluted_shares": shares_source,
            "net_debt": debt_note,
            "eps_ttm": eps_source,
        },
        routing=decision,
        methods=tuple(methods),
        reverse_dcf=reverse,
        flags=tuple(flags),
        warnings=tuple(dict.fromkeys(warnings)),
        price_date=inputs.market.price_date,
    )
