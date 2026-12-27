"""Choosing documents from the SEC submissions index."""

from datetime import date
from typing import Any

from invest_ai.ingestion.filings import (
    archive_url,
    filings_complete,
    find_ex99_1,
    foreign_annual_form,
    headers_url,
    merge_older_filings,
    older_filings_pages,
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


def annual_form_of(*forms: tuple[str, str]) -> str | None:
    """forms: (form, filing date)."""
    _, filings = parse_submissions(
        submissions(*((f"a{i}", form, day, "") for i, (form, day) in enumerate(forms)))
    )
    return foreign_annual_form(filings)


def test_a_20f_filer_is_a_foreign_company() -> None:
    assert annual_form_of(("6-K", "2026-11-20"), ("20-F", "2026-07-30")) == "20-F"


def test_a_40f_filer_is_a_foreign_company() -> None:
    assert annual_form_of(("40-F/A", "2026-04-02"), ("6-K", "2026-11-20")) == "40-F"


def test_a_10k_filer_is_not_foreign() -> None:
    assert annual_form_of(("10-K", "2026-10-30"), ("10-Q", "2026-08-01")) is None


def test_a_recently_listed_company_without_annual_reports_is_not_foreign() -> None:
    assert annual_form_of(("S-1", "2026-10-26"), ("424B4", "2026-11-19")) is None


def test_the_latest_annual_report_decides_when_a_company_switched() -> None:
    assert annual_form_of(("20-F", "2024-07-30"), ("10-K", "2026-02-28")) is None
    assert annual_form_of(("10-K", "2024-02-28"), ("20-F", "2026-07-30")) == "20-F"


def test_urls() -> None:
    assert archive_url(320193, "0000320193-26-000100", "a.htm") == (
        "https://www.sec.gov/Archives/edgar/data/320193/000032019326000100/a.htm"
    )
    assert headers_url(1, "0000000001-26-000001").endswith(
        "/000000000126000001/0000000001-26-000001-index-headers.html"
    )


def headers(*docs: tuple[str, str]) -> str:
    """Index headers as the SEC serves them: the SGML tags are HTML-escaped."""
    blocks = "".join(
        f"&lt;DOCUMENT&gt;\n&lt;TYPE&gt;{t}\n&lt;SEQUENCE&gt;{i}\n&lt;FILENAME&gt;{n}\n"
        f"&lt;DESCRIPTION&gt;{t}\n&lt;/DOCUMENT&gt;\n"
        for i, (t, n) in enumerate(docs, start=1)
    )
    return (
        f"<html><body><pre>&lt;SEC-HEADER&gt;...&lt;/SEC-HEADER&gt;\n{blocks}</pre></body></html>"
    )


def test_find_exhibit_99_1_by_document_type() -> None:
    nvda = headers(
        ("8-K", "nvda-20261117.htm"), ("EX-99.1", "q3fy27pr.htm"), ("EX-99.2", "q3fy27cfo.htm")
    )
    ko = headers(("8-K", "ko-20261027.htm"), ("EX-99.1", "a2026q3earningsreleaseex-9.htm"))

    assert find_ex99_1(nvda) == "q3fy27pr.htm"
    assert find_ex99_1(ko) == "a2026q3earningsreleaseex-9.htm"
    assert find_ex99_1(headers(("8-K", "a.htm"), ("EX-99.2", "b.htm"))) is None
    assert find_ex99_1(headers(("EX-99.1", "release.pdf"))) is None


def test_older_pages_read_when_recent_list_misses_a_10k() -> None:
    frequent = submissions(
        ("k1", "10-K", "2026-02-13", ""),
        *((f"q{i}", "10-Q", f"2026-0{i}-01", "") for i in range(1, 5)),
        *((f"n{i}", "424B2", "2026-03-01", "") for i in range(3)),
    )
    frequent["filings"]["files"] = [
        {"name": "p1.json", "filingFrom": "2025-11-24", "filingTo": "2025-12-22"},
        {"name": "p2.json", "filingFrom": "2025-01-02", "filingTo": "2025-11-21"},
        {"name": "p3.json", "filingFrom": "2023-01-02", "filingTo": "2024-12-01"},
    ]

    assert older_filings_pages(ESTABLISHED, date(2024, 12, 25)) == []  # complete already
    # p3 ends before the two-year cut-off
    assert older_filings_pages(frequent, date(2024, 12, 25)) == ["p1.json", "p2.json"]

    no_10k = submissions(("n9", "424B2", "2025-12-01", ""))["filings"]["recent"]
    merged = merge_older_filings(frequent, no_10k)
    assert not filings_complete(merged)

    older = submissions(
        ("n8", "424B2", "2025-03-01", ""),
        ("k0", "10-K", "2025-02-14", ""),
    )["filings"]["recent"]
    merged = merge_older_filings(merged, older)
    _, filings = parse_submissions(merged)

    assert filings_complete(merged)
    assert [f.accession for f in select_primary(filings)][:2] == ["k1", "k0"]
    assert {"n8", "n9"}.isdisjoint(f.accession for f in filings)  # only forms we ingest
