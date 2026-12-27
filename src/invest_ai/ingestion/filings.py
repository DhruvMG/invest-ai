"""Read the SEC submissions index and choose the documents to ingest.

Per company (SPEC.md "Documents to ingest per company"):
- the last 2 10-Ks and the last 4 10-Qs (primary documents);
- 8-Ks with Item 2.02 from the last 4 quarters: Exhibit 99.1, the press release;
- with no 10-K yet (recently listed): the S-1 and the final prospectus (424B4).
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

ARCHIVES = "https://www.sec.gov/Archives/edgar/data"
EARNINGS_ITEM = "2.02"
EARNINGS_LOOKBACK = timedelta(days=365)
TEN_K_COUNT = 2
TEN_Q_COUNT = 4
PRIMARY_FORMS = frozenset({"10-K", "10-Q", "S-1", "424B4"})
# Annual reports: 10-K for US companies; 20-F and 40-F (Canada) for foreign issuers.
ANNUAL_REPORT_FORMS = frozenset({"10-K", "20-F", "40-F"})
FOREIGN_ANNUAL_FORMS = frozenset({"20-F", "40-F"})
OLDER_PAGES_MAX = 15
OLDER_PAGES_YEARS = 2

HEADER_DOCUMENT = re.compile(
    r"<TYPE>\s*(?P<type>[^\s<]+)\s*<SEQUENCE>\s*\d+\s*<FILENAME>\s*(?P<name>[^\s<]+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CompanyProfile:
    cik: int
    name: str
    tickers: tuple[str, ...]
    exchanges: tuple[str, ...]
    sic: int | None
    sic_description: str | None
    fiscal_year_end: str | None  # "MMDD"


@dataclass(frozen=True)
class Filing:
    accession: str
    form: str
    filed: date
    report_date: date | None
    accepted_at: datetime
    items: str  # 8-K item codes, e.g. "2.02,9.01"
    primary_document: str

    @property
    def item_codes(self) -> tuple[str, ...]:
        return tuple(code.strip() for code in self.items.split(",") if code.strip())


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def parse_submissions(payload: Mapping[str, Any]) -> tuple[CompanyProfile, list[Filing]]:
    sic = str(payload.get("sic") or "")
    profile = CompanyProfile(
        cik=int(payload["cik"]),
        name=str(payload.get("name", "")),
        tickers=tuple(payload.get("tickers") or ()),
        exchanges=tuple(e for e in payload.get("exchanges") or () if e),
        sic=int(sic) if sic.isdigit() else None,
        sic_description=payload.get("sicDescription") or None,
        fiscal_year_end=payload.get("fiscalYearEnd") or None,
    )
    recent = payload.get("filings", {}).get("recent", {})
    filings: list[Filing] = []
    for i, accession in enumerate(recent.get("accessionNumber", [])):
        filed = _date(recent["filingDate"][i])
        accepted = str(recent["acceptanceDateTime"][i]).replace("Z", "+00:00")
        if filed is None:
            continue
        filings.append(
            Filing(
                accession=accession,
                form=recent["form"][i],
                filed=filed,
                report_date=_date(recent["reportDate"][i]),
                accepted_at=datetime.fromisoformat(accepted),
                items=recent["items"][i] or "",
                primary_document=recent["primaryDocument"][i],
            )
        )
    return profile, filings


def foreign_annual_form(filings: Sequence[Filing]) -> str | None:
    """ "20-F" or "40-F" if the latest annual report is a foreign issuer's, else
    None. Foreign issuers are out of scope (SPEC.md); a company with no annual
    report yet (recently listed) is not ruled out here."""
    annual = [f for f in filings if f.form.removesuffix("/A") in ANNUAL_REPORT_FORMS]
    if not annual:
        return None
    form = max(annual, key=lambda f: f.filed).form.removesuffix("/A")
    return form if form in FOREIGN_ANNUAL_FORMS else None


def _count_form(recent: Mapping[str, Any], form: str) -> int:
    return sum(1 for f in recent.get("form", []) if f == form)


def filings_complete(payload: Mapping[str, Any]) -> bool:
    """Whether the payload's filing list holds the 10-Ks and 10-Qs we ingest."""
    recent = payload.get("filings", {}).get("recent", {})
    return _count_form(recent, "10-K") >= TEN_K_COUNT and _count_form(recent, "10-Q") >= TEN_Q_COUNT


def older_filings_pages(payload: Mapping[str, Any], since: date) -> list[str]:
    """Older submissions pages to read, newest first, when the recent list misses
    filings we ingest. Frequent filers (JPM files thousands of 424B2 notes a
    month) push the previous 10-K many pages back. Pages ending before `since`
    are skipped, and at most OLDER_PAGES_MAX are read."""
    if filings_complete(payload):
        return []
    pages = payload.get("filings", {}).get("files") or []
    names = [
        str(page["name"]) for page in pages if (_date(page.get("filingTo")) or date.max) >= since
    ]
    return names[:OLDER_PAGES_MAX]


def merge_older_filings(payload: dict[str, Any], page: Mapping[str, Any]) -> dict[str, Any]:
    """The submissions payload with an older page's 10-K, 10-Q, S-1 and 424B4 rows
    appended to the recent list (only the forms we ingest, to keep it small)."""
    recent = payload["filings"]["recent"]
    keep = [i for i, form in enumerate(page.get("form", [])) if form in PRIMARY_FORMS]
    merged = {
        column: [*values, *(page[column][i] for i in keep)]
        for column, values in recent.items()
        if column in page
    }
    return {**payload, "filings": {**payload["filings"], "recent": merged}}


def _latest(filings: Sequence[Filing], form: str, count: int) -> list[Filing]:
    matching = [f for f in filings if f.form == form]
    return sorted(matching, key=lambda f: f.filed, reverse=True)[:count]


def has_annual_report(filings: Sequence[Filing]) -> bool:
    return any(f.form == "10-K" for f in filings)


def select_primary(filings: Sequence[Filing]) -> list[Filing]:
    """Filings whose primary document is ingested: 10-Ks and 10-Qs, or the
    S-1 and 424B4 for a company with no 10-K yet."""
    chosen = _latest(filings, "10-Q", TEN_Q_COUNT)
    if has_annual_report(filings):
        chosen = _latest(filings, "10-K", TEN_K_COUNT) + chosen
    else:
        chosen = _latest(filings, "S-1", 1) + _latest(filings, "424B4", 1) + chosen
    return chosen


def select_earnings_releases(filings: Sequence[Filing], today: date) -> list[Filing]:
    """8-Ks reporting results of operations (Item 2.02) in the last 12 months."""
    since = today - EARNINGS_LOOKBACK
    return sorted(
        (
            f
            for f in filings
            if f.form == "8-K" and EARNINGS_ITEM in f.item_codes and f.filed >= since
        ),
        key=lambda f: f.filed,
        reverse=True,
    )


def archive_url(cik: int, accession: str, document: str) -> str:
    return f"{ARCHIVES}/{cik}/{accession.replace('-', '')}/{document}"


def headers_url(cik: int, accession: str) -> str:
    """The filing's index headers: every document with its type (EX-99.1, ...)."""
    return archive_url(cik, accession, f"{accession}-index-headers.html")


def find_ex99_1(index_headers: str) -> str | None:
    """The Exhibit 99.1 file named in a filing's index headers. File names are
    arbitrary (e.g. q3fy27pr.htm), so the document type is what identifies it."""
    text = html.unescape(index_headers)
    for match in HEADER_DOCUMENT.finditer(text):
        if match["type"].upper() == "EX-99.1" and match["name"].lower().endswith((".htm", ".html")):
            return match["name"]
    return None
