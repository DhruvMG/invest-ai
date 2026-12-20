"""Record SEC fixtures for offline tests. Run once, by hand, with SEC_USER_AGENT set:

    python scripts/record_fixtures.py

Writes to tests/fixtures/sec/:
- company_tickers.json: the 5 demo companies plus the first 300 listed entries.
- companyfacts_{TICKER}.json: each demo company's companyfacts, trimmed to the
  tags the XBRL mapping reads (all units kept, so unit filtering is tested too).

Makes 6 SEC requests through the rate-limited client.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from invest_ai.financials.xbrl_mapping import DEBT_TAGS, DEI_SHARES_TAG, TAGS
from invest_ai.sources.sec_edgar import SecClient

DEMO_TICKERS = ("AAPL", "KO", "JPM", "NVDA", "ANT")
EXTRA_TICKER_ROWS = 300
OUT_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "sec"

KEEP = {
    "us-gaap": {t for tags in TAGS.values() for t in tags} | DEBT_TAGS,
    "dei": {DEI_SHARES_TAG},
}


def trim_companyfacts(payload: dict[str, Any]) -> dict[str, Any]:
    facts = payload.get("facts", {})
    kept = {
        taxonomy: {tag: body for tag, body in facts[taxonomy].items() if tag in tags}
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


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with SecClient.from_settings() as client:
        tickers = client.company_tickers()
        write("company_tickers.json", trim_tickers(tickers))
        ciks = {r["ticker"]: int(r["cik_str"]) for r in tickers.values()}
        for ticker in DEMO_TICKERS:
            facts = client.companyfacts(ciks[ticker])
            write(f"companyfacts_{ticker}.json", trim_companyfacts(facts))


if __name__ == "__main__":
    main()
