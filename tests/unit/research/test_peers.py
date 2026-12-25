import json
import math
from pathlib import Path

from invest_ai.ingestion.resolver import TickerEntry
from invest_ai.research.peers import (
    Candidate,
    apply_ranking,
    first_ticker_by_cik,
    match_name,
    rank_by_size,
    render_candidates,
    short_name,
)
from invest_ai.sources.edgar_search import (
    full_text_url,
    parse_full_text_filers,
    parse_public_float,
    parse_sic_companies,
    sic_page_url,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "sec"
ENTRIES = [
    TickerEntry("PEP", 77476, "PEPSICO INC"),
    TickerEntry("KDP", 1418135, "Keurig Dr Pepper Inc."),
    TickerEntry("MNST", 865752, "Monster Beverage Corp"),
    TickerEntry("GOOGL", 1652044, "Alphabet Inc."),
    TickerEntry("GOOG", 1652044, "Alphabet Inc."),
]


def candidates() -> dict[str, Candidate]:
    return {
        "PEP": Candidate(77476, "PEP", "PEPSICO INC", ["10-K", "SIC"], ["named"]),
        "KDP": Candidate(1418135, "KDP", "Keurig Dr Pepper Inc.", ["SIC"], ["same SIC"]),
    }


def test_short_name_drops_legal_suffixes() -> None:
    assert short_name("COCA COLA CO") == "COCA COLA"
    assert short_name("JPMORGAN CHASE & CO") == "JPMORGAN CHASE"
    assert short_name("Anthropic, PBC") == "Anthropic"
    assert short_name("NVIDIA CORP") == "NVIDIA"


def test_one_listing_per_company() -> None:
    by_cik = first_ticker_by_cik(ENTRIES)
    assert by_cik[1652044].ticker == "GOOGL"


def test_competitor_names_match_tickers_only_when_close() -> None:
    assert match_name("PepsiCo, Inc.", ENTRIES).ticker == "PEP"  # type: ignore[union-attr]
    assert match_name("Keurig Dr Pepper", ENTRIES).ticker == "KDP"  # type: ignore[union-attr]
    assert match_name("Nestle", ENTRIES) is None


def test_rank_by_size_prefers_similar_public_float() -> None:
    floats = {1: 100e9, 2: 10e9, 3: 1e9, 4: 0.0}
    assert rank_by_size([1, 2, 3, 4], floats, target=12e9, limit=2) == [2, 1]
    assert rank_by_size([3, 1, 2], floats, target=None, limit=3) == [1, 2, 3]  # largest first
    assert rank_by_size([4, 5], floats, target=1e9, limit=5) == []  # no float: left out
    assert math.isfinite(abs(math.log(floats[1] / 12e9)))


def test_ranker_cannot_add_a_company_outside_the_candidates() -> None:
    raw = [
        {"ticker": "pep", "reason": "Closest beverage peer.", "sources": ["10-K", "full-text"]},
        {"ticker": "NSRGY", "reason": "Invented.", "sources": ["10-K"]},
        {"ticker": "PEP", "reason": "Duplicate.", "sources": ["10-K"]},
        {"ticker": "KDP", "reason": "Soft drinks.", "sources": []},
    ]

    kept, dropped = apply_ranking(raw, candidates())

    assert [p.ticker for p in kept] == ["PEP", "KDP"]
    assert dropped == ["NSRGY"]
    assert kept[0].sources == ("10-K",)  # a source the candidate doesn't have is dropped
    assert kept[1].sources == ("SIC",)  # none given: the candidate's own sources


def test_candidates_render_one_per_line() -> None:
    text = render_candidates(candidates().values())
    assert text.splitlines()[0] == "- PEP | PEPSICO INC | sources: 10-K, SIC | named"


def test_sic_page_parser() -> None:
    ciks = parse_sic_companies((FIXTURES / "sic_2086.xml").read_bytes())
    assert len(ciks) == 10 and all(isinstance(c, int) for c in ciks)
    assert "SIC=2086" in sic_page_url(2086, 100) and "start=100" in sic_page_url(2086, 100)


def test_public_float_parser() -> None:
    frames = json.loads((FIXTURES / "frames_public_float.json").read_text(encoding="utf-8"))
    floats = parse_public_float(frames)
    assert floats[21344] > 100e9  # Coca-Cola


def test_full_text_filers_exclude_the_company() -> None:
    payload = json.loads((FIXTURES / "full_text_coca_cola.json").read_text(encoding="utf-8"))
    filers = parse_full_text_filers(payload, exclude_cik=21344)
    assert filers and 21344 not in filers
    from datetime import date

    url = full_text_url("COCA COLA", date(2026, 12, 25))
    assert "forms=10-K" in url and "startdt=2024-12-25" in url
