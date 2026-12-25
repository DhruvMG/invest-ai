"""Choosing documents from the SEC submissions index."""

from datetime import date
from typing import Any

from invest_ai.ingestion.filings import (
    archive_url,
    find_ex99_1,
    index_url,
    parse_submissions,
    select_earnings_releases,
    select_primary,
)


def submissions(*rows: tuple[str, str, str, str]) -> dict[str, Any]:
    """rows: (accession, form, filing date, items)."""
    return {
        "cik": "320193",
        "name": "Apple Inc.",
        "tickers": ["AAPL"],
        "exchanges": ["Nasdaq"],
        "sic": "3571",
        "sicDescription": "Electronic Computers",
        "fiscalYearEnd": "0926",
        "filings": {
            "recent": {
                "accessionNumber": [r[0] for r in rows],
                "form": [r[1] for r in rows],
                "filingDate": [r[2] for r in rows],
                "reportDate": ["" for _ in rows],
                "acceptanceDateTime": [f"{r[2]}T20:00:00.000Z" for r in rows],
                "items": [r[3] for r in rows],
                "primaryDocument": [f"{r[0]}.htm" for r in rows],
            }
        },
    }


ESTABLISHED = submissions(
    ("k1", "10-K", "2026-10-30", ""),
    ("k2", "10-K", "2025-10-31", ""),
    ("k3", "10-K", "2024-11-01", ""),
    ("q1", "10-Q", "2026-08-01", ""),
    ("q2", "10-Q", "2026-05-02", ""),
    ("q3", "10-Q", "2026-01-31", ""),
    ("q4", "10-Q", "2025-08-02", ""),
    ("q5", "10-Q", "2025-05-03", ""),
    ("e1", "8-K", "2026-10-30", "2.02,9.01"),
    ("e2", "8-K", "2026-07-31", "2.02,9.01"),
    ("e3", "8-K", "2025-10-30", "2.02,9.01"),  # more than 12 months ago
    ("o1", "8-K", "2026-09-01", "5.02"),
    ("a1", "10-K/A", "2026-11-15", ""),
)


def test_parse_profile() -> None:
    profile, filings = parse_submissions(ESTABLISHED)

    assert (profile.cik, profile.sic, profile.fiscal_year_end) == (320193, 3571, "0926")
    assert profile.exchanges == ("Nasdaq",)
    assert len(filings) == 13
    assert filings[0].accepted_at.tzinfo is not None


def test_last_two_10ks_and_four_10qs() -> None:
    _, filings = parse_submissions(ESTABLISHED)

    chosen = [f.accession for f in select_primary(filings)]

    assert chosen == ["k1", "k2", "q1", "q2", "q3", "q4"]


def test_earnings_8ks_from_last_twelve_months() -> None:
    _, filings = parse_submissions(ESTABLISHED)

    chosen = [f.accession for f in select_earnings_releases(filings, date(2026, 12, 25))]

    assert chosen == ["e1", "e2"]


def test_recently_listed_company_gets_s1_and_prospectus() -> None:
    _, filings = parse_submissions(
        submissions(
            ("s1", "S-1", "2026-10-26", ""),
            ("s1a", "S-1/A", "2026-11-10", ""),
            ("p1", "424B4", "2026-11-19", ""),
            ("x1", "8-K", "2026-11-25", "1.01,9.01"),
        )
    )

    assert [f.accession for f in select_primary(filings)] == ["s1", "p1"]


def test_urls() -> None:
    assert archive_url(320193, "0000320193-26-000100", "a.htm") == (
        "https://www.sec.gov/Archives/edgar/data/320193/000032019326000100/a.htm"
    )
    assert index_url(1, "0000000001-26-000001").endswith("/000000000126000001/index.json")


def test_find_exhibit_99_1() -> None:
    def index(*names: str) -> dict[str, Any]:
        return {"directory": {"item": [{"name": n} for n in names]}}

    assert find_ex99_1(index("aapl-20261030.htm", "aapl-20261030xex991.htm", "R1.htm")) == (
        "aapl-20261030xex991.htm"
    )
    assert find_ex99_1(index("a8-k.htm", "ex99-1.htm", "ex99-2.htm")) == "ex99-1.htm"
    assert find_ex99_1(index("q3exhibit991.htm")) == "q3exhibit991.htm"
    assert find_ex99_1(index("ex99-10.htm", "ex99-2.htm")) is None
    assert find_ex99_1(index("ex991.pdf")) is None
