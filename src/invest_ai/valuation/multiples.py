"""Trailing peer multiples: P/E, EV/EBITDA, EV/Sales and P/B."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

import numpy as np

from invest_ai.valuation.assumptions import ValuationDefaults
from invest_ai.valuation.types import CompanyInputs, MethodName, MethodResult


class Multiple(StrEnum):
    PE = "pe"
    EV_EBITDA = "ev_ebitda"
    EV_SALES = "ev_sales"
    PB = "pb"


LABELS = {
    Multiple.PE: "P/E",
    Multiple.EV_EBITDA: "EV/EBITDA",
    Multiple.EV_SALES: "EV/Sales",
    Multiple.PB: "P/B",
}

METRIC_NAMES = {
    Multiple.PE: "TTM diluted EPS",
    Multiple.EV_EBITDA: "TTM EBITDA",
    Multiple.EV_SALES: "TTM revenue",
    Multiple.PB: "book value per share",
}

NEGATIVE_BOOK_REASON = "negative book value, often from large buybacks"


@dataclass(frozen=True)
class PeerMultiple:
    ticker: str
    value: float | None


@dataclass(frozen=True)
class FilteredPeers:
    kept: tuple[PeerMultiple, ...]
    dropped_missing: tuple[PeerMultiple, ...]
    dropped_non_positive: tuple[PeerMultiple, ...]
    dropped_outliers: tuple[PeerMultiple, ...]


def filter_peer_multiples(peers: Sequence[PeerMultiple], iqr_k: float) -> FilteredPeers:
    """Drop missing and non-positive values, then values outside the IQR fences."""
    missing = tuple(p for p in peers if p.value is None)
    non_positive = tuple(p for p in peers if p.value is not None and p.value <= 0)
    positive = [p for p in peers if p.value is not None and p.value > 0]
    if not positive:
        return FilteredPeers((), missing, non_positive, ())

    values = [p.value for p in positive if p.value is not None]
    q1, q3 = (float(q) for q in np.percentile(values, [25, 75]))
    low_fence, high_fence = q1 - iqr_k * (q3 - q1), q3 + iqr_k * (q3 - q1)
    kept = tuple(p for p in positive if p.value is not None and low_fence <= p.value <= high_fence)
    outliers = tuple(p for p in positive if p not in kept)
    return FilteredPeers(kept, missing, non_positive, outliers)


def _company_metric(kind: Multiple, company: CompanyInputs) -> float | None:
    return {
        Multiple.PE: company.eps_ttm,
        Multiple.EV_EBITDA: company.ebitda_ttm,
        Multiple.EV_SALES: company.revenue_ttm,
        Multiple.PB: company.book_value_per_share,
    }[kind]


def implied_price(kind: Multiple, multiple: float, company: CompanyInputs) -> float:
    """Convert a peer multiple into a price per share for this company."""
    metric = _company_metric(kind, company)
    if metric is None:
        raise ValueError(f"{METRIC_NAMES[kind]} is not available")
    if kind in (Multiple.PE, Multiple.PB):
        return multiple * metric
    return (multiple * metric - company.net_debt) / company.diluted_shares


def _peer_rows(filtered: FilteredPeers, order: Sequence[PeerMultiple]) -> list[dict[str, object]]:
    status = {id(p): "kept" for p in filtered.kept}
    status.update({id(p): "missing" for p in filtered.dropped_missing})
    status.update({id(p): "non_positive" for p in filtered.dropped_non_positive})
    status.update({id(p): "outlier" for p in filtered.dropped_outliers})
    return [{"ticker": p.ticker, "multiple": p.value, "status": status[id(p)]} for p in order]


def multiple_method(
    kind: Multiple,
    peers: Sequence[PeerMultiple],
    company: CompanyInputs,
    defaults: ValuationDefaults | None = None,
) -> MethodResult:
    """Low/base/high = 25th/50th/75th percentile of peer multiples, as prices."""
    d = defaults or ValuationDefaults()
    method = MethodName(f"peer_{kind.value}")
    metric = _company_metric(kind, company)
    if metric is None:
        return MethodResult.not_applicable(method, f"{METRIC_NAMES[kind]} is not available")
    if metric <= 0:
        reason = (
            NEGATIVE_BOOK_REASON if kind is Multiple.PB else f"{METRIC_NAMES[kind]} is not positive"
        )
        return MethodResult.not_applicable(method, reason)

    filtered = filter_peer_multiples(peers, d.iqr_k)
    if len(filtered.kept) < d.min_peers:
        return MethodResult.not_applicable(
            method,
            f"insufficient peers: {len(filtered.kept)} with a valid {LABELS[kind]}, "
            f"need at least {d.min_peers}",
        )

    kept_values = [p.value for p in filtered.kept if p.value is not None]
    percentiles = [float(q) for q in np.percentile(kept_values, [25, 50, 75])]
    low, base, high = (implied_price(kind, m, company) for m in percentiles)
    return MethodResult(
        method=method,
        status="ok",
        low=low,
        base=base,
        high=high,
        details={
            "percentiles": percentiles,
            "peers": _peer_rows(filtered, peers),
            "dropped_outliers": [p.ticker for p in filtered.dropped_outliers],
        },
    )
