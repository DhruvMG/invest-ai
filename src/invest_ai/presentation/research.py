"""Research outputs as cited items, with links to the filings on sec.gov."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from invest_ai.presentation.view import FilingRef, StoredResearch

TITLES = {
    "profile": "Business profile",
    "peers": "Peers",
    "risks": "Risk-factor changes",
    "themes": "Management themes",
    "explainer": "Valuation explained",
}
ITEM_KEYS = {"profile": ("claims",), "risks": ("changes", "risks"), "themes": ("findings",)}
STALE_EXPLAINER = (
    "The explanation on file was written for an earlier valuation and no longer matches "
    "these numbers, so it is not shown. Running research again refreshes it."
)
CHANGE_LABELS = {"added": "New", "removed": "Removed", "reworded": "Reworded"}


def section_label(key: str) -> str:
    """item_1a -> Item 1A; ex99_1 -> Exhibit 99.1; anything else as written."""
    if m := re.fullmatch(r"item_(\d+)([a-z]?)", key):
        return f"Item {m.group(1)}{m.group(2).upper()}"
    if m := re.fullmatch(r"ex(\d+)_(\d+)", key):
        return f"Exhibit {m.group(1)}.{m.group(2)}"
    return key.replace("_", " ")


def _humanise(value: str) -> str:
    return value.replace("_", " ").capitalize()


@dataclass(frozen=True)
class CitedSource:
    quote: str
    section: str
    accession: str
    form: str | None
    filed: date | None
    url: str | None

    @property
    def label(self) -> str:
        where = section_label(self.section)
        if self.form and self.filed:
            return f"{self.form} filed {self.filed:%Y-%m-%d}, {where}"
        return f"filing {self.accession}, {where}"


@dataclass(frozen=True)
class ResearchItem:
    label: str  # topic, change type or theme kind
    title: str | None
    text: str
    sources: tuple[CitedSource, ...]


@dataclass(frozen=True)
class PeerRow:
    ticker: str
    name: str
    reason: str
    sources: tuple[str, ...]
    evidence: tuple[str, ...]
    validated: bool
    not_used_because: str | None


def cited(
    citations: Sequence[Mapping[str, Any]], filings: Mapping[str, FilingRef]
) -> tuple[CitedSource, ...]:
    out = []
    for c in citations:
        ref = filings.get(str(c.get("accession", "")))
        out.append(
            CitedSource(
                quote=str(c.get("quote", "")),
                section=str(c.get("section", "")),
                accession=str(c.get("accession", "")),
                form=ref.form if ref else None,
                filed=ref.filed if ref else None,
                url=ref.url if ref else None,
            )
        )
    return tuple(out)


def _label(kind: str, item: Mapping[str, Any]) -> str:
    if kind == "risks" and item.get("change"):
        return CHANGE_LABELS.get(str(item["change"]), _humanise(str(item["change"])))
    for key in ("topic", "kind"):
        if item.get(key):
            return _humanise(str(item[key]))
    return ""


def items(stored: StoredResearch, filings: Mapping[str, FilingRef]) -> list[ResearchItem]:
    """Profile claims, risk changes or theme findings, each with its sources."""
    out: list[ResearchItem] = []
    for key in ITEM_KEYS.get(stored.kind, ()):
        for item in stored.output.get(key, []):
            out.append(
                ResearchItem(
                    label=_label(stored.kind, item),
                    title=item.get("title") or None,
                    text=str(item.get("claim", "")),
                    sources=cited(item.get("citations", []), filings),
                )
            )
    return out


def competitors(stored: StoredResearch, filings: Mapping[str, FilingRef]) -> list[ResearchItem]:
    """Competitors the company names in its own filings."""
    return [
        ResearchItem(
            "Named competitor", None, str(c.get("name", "")), cited(c["citations"], filings)
        )
        for c in stored.output.get("competitors", [])
        if c.get("citations")
    ]


def peer_rows(stored: StoredResearch) -> list[PeerRow]:
    return [
        PeerRow(
            ticker=str(p.get("ticker", "")),
            name=str(p.get("name", "")),
            reason=str(p.get("reason", "")),
            sources=tuple(p.get("sources", [])),
            evidence=tuple(p.get("evidence", [])),
            validated=bool(p.get("validated")),
            not_used_because=p.get("not_used_because"),
        )
        for p in stored.output.get("peers", [])
    ]


def badge(stored: StoredResearch) -> str | None:
    """'partially verified' when under 80% of claims passed the citation check."""
    value = stored.output.get("badge")
    return str(value) if value else None


def citation_summary(stored: StoredResearch) -> str | None:
    kept, total = stored.output.get("claims_kept"), stored.output.get("claims_total")
    if kept is None or not total:
        return None
    return f"{kept} of {total} claims passed the citation check"


def risk_summary(stored: StoredResearch) -> str | None:
    out = stored.output
    if out.get("mode") != "comparison":
        return None
    return (
        f"Compared with the previous 10-K: {out.get('paragraphs_added', 0)} paragraphs added, "
        f"{out.get('paragraphs_removed', 0)} removed, "
        f"{out.get('paragraphs_reworded', 0)} reworded."
    )
