"""Map SEC companyfacts onto canonical line items (SPEC.md "XBRL normalisation").

Pure: takes the parsed companyfacts JSON, returns `NormalizedFinancials`.

Period rules:
- The latest-filed value wins for each (tag, start, end), which picks up restatements.
- Annual = 350-380 days from a 10-K (or 10-K/A). Quarterly = 80-100 days.
- Each item uses the first tag in its priority list that has data for the period.
- Missing quarters are derived from year-to-date totals:
  Q2 = H1 - Q1, Q3 = 9M - Q1 - Q2, Q4 = FY - (Q1 + Q2 + Q3).
- TTM = sum of the last 4 consecutive quarters for flows; latest value otherwise.
- Only USD (and shares, USD/shares) values are used; other units are flagged.
- A fiscal year is labelled by the calendar year its period ends in.
- No total debt counts as zero only when the latest 10-K has a balance sheet and no
  borrowing-like tag (mapped or not) has a positive balance at or after its year end.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
from itertools import pairwise
from typing import Any

from invest_ai.financials.normalized import (
    FactValue,
    FiscalYear,
    ItemKind,
    LineItem,
    NormalizedFinancials,
    TtmValue,
    item_kind,
)
from invest_ai.sources.xbrl_facts import RawFact, iter_facts

L = LineItem

# Priority lists from the spec. Additions beyond the spec are marked "added".
TAGS: Mapping[LineItem, tuple[str, ...]] = {
    L.REVENUE: (
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "RevenuesNetOfInterestExpense",  # added: JPM tags quarterly revenue this way
    ),
    L.OPERATING_INCOME: ("OperatingIncomeLoss",),
    L.NET_INCOME: (
        "NetIncomeLoss",
        "NetIncomeLossAvailableToCommonStockholdersBasic",  # added: MNST
        "ProfitLoss",  # added: AVGO, MNST (includes minority interests; last resort)
    ),
    L.PRETAX_INCOME: (
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    ),
    L.INCOME_TAX: ("IncomeTaxExpenseBenefit",),
    L.INTEREST_EXPENSE: ("InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt"),
    L.D_AND_A: (
        "DepreciationDepletionAndAmortization",
        "DepreciationAndAmortization",
        "DepreciationAmortizationAndAccretionNet",
        "Depreciation+AmortizationOfIntangibleAssets",  # added: INTC, AVGO, KDP (summed)
    ),
    L.CFO: ("NetCashProvidedByUsedInOperatingActivities",),
    L.CAPEX: ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
    L.SBC: ("ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"),
    L.CASH: (
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    ),
    L.ST_INVESTMENTS: (
        "ShortTermInvestments",
        "MarketableSecuritiesCurrent",
        "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
        "OtherShortTermInvestments",  # added: KO
        "DebtSecuritiesCurrent",  # added: NVDA, from late 2025
    ),
    L.EQUITY: ("StockholdersEquity",),
    L.DILUTED_SHARES: ("WeightedAverageNumberOfDilutedSharesOutstanding",),
    L.EPS_DILUTED: ("EarningsPerShareDiluted",),
    L.DPS: ("CommonStockDividendsPerShareDeclared", "CommonStockDividendsPerShareCashPaid"),
}

# Total debt = long-term debt (first option with data; within an option the first
# tag is required and the rest count as zero when missing) + short-term borrowings
# + commercial paper.
LONG_TERM_DEBT_OPTIONS: tuple[tuple[str, ...], ...] = (
    ("LongTermDebt",),
    ("LongTermDebtNoncurrent", "LongTermDebtCurrent"),
    # added: KO and JPM report debt including finance leases under these tags
    ("LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",),
    ("LongTermDebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligationsCurrent"),
)
SHORT_TERM_DEBT_TAGS: tuple[str, ...] = ("ShortTermBorrowings", "CommercialPaper")
DEBT_TAGS = frozenset(
    {t for option in LONG_TERM_DEBT_OPTIONS for t in option} | set(SHORT_TERM_DEBT_TAGS)
)

# Tags reported as parts of one line item: the summed tag exists only when every
# part is reported for the same period in the same filing.
SUMMED_TAGS: Mapping[str, tuple[str, ...]] = {
    "Depreciation+AmortizationOfIntangibleAssets": (
        "Depreciation",
        "AmortizationOfIntangibleAssets",
    ),
}
PART_TAGS = frozenset(t for parts in SUMMED_TAGS.values() for t in parts)

DEI_SHARES_TAG = "EntityCommonStockSharesOutstanding"
# The cover-page fallback must be close to the latest period: the cover date is
# usually a few weeks after it. Older values are stale (COKE: from 2016).
DEI_SHARES_MAX_AGE = timedelta(days=120)

PER_SHARE_ITEMS = frozenset({L.EPS_DILUTED, L.DPS})
# A debt-free company reports no debt tag at all. Any positive balance in a tag
# whose name looks like a borrowing blocks the zero, including unmapped ones such as
# ConvertibleLongTermNotesPayable; debt securities held and unused credit do not.
BORROWING_TAG = re.compile(
    r"Debt|Borrowing|NotesPayable|CommercialPaper|LoansPayable|SeniorNotes|LineOfCredit"
)
NOT_BORROWING_TAG = re.compile(r"Securities|Investment|Capacity|InterestRate|Receivable|Asset")
NO_DEBT_TAG = "none reported"

ANNUAL_FORMS = frozenset({"10-K", "10-K/A"})
PERIODIC_FORMS = ANNUAL_FORMS | {"10-Q", "10-Q/A"}

ANNUAL_DAYS = (350, 380)
QUARTER_DAYS = (80, 100)
YTD_DAYS = {2: (170, 190), 3: (260, 280)}  # H1, 9M
START_TOLERANCE = timedelta(days=7)
YTD_LABELS = {1: "Q1", 2: "H1", 3: "9M", 4: "FY"}


def expected_unit(item: LineItem) -> str:
    if item is L.DILUTED_SHARES:
        return "shares"
    if item in PER_SHARE_ITEMS:
        return "USD/shares"
    return "USD"


def _in(days: int | None, bounds: tuple[int, int]) -> bool:
    return days is not None and bounds[0] <= days <= bounds[1]


def _near(a: date, b: date) -> bool:
    return abs(a - b) <= START_TOLERANCE


# --- fact store -----------------------------------------------------------------


@dataclass(frozen=True)
class _Store:
    """Deduplicated facts: latest filing wins per (tag, start, end)."""

    durations: Mapping[str, tuple[RawFact, ...]]  # any periodic form
    annual: Mapping[str, Mapping[date, RawFact]]  # 10-K, 350-380 days, by end date
    instants: Mapping[str, Mapping[date, RawFact]]

    def instant(self, tag: str, at: date) -> RawFact | None:
        return self.instants.get(tag, {}).get(at)


def _latest(facts: Iterable[RawFact]) -> dict[tuple[str, date | None, date], RawFact]:
    best: dict[tuple[str, date | None, date], RawFact] = {}
    for f in facts:
        key = (f.tag, f.start, f.end)
        current = best.get(key)
        if current is None or (f.filed, f.accession) >= (current.filed, current.accession):
            best[key] = f
    return best


def _build_store(facts: list[RawFact]) -> _Store:
    durations: dict[str, list[RawFact]] = defaultdict(list)
    instants: dict[str, dict[date, RawFact]] = defaultdict(dict)
    for f in _latest(facts).values():
        if f.start is None:
            instants[f.tag][f.end] = f
        else:
            durations[f.tag].append(f)

    annual: dict[str, dict[date, RawFact]] = defaultdict(dict)
    annual_candidates = [f for f in facts if f.form in ANNUAL_FORMS and _in(f.days, ANNUAL_DAYS)]
    for f in _latest(annual_candidates).values():
        current = annual[f.tag].get(f.end)
        if current is None or (f.filed, f.accession) >= (current.filed, current.accession):
            annual[f.tag][f.end] = f
    return _Store(
        durations={t: tuple(sorted(v, key=lambda f: f.end)) for t, v in durations.items()},
        annual=annual,
        instants=instants,
    )


def _usable_facts(companyfacts: Mapping[str, Any], warnings: list[str]) -> list[RawFact]:
    """Mapped tags in their expected unit, from 10-K/10-Q filings."""
    unit_by_tag = {tag: expected_unit(item) for item, tags in TAGS.items() for tag in tags}
    unit_by_tag |= dict.fromkeys(DEBT_TAGS | PART_TAGS, "USD")
    skipped: Counter[tuple[str, str]] = Counter()
    usable: list[RawFact] = []
    for f in iter_facts(companyfacts, frozenset({"us-gaap"})):
        unit = unit_by_tag.get(f.tag)
        if unit is None or f.form not in PERIODIC_FORMS:
            continue
        if f.unit != unit:
            skipped[(f.tag, f.unit)] += 1
            continue
        usable.append(f)
    for (tag, unit), n in sorted(skipped.items()):
        warnings.append(f"skipped {n} {tag} value(s) in unit {unit!r}; only USD is used")
    return usable


def _summed_facts(facts: list[RawFact]) -> list[RawFact]:
    """Facts for each summed tag, from parts reported for the same period in the
    same filing."""
    by_key: dict[tuple[str, date | None, date, str], RawFact] = {}
    for f in facts:
        if f.tag in PART_TAGS:
            by_key[(f.tag, f.start, f.end, f.accession)] = f
    summed: list[RawFact] = []
    for name, parts in SUMMED_TAGS.items():
        first, *rest = parts
        for (tag, start, end, accession), fact in by_key.items():
            if tag != first:
                continue
            others = [by_key.get((t, start, end, accession)) for t in rest]
            if any(o is None for o in others):
                continue
            total = fact.value + sum(o.value for o in others if o is not None)
            summed.append(replace(fact, tag=name, value=total))
    return summed


# --- fiscal years -----------------------------------------------------------------


def _fiscal_years(store: _Store) -> list[FiscalYear]:
    starts_by_end: dict[date, Counter[date]] = defaultdict(Counter)
    for item, tags in TAGS.items():
        if item_kind(item) is ItemKind.INSTANT:
            continue
        for tag in tags:
            for end, f in store.annual.get(tag, {}).items():
                assert f.start is not None
                starts_by_end[end][f.start] += 1
    by_year: dict[int, FiscalYear] = {}
    for end in sorted(starts_by_end):
        start = starts_by_end[end].most_common(1)[0][0]
        by_year[end.year] = FiscalYear(end.year, start, end)  # later end wins
    return [by_year[y] for y in sorted(by_year)]


# --- annual values ------------------------------------------------------------------


def _fact_value(
    item: LineItem,
    f: RawFact,
    year: int,
    period: str,
    *,
    value: float | None = None,
    tag: str | None = None,
    derivation: str | None = None,
    start: date | None = None,
) -> FactValue:
    return FactValue(
        line_item=item,
        period_start=start if start is not None else f.start,
        period_end=f.end,
        fiscal_year=year,
        fiscal_period=period,
        value=f.value if value is None else value,
        unit=f.unit,
        xbrl_tag=tag or f.tag,
        form=f.form,
        accession=f.accession,
        derivation=derivation,
    )


def _total_debt_at(store: _Store, at: date, year: int, period: str) -> FactValue | None:
    parts: list[RawFact] = []
    for option in LONG_TERM_DEBT_OPTIONS:
        first = store.instant(option[0], at)
        if first is not None:
            parts.append(first)
            parts.extend(f for t in option[1:] if (f := store.instant(t, at)) is not None)
            break
    parts.extend(f for t in SHORT_TERM_DEBT_TAGS if (f := store.instant(t, at)) is not None)
    if not parts:
        return None
    newest = max(parts, key=lambda f: (f.filed, f.accession))
    return _fact_value(
        L.TOTAL_DEBT,
        newest,
        year,
        period,
        value=sum(f.value for f in parts),
        tag="+".join(f.tag for f in parts),
    )


def _instant_value(
    store: _Store, item: LineItem, at: date, year: int, period: str
) -> FactValue | None:
    if item is L.TOTAL_DEBT:
        return _total_debt_at(store, at, year, period)
    for tag in TAGS[item]:
        f = store.instant(tag, at)
        if f is not None:
            return _fact_value(item, f, year, period)
    return None


def _annual_values(store: _Store, years: list[FiscalYear]) -> dict[LineItem, dict[int, FactValue]]:
    annual: dict[LineItem, dict[int, FactValue]] = {}
    for item in LineItem:
        values: dict[int, FactValue] = {}
        for fy in years:
            if item_kind(item) is ItemKind.INSTANT:
                fact = _instant_value(store, item, fy.end, fy.year, "FY")
            else:
                fact = next(
                    (
                        _fact_value(item, f, fy.year, "FY")
                        for tag in TAGS[item]
                        if (f := store.annual.get(tag, {}).get(fy.end)) is not None
                    ),
                    None,
                )
            if fact is not None:
                values[fy.year] = fact
        annual[item] = values
    return annual


# --- quarters -----------------------------------------------------------------------


def _quarter_number(start_of_year: date, end: date) -> int:
    return max(1, min(4, round((end - start_of_year).days / 91.3)))


def _tag_quarters(
    store: _Store, item: LineItem, tag: str, fy: FiscalYear, annual_fact: RawFact | None
) -> dict[int, FactValue]:
    """Quarters 1-4 of one fiscal year from one tag: reported, or derived from YTD."""
    discrete: dict[int, RawFact] = {}
    ytd: dict[int, RawFact] = {}
    for f in store.durations.get(tag, ()):
        assert f.start is not None
        if f.start < fy.start - START_TOLERANCE or f.end > fy.end + START_TOLERANCE:
            continue
        if _in(f.days, QUARTER_DAYS):
            discrete[_quarter_number(fy.start, f.end)] = f
        elif _near(f.start, fy.start):
            for n, bounds in YTD_DAYS.items():
                if _in(f.days, bounds):
                    ytd[n] = f
    if annual_fact is not None:
        ytd[4] = annual_fact

    quarters: dict[int, FactValue] = {}
    for n in range(1, 5):
        if n in discrete:
            quarters[n] = _fact_value(item, discrete[n], fy.year, f"Q{n}")
            continue
        if item_kind(item) is not ItemKind.FLOW or n not in ytd:
            continue
        earlier = [quarters.get(k) for k in range(1, n)]
        if any(q is None for q in earlier):
            continue
        known = [q for q in earlier if q is not None]
        total = ytd[n]
        derivation = " - ".join([YTD_LABELS[n], *(q.fiscal_period for q in known)])
        quarters[n] = _fact_value(
            item,
            total,
            fy.year,
            f"Q{n}",
            value=total.value - sum(q.value for q in known),
            derivation=derivation,
            start=known[-1].period_end + timedelta(days=1) if known else total.start,
        )
    return quarters


def _quarterly_values(
    store: _Store, years: list[FiscalYear]
) -> dict[LineItem, tuple[FactValue, ...]]:
    # Include the fiscal year in progress, which has 10-Qs but no 10-K yet.
    periods = list(years)
    if years:
        last = years[-1]
        nxt_start = last.end + timedelta(days=1)
        periods.append(FiscalYear(last.year + 1, nxt_start, nxt_start + timedelta(days=371)))

    result: dict[LineItem, tuple[FactValue, ...]] = {}
    for item in LineItem:
        if item_kind(item) is ItemKind.INSTANT:
            continue
        values: list[FactValue] = []
        for fy in periods:
            slots: dict[int, FactValue] = {}
            for tag in TAGS[item]:
                annual_fact = store.annual.get(tag, {}).get(fy.end)
                for n, q in _tag_quarters(store, item, tag, fy, annual_fact).items():
                    slots.setdefault(n, q)
            values.extend(slots[n] for n in sorted(slots))
        result[item] = tuple(values)
    return result


# --- trailing twelve months ---------------------------------------------------------


def _consecutive(quarters: list[FactValue]) -> bool:
    for prev, cur in pairwise(quarters):
        expected = prev.period_end + timedelta(days=1)
        if cur.period_start is None or not _near(cur.period_start, expected):
            return False
    return True


def _ttm_values(
    store: _Store,
    years: list[FiscalYear],
    annual: Mapping[LineItem, Mapping[int, FactValue]],
    quarterly: Mapping[LineItem, tuple[FactValue, ...]],
    warnings: list[str],
) -> dict[LineItem, TtmValue]:
    period_ends = [q.period_end for qs in quarterly.values() for q in qs]
    period_ends += [fy.end for fy in years]
    if not period_ends:
        return {}
    latest_end = max(period_ends)

    ttm: dict[LineItem, TtmValue] = {}
    for item in LineItem:
        kind = item_kind(item)
        if kind is ItemKind.INSTANT:
            value = _latest_instant(store, item)
        elif kind is ItemKind.AVERAGE:
            candidates = [*quarterly.get(item, ()), *annual.get(item, {}).values()]
            latest = max(candidates, key=lambda f: f.period_end, default=None)
            value = TtmValue(latest.value, latest.period_end, (latest,)) if latest else None
        else:
            last4 = list(quarterly.get(item, ()))[-4:]
            ok = len(last4) == 4 and _consecutive(last4)
            value = (
                TtmValue(sum(q.value for q in last4), last4[-1].period_end, tuple(last4))
                if ok
                else None
            )
            if not ok and last4:
                warnings.append(f"TTM {item}: the last 4 quarters are missing or not consecutive")
        if value is None:
            continue
        if value.period_end < latest_end:
            warnings.append(
                f"TTM {item}: latest value ends {value.period_end}, "
                f"before the latest period ({latest_end}); left out"
            )
            continue
        ttm[item] = value
    return ttm


def _latest_instant(store: _Store, item: LineItem) -> TtmValue | None:
    tags = DEBT_TAGS if item is L.TOTAL_DEBT else frozenset(TAGS[item])
    dates = {d for tag in tags for d in store.instants.get(tag, {})}
    if not dates:
        return None
    at = max(dates)
    fact = _instant_value(store, item, at, at.year, "latest")
    return TtmValue(fact.value, at, (fact,)) if fact else None


def _dei_shares(companyfacts: Mapping[str, Any]) -> RawFact | None:
    facts = [
        f
        for f in iter_facts(companyfacts, frozenset({"dei"}))
        if f.tag == DEI_SHARES_TAG and f.unit == "shares"
    ]
    return max(facts, key=lambda f: (f.end, f.filed), default=None)


def _latest_period_end(
    years: list[FiscalYear], quarterly: Mapping[LineItem, tuple[FactValue, ...]]
) -> date | None:
    ends = [q.period_end for qs in quarterly.values() for q in qs] + [fy.end for fy in years]
    return max(ends, default=None)


def _debt_free(
    companyfacts: Mapping[str, Any], years: list[FiscalYear], latest_end: date
) -> TtmValue | None:
    """Zero debt, if the latest 10-K balance sheet and every filing since show none."""
    if not years:
        return None
    year_end = years[-1].end
    raw = list(iter_facts(companyfacts, frozenset({"us-gaap"})))
    balance_sheet = [
        f
        for f in raw
        if f.tag in TAGS[L.EQUITY]
        and f.start is None
        and f.end == year_end
        and f.form in ANNUAL_FORMS
    ]
    if not balance_sheet:
        return None
    for f in raw:
        if (
            f.start is None
            and f.end >= year_end
            and f.value > 0
            and f.unit == "USD"
            and BORROWING_TAG.search(f.tag)
            and not NOT_BORROWING_TAG.search(f.tag)
        ):
            return None
    ten_k = max(balance_sheet, key=lambda f: (f.filed, f.accession))
    fact = _fact_value(
        L.TOTAL_DEBT,
        ten_k,
        years[-1].year,
        "FY",
        value=0.0,
        tag=NO_DEBT_TAG,
        derivation=f"no debt on the 10-K balance sheet for FY ending {year_end}; treated as 0",
    )
    return TtmValue(0.0, latest_end, (fact,))


# --- entry point --------------------------------------------------------------------


def normalize(companyfacts: Mapping[str, Any]) -> NormalizedFinancials:
    warnings: list[str] = []
    cik = int(companyfacts.get("cik", 0))
    name = str(companyfacts.get("entityName", ""))
    if "us-gaap" not in companyfacts.get("facts", {}):
        warnings.append("companyfacts has no us-gaap financial data")

    facts = _usable_facts(companyfacts, warnings)
    store = _build_store(facts + _summed_facts(facts))
    years = _fiscal_years(store)
    if not years and "us-gaap" in companyfacts.get("facts", {}):
        warnings.append("no annual (10-K) periods found")
    annual = _annual_values(store, years)
    quarterly = _quarterly_values(store, years)
    ttm = _ttm_values(store, years, annual, quarterly, warnings)

    latest_end = _latest_period_end(years, quarterly)
    if L.DILUTED_SHARES not in ttm and (dei := _dei_shares(companyfacts)) is not None:
        if latest_end is not None and dei.end < latest_end - DEI_SHARES_MAX_AGE:
            warnings.append(
                f"diluted shares: cover-page shares outstanding are from {dei.end}, "
                f"too old for the latest period ({latest_end}); left out"
            )
        else:
            fallback = _fact_value(L.DILUTED_SHARES, dei, dei.end.year, "latest")
            ttm[L.DILUTED_SHARES] = TtmValue(dei.value, dei.end, (fallback,))
            warnings.append(f"diluted shares: using dei:{DEI_SHARES_TAG} from the cover page")

    if years and L.CASH in ttm and L.ST_INVESTMENTS not in ttm:
        warnings.append("short-term investments not found; treated as 0 in net debt")
    if (
        L.TOTAL_DEBT not in ttm
        and latest_end is not None
        and (zero := _debt_free(companyfacts, years, latest_end)) is not None
    ):
        ttm[L.TOTAL_DEBT] = zero
        warnings.append(f"total debt: {zero.sources[0].derivation}")
    if years and L.TOTAL_DEBT not in ttm:
        warnings.append("total debt not found; net debt is unavailable")

    tags_used = {
        item: tuple(dict.fromkeys(f.xbrl_tag for f in values.values()))
        for item, values in annual.items()
        if values
    }
    return NormalizedFinancials(
        cik=cik,
        entity_name=name,
        fiscal_years=tuple(years),
        annual=annual,
        quarterly=quarterly,
        ttm=ttm,
        warnings=tuple(warnings),
        tags_used=tags_used,
    )
