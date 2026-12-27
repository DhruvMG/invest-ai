"""Record SEC fixtures for offline tests. Run once, by hand, with SEC_USER_AGENT set:

    python scripts/record_fixtures.py

Writes to tests/fixtures/sec/:
- company_tickers.json: the 5 demo companies plus the first 300 listed entries.
- companyfacts_{TICKER}.json: each demo company's companyfacts, trimmed to the
  tags the XBRL mapping reads, plus borrowing-like tags (all units kept, so unit
  filtering is tested too).

Makes 6 SEC requests through the rate-limited client.

    python scripts/record_fixtures.py --search

Records only the peer-search fixtures (3 requests):
- sic_2086.xml: the first page of companies with SIC 2086 (KO's), first 10 entries.
- frames_public_float.json: public float, trimmed to CIKs in company_tickers.json.
- full_text_coca_cola.json: full-text search hits for KO, first 10.

    python scripts/record_fixtures.py --peers

Records only companyfacts for peers that exercise XBRL fallbacks (3 requests):
AVGO (ProfitLoss net income, summed D&A) and COKE (stale cover-page shares).

    python scripts/record_fixtures.py --tiingo

Records Tiingo replies for KO (2 requests, needs TIINGO_API_KEY) to
tests/fixtures/tiingo/: the latest daily row and 6 years of daily history,
trimmed to the fields the client reads. The key is sent in a header and never
written to the fixtures.
"""

from __future__ import annotations

import argparse
import json
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from typing import Any

from invest_ai.financials.xbrl_mapping import (
    BORROWING_TAG,
    DEBT_TAGS,
    DEI_SHARES_TAG,
    PART_TAGS,
    TAGS,
)
from invest_ai.sources.edgar_search import FRAMES_URL, full_text_url, sic_page_url
from invest_ai.sources.sec_edgar import SecClient
from invest_ai.sources.tiingo import PRICES_URL, TiingoMarketData

DEMO_TICKERS = ("AAPL", "KO", "JPM", "NVDA", "ANT")
PEER_TICKERS = ("AVGO", "COKE")
EXTRA_TICKER_ROWS = 300
OUT_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "sec"
TIINGO_DIR = OUT_DIR.parent / "tiingo"
TIINGO_TICKER = "KO"
TIINGO_FIELDS = ("date", "close", "adjClose", "divCash")

KEEP = {
    "us-gaap": {t for tags in TAGS.values() for t in tags} | DEBT_TAGS | PART_TAGS,
    "dei": {DEI_SHARES_TAG},
}


def keep(taxonomy: str, tag: str, tags: set[str]) -> bool:
    # Borrowing-like tags decide whether "no debt" counts as zero, so keep them all.
    return tag in tags or (taxonomy == "us-gaap" and BORROWING_TAG.search(tag) is not None)


def trim_companyfacts(payload: dict[str, Any]) -> dict[str, Any]:
    facts = payload.get("facts", {})
    kept = {
        taxonomy: {tag: body for tag, body in facts[taxonomy].items() if keep(taxonomy, tag, tags)}
        for taxonomy, tags in KEEP.items()
        if taxonomy in facts
    }
    return {"cik": payload.get("cik"), "entityName": payload.get("entityName"), "facts": kept}


def trim_tickers(payload: dict[str, Any]) -> dict[str, Any]:
    rows = list(payload.values())
    keep = rows[:EXTRA_TICKER_ROWS] + [r for r in rows if r["ticker"] in DEMO_TICKERS]
    unique = {r["ticker"]: r for r in keep}
    return {str(i): row for i, row in enumerate(unique.values())}


def write(name: str, payload: dict[str, Any]) -> None:
    path = OUT_DIR / name
    path.write_text(
        json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"
    )
    print(f"wrote {path.relative_to(OUT_DIR.parents[2])} ({path.stat().st_size / 1e3:,.0f} kB)")


SEARCH_ENTRIES = 10
SEARCH_DAY = date(2026, 12, 25)
ATOM = "http://www.w3.org/2005/Atom"


def trim_atom(atom: bytes, keep: int) -> bytes:
    ET.register_namespace("", ATOM)
    root = ET.fromstring(atom)
    for entry in root.findall(f"{{{ATOM}}}entry")[keep:]:
        root.remove(entry)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def record_search(client: SecClient) -> None:
    sic = trim_atom(client.get_bytes(sic_page_url(2086, 0)), SEARCH_ENTRIES)
    (OUT_DIR / "sic_2086.xml").write_bytes(sic)
    print(f"wrote sic_2086.xml ({len(sic) / 1e3:,.0f} kB)")

    tickers = json.loads((OUT_DIR / "company_tickers.json").read_text(encoding="utf-8"))
    known = {int(r["cik_str"]) for r in tickers.values()}
    frames = client.get_json(FRAMES_URL.format(year=SEARCH_DAY.year - 1))
    frames["data"] = [row for row in frames["data"] if int(row["cik"]) in known]
    write("frames_public_float.json", frames)

    hits = client.get_json(full_text_url("Coca-Cola", SEARCH_DAY))
    hits["hits"]["hits"] = hits["hits"]["hits"][:SEARCH_ENTRIES]
    hits.pop("aggregations", None)
    write("full_text_coca_cola.json", hits)


def record_tiingo() -> None:
    """Uses the client's own request code, so the fixtures match what it receives."""
    client = TiingoMarketData.from_settings()
    url = PRICES_URL.format(ticker=TIINGO_TICKER.lower())
    today = date.today()
    start = today.replace(year=today.year - 6, day=1)
    TIINGO_DIR.mkdir(parents=True, exist_ok=True)
    for name, params in (("latest", {}), ("history", {"startDate": start.isoformat()})):
        rows = client._get(url, params).json()
        trimmed = [{k: r.get(k) for k in TIINGO_FIELDS} for r in rows]
        path = TIINGO_DIR / f"prices_{TIINGO_TICKER}_{name}.json"
        path.write_text(json.dumps(trimmed, indent=1) + "\n", encoding="utf-8")
        print(f"wrote {path.name}: {len(trimmed)} rows")
    client.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--search", action="store_true", help="record peer-search fixtures only")
    parser.add_argument("--peers", action="store_true", help="record peer companyfacts only")
    parser.add_argument("--tiingo", action="store_true", help="record Tiingo price fixtures only")
    args = parser.parse_args()
    if args.tiingo:
        record_tiingo()
        return
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with SecClient.from_settings() as client:
        if args.search:
            record_search(client)
            return
        tickers = client.company_tickers()
        ciks = {r["ticker"]: int(r["cik_str"]) for r in tickers.values()}
        if not args.peers:
            write("company_tickers.json", trim_tickers(tickers))
        for ticker in PEER_TICKERS if args.peers else DEMO_TICKERS:
            facts = client.companyfacts(ciks[ticker])
            write(f"companyfacts_{ticker}.json", trim_companyfacts(facts))


if __name__ == "__main__":
    main()
