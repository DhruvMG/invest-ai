"""A CompanyView built from the saved fixtures and canned research (no database)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from functools import cache
from pathlib import Path
from typing import Any

from invest_ai.financials.normalized import NormalizedFinancials
from invest_ai.financials.xbrl_mapping import normalize
from invest_ai.presentation.view import AsOf, CompanyView, FilingRef, StoredResearch
from invest_ai.valuation.engine import MarketInputs, PeerData, ValuationInputs, run_valuation

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "sec"
ACC = "0000021344-26-000010"
URL = "https://www.sec.gov/Archives/edgar/data/21344/000002134426000010/ko-20251231.htm"
UNKNOWN_ACC = "0000000000-00-000000"
WHEN = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)


@cache
def financials(ticker: str) -> NormalizedFinancials:
    path = FIXTURES / f"companyfacts_{ticker}.json"
    return normalize(json.loads(path.read_text(encoding="utf-8")))


def cite(quote: str, section: str = "item_1", accession: str = ACC) -> list[dict[str, str]]:
    return [{"quote": quote, "section": section, "accession": accession}]


def stored(kind: str, output: dict[str, Any]) -> StoredResearch:
    return StoredResearch(kind, output, WHEN, "claude-haiku-5-5", "hash")


RESEARCH = {
    "profile": stored(
        "profile",
        {
            "claims": [
                {
                    "claim": "Sells concentrates | syrups.",
                    "topic": "business_model",
                    "citations": cite("Our concentrate operations generate revenue."),
                },
                {
                    "claim": "Operates in 200 countries.",
                    "topic": "geography",
                    "citations": cite("more than 200 countries", accession=UNKNOWN_ACC),
                },
            ],
            "claims_kept": 2,
            "claims_total": 4,
            "badge": "partially verified",
        },
    ),
    "risks": stored(
        "risks",
        {
            "mode": "comparison",
            "changes": [
                {
                    "claim": "New talent risk.",
                    "change": "added",
                    "citations": cite("attract talent", "item_1a"),
                }
            ],
            "claims_kept": 1,
            "claims_total": 1,
            "paragraphs_added": 3,
            "paragraphs_removed": 1,
            "paragraphs_reworded": 2,
        },
    ),
    "themes": stored(
        "themes",
        {
            "findings": [
                {
                    "claim": "Outlook raised.",
                    "kind": "guidance_change",
                    "title": "2026 outlook",
                    "citations": cite("expects growth", "ex99_1"),
                }
            ],
            "sources": [
                {"form": "8-K", "filed": "2026-02-10", "section": "ex99_1", "accession": ACC}
            ],
        },
    ),
    "peers": stored(
        "peers",
        {
            "peers": [
                {
                    "ticker": "PEP",
                    "name": "PEPSICO INC",
                    "reason": "Named competitor.",
                    "sources": ["10-K", "SIC"],
                    "evidence": [],
                    "validated": True,
                    "not_used_because": None,
                },
                {
                    "ticker": "DEO",
                    "name": "DIAGEO PLC",
                    "reason": "Beverages.",
                    "sources": ["SIC"],
                    "evidence": [],
                    "validated": False,
                    "not_used_because": "no XBRL financials",
                },
            ],
            "competitors": [{"name": "PepsiCo, Inc.", "citations": cite("PepsiCo, Inc.")}],
        },
    ),
    "explainer": stored("explainer", {"paragraphs": ["The DCF gave a base value."]}),
}


def market(price: float = 70.0) -> MarketInputs:
    return MarketInputs(
        price=price,
        price_date=date(2026, 12, 24),
        shares_outstanding=None,
        beta=0.6,
        beta_note="Blume-adjusted beta",
        rf=0.045,
        rf_date=date(2026, 12, 22),
    )


def make_view(
    ticker: str = "KO",
    sic: int = 2080,
    research: dict[str, StoredResearch] | None = None,
    explainer_current: bool = True,
    peers: tuple[PeerData, ...] = (),
) -> CompanyView:
    inputs = ValuationInputs(
        ticker=ticker,
        sic=sic,
        financials=financials(ticker),
        market=market(),
        valuation_date=date(2026, 12, 25),
        peers=peers,
    )
    return CompanyView(
        ticker=ticker,
        name="COCA COLA CO" if ticker == "KO" else ticker,
        cik=21344,
        exchange="NYSE",
        sic=sic,
        sic_description="Beverages",
        inputs=inputs,
        run=run_valuation(inputs),
        research=RESEARCH if research is None else research,
        filings={ACC: FilingRef(ACC, "10-K", date(2026, 2, 20), URL)},
        as_of=AsOf(
            date(2026, 12, 24),
            date(2026, 10, 2),
            date(2026, 10, 28),
            date(2026, 12, 22),
            WHEN if research is None or research else None,
        ),
        explainer_current=explainer_current,
    )


def ko_peers() -> tuple[PeerData, ...]:
    # Four copies of fixture companies, priced so the P/E method has 4 valid peers.
    return tuple(
        PeerData(t, financials(src), price, None)
        for t, src, price in [
            ("P1", "AAPL", 250.0),
            ("P2", "NVDA", 180.0),
            ("P3", "AAPL", 220.0),
            ("P4", "NVDA", 160.0),
        ]
    )
