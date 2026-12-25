"""SEC lookups for the peer pipeline: companies by SIC code, public float for
every filer (XBRL frames) and EDGAR full-text search. Parsers are pure; the
fetch functions go through the rate-limited `SecClient`."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlencode

from invest_ai.sources.sec_edgar import SecClient

SIC_URL = "https://www.sec.gov/cgi-bin/browse-edgar"
SIC_PAGE_SIZE = 100
SIC_MAX_PAGES = 10
FRAMES_URL = "https://data.sec.gov/api/xbrl/frames/dei/EntityPublicFloat/USD/CY{year}Q2I.json"
FULL_TEXT_URL = "https://efts.sec.gov/LATEST/search-index"
FULL_TEXT_YEARS = 2

_ATOM = "{http://www.w3.org/2005/Atom}"


def parse_sic_companies(atom: bytes) -> list[int]:
    """CIKs from a browse-edgar company list (Atom output)."""
    root = ET.fromstring(atom)
    ciks = []
    for entry in root.iter(f"{_ATOM}entry"):
        cik = entry.find(f"{_ATOM}content/{_ATOM}company-info/{_ATOM}cik")
        if cik is not None and cik.text and cik.text.strip().isdigit():
            ciks.append(int(cik.text))
    return ciks


def parse_public_float(frames: Mapping[str, Any]) -> dict[int, float]:
    """CIK -> public float (USD) from an XBRL frames payload."""
    return {int(row["cik"]): float(row["val"]) for row in frames.get("data", []) if row.get("val")}


def parse_full_text_filers(payload: Mapping[str, Any], exclude_cik: int) -> list[int]:
    """Filer CIKs from full-text search hits, most hits first, without the company itself."""
    counts: Counter[int] = Counter()
    for hit in payload.get("hits", {}).get("hits", []):
        for cik in hit.get("_source", {}).get("ciks", []):
            if str(cik).isdigit() and int(cik) != exclude_cik:
                counts[int(cik)] += 1
    return [cik for cik, _ in counts.most_common()]


def sic_page_url(sic: int, start: int) -> str:
    query = {
        "action": "getcompany",
        "SIC": f"{sic:04d}",
        "type": "10-K",
        "owner": "include",
        "count": SIC_PAGE_SIZE,
        "start": start,
        "output": "atom",
    }
    return f"{SIC_URL}?{urlencode(query)}"


def full_text_url(name: str, today: date) -> str:
    start = today - timedelta(days=365 * FULL_TEXT_YEARS)
    query = {
        "q": f'"{name}" competitors',
        "forms": "10-K",
        "dateRange": "custom",
        "startdt": start.isoformat(),
        "enddt": today.isoformat(),
    }
    return f"{FULL_TEXT_URL}?{urlencode(query)}"


def companies_by_sic(sec: SecClient, sic: int) -> list[int]:
    ciks: list[int] = []
    for page in range(SIC_MAX_PAGES):
        found = parse_sic_companies(sec.get_bytes(sic_page_url(sic, page * SIC_PAGE_SIZE)))
        ciks.extend(found)
        if len(found) < SIC_PAGE_SIZE:
            break
    return ciks


def public_float(sec: SecClient, today: date) -> dict[int, float]:
    """Public float as of mid last year: the latest frame most filers have reported."""
    return parse_public_float(sec.get_json(FRAMES_URL.format(year=today.year - 1)))


def full_text_filers(sec: SecClient, name: str, exclude_cik: int, today: date) -> list[int]:
    return parse_full_text_filers(sec.get_json(full_text_url(name, today)), exclude_cik)
