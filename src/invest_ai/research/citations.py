"""Citation check: every quote must appear in the filing section it names.

1. Whitespace, Unicode quotes and dashes are normalised in both texts.
2. A quote must be an exact substring of the named section after normalisation,
   or match with a fuzzy ratio of at least 95 (minor encoding slips).
3. Claims with no valid citation are removed and counted; a kept claim keeps
   only its valid citations.
4. `citations_valid` is the share of claims kept.

Pure functions: section texts are passed in.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from rapidfuzz import fuzz

FUZZY_MIN_RATIO = 95.0
MIN_QUOTE_CHARS = 8  # shorter quotes match almost anywhere

_TRANSLATE = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u2032": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u2033": '"',
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2015": "-",
        "\u2212": "-",
        "\u00a0": " ",
    }
)
_SPACE = re.compile(r"\s+")

# (accession, section key) -> section text
SectionTexts = Mapping[tuple[str, str], str]


@dataclass(frozen=True)
class Citation:
    accession: str
    section: str
    quote: str


@dataclass(frozen=True)
class Claim:
    claim: str
    citations: tuple[Citation, ...]

    def as_json(self) -> dict[str, Any]:
        return {
            "claim": self.claim,
            "citations": [
                {"accession": c.accession, "section": c.section, "quote": c.quote}
                for c in self.citations
            ],
        }


@dataclass(frozen=True)
class RemovedClaim:
    claim: Claim
    reason: str


@dataclass(frozen=True)
class CheckResult:
    kept: tuple[Claim, ...]
    removed: tuple[RemovedClaim, ...]

    @property
    def total(self) -> int:
        return len(self.kept) + len(self.removed)

    @property
    def citations_valid(self) -> float:
        return 1.0 if self.total == 0 else len(self.kept) / self.total


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(_TRANSLATE)
    return _SPACE.sub(" ", text).strip()


def quote_in_text(quote: str, text: str) -> bool:
    q = normalise(quote)
    if len(q) < MIN_QUOTE_CHARS:
        return False
    t = normalise(text)
    if q in t:
        return True
    return fuzz.partial_ratio(q, t, score_cutoff=FUZZY_MIN_RATIO) >= FUZZY_MIN_RATIO


def _citation_problem(citation: Citation, sections: SectionTexts) -> str | None:
    text = sections.get((citation.accession, citation.section))
    if text is None:
        return f"section {citation.section} of {citation.accession} was not supplied"
    if not quote_in_text(citation.quote, text):
        return f"quote not found in {citation.section} of {citation.accession}"
    return None


def check_claims(claims: Iterable[Claim], sections: SectionTexts) -> CheckResult:
    kept: list[Claim] = []
    removed: list[RemovedClaim] = []
    for claim in claims:
        if not claim.citations:
            removed.append(RemovedClaim(claim, "no citation"))
            continue
        problems = [_citation_problem(c, sections) for c in claim.citations]
        valid = tuple(c for c, p in zip(claim.citations, problems, strict=True) if p is None)
        if valid:
            kept.append(Claim(claim.claim, valid))
        else:
            removed.append(RemovedClaim(claim, next(p for p in problems if p)))
    return CheckResult(tuple(kept), tuple(removed))


def parse_citations(raw: Sequence[Mapping[str, Any]]) -> tuple[Citation, ...]:
    return tuple(
        Citation(str(c.get("accession", "")), str(c.get("section", "")), str(c.get("quote", "")))
        for c in raw
    )


def parse_claims(raw: Sequence[Mapping[str, Any]]) -> list[Claim]:
    return [
        Claim(str(item.get("claim", "")), parse_citations(item.get("citations") or []))
        for item in raw
    ]


def check_items(
    items: Sequence[Mapping[str, Any]], sections: SectionTexts, claim_field: str = "claim"
) -> tuple[list[dict[str, Any]], CheckResult]:
    """Check structured items (a claim plus other fields). Kept items keep only
    their valid citations; the rest of each item is unchanged."""
    claims = [
        Claim(str(item.get(claim_field, "")), parse_citations(item.get("citations") or []))
        for item in items
    ]
    result = check_claims(claims, sections)
    kept_iter = iter(result.kept)
    removed_ids = {id(r.claim) for r in result.removed}
    kept_items = []
    for item, claim in zip(items, claims, strict=True):
        if id(claim) in removed_ids:
            continue
        checked = next(kept_iter)
        kept_items.append({**item, "citations": checked.as_json()["citations"]})
    return kept_items, result


def failure_notes(removed: Iterable[RemovedClaim]) -> str:
    """The failed claims, listed for the one re-run."""
    lines = [f'- "{r.claim.claim}": {r.reason}' for r in removed]
    return "\n".join(lines)
