"""Flatten SEC companyfacts JSON into `RawFact` records. No filtering beyond
shape checks: period rules and tag priority live in `financials.xbrl_mapping`.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any


@dataclass(frozen=True)
class RawFact:
    taxonomy: str  # "us-gaap", "dei", ...
    tag: str
    unit: str  # "USD", "shares", "USD/shares", ...
    value: float
    start: date | None  # None for instants
    end: date
    form: str
    filed: date
    accession: str

    @property
    def days(self) -> int | None:
        return None if self.start is None else (self.end - self.start).days


def iter_facts(
    companyfacts: Mapping[str, Any], taxonomies: frozenset[str] | None = None
) -> Iterator[RawFact]:
    """Every well-formed fact in the payload; rows missing a field are skipped."""
    for taxonomy, tags in companyfacts.get("facts", {}).items():
        if taxonomies is not None and taxonomy not in taxonomies:
            continue
        for tag, body in tags.items():
            for unit, rows in body.get("units", {}).items():
                for row in rows:
                    fact = _parse_row(taxonomy, tag, unit, row)
                    if fact is not None:
                        yield fact


def _parse_row(taxonomy: str, tag: str, unit: str, row: Mapping[str, Any]) -> RawFact | None:
    try:
        start = row.get("start")
        return RawFact(
            taxonomy=taxonomy,
            tag=tag,
            unit=unit,
            value=float(row["val"]),
            start=date.fromisoformat(start) if start else None,
            end=date.fromisoformat(row["end"]),
            form=str(row["form"]),
            filed=date.fromisoformat(row["filed"]),
            accession=str(row["accn"]),
        )
    except (KeyError, TypeError, ValueError):
        return None
