"""Resolver: exact tickers, fuzzy names (never auto-picked), 24-hour cache."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from invest_ai.ingestion.resolver import TickerDirectory, parse_tickers, resolve

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "company_tickers.json"


@pytest.fixture(scope="module")
def payload() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return data


@pytest.fixture(scope="module")
def entries(payload: dict[str, Any]) -> list[Any]:
    return parse_tickers(payload)


@pytest.mark.parametrize("query", ["AAPL", "aapl", " Aapl "])
def test_exact_ticker_match_is_case_insensitive(query: str, entries: list[Any]) -> None:
    result = resolve(query, entries)

    assert result.exact is not None
    assert (result.exact.ticker, result.exact.cik) == ("AAPL", 320193)
    assert result.needs_confirmation is False


def test_anthropic_ticker(entries: list[Any]) -> None:
    result = resolve("ANT", entries)

    assert result.exact is not None
    assert result.exact.title == "Anthropic, PBC"


def test_fuzzy_name_returns_five_options_and_picks_none(entries: list[Any]) -> None:
    result = resolve("coca cola", entries)

    assert result.exact is None
    assert result.needs_confirmation is True
    assert len(result.candidates) == 5
    assert result.candidates[0].entry.ticker == "KO"
    scores = [c.score for c in result.candidates]
    assert scores == sorted(scores, reverse=True)


def test_company_name_is_not_treated_as_exact(entries: list[Any]) -> None:
    result = resolve("Apple", entries)

    assert result.exact is None
    assert result.candidates[0].entry.ticker == "AAPL"


def test_class_share_dot_notation() -> None:
    entries = parse_tickers({"0": {"cik_str": 1067983, "ticker": "BRK-B", "title": "BERKSHIRE"}})

    result = resolve("brk.b", entries)

    assert result.exact is not None and result.exact.ticker == "BRK-B"


def test_empty_query_is_rejected(entries: list[Any]) -> None:
    with pytest.raises(ValueError, match="company name or ticker"):
        resolve("  ", entries)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def test_tickers_are_cached_for_24_hours(tmp_path: Path, payload: dict[str, Any]) -> None:
    calls: list[int] = []

    def fetch() -> dict[str, Any]:
        calls.append(1)
        return payload

    clock = Clock()
    directory = TickerDirectory(fetch, tmp_path / "sec" / "tickers.json", clock=clock)

    directory.resolve("AAPL")
    clock.now += timedelta(hours=23, minutes=59)
    directory.resolve("KO")
    assert len(calls) == 1

    clock.now += timedelta(minutes=1)
    directory.resolve("JPM")
    assert len(calls) == 2


def test_cache_survives_a_new_directory_object(tmp_path: Path, payload: dict[str, Any]) -> None:
    calls: list[int] = []

    def fetch() -> dict[str, Any]:
        calls.append(1)
        return payload

    clock = Clock()
    path = tmp_path / "tickers.json"
    TickerDirectory(fetch, path, clock=clock).entries()
    TickerDirectory(fetch, path, clock=clock).entries()

    assert len(calls) == 1


def test_refresh_and_corrupt_cache_refetch(tmp_path: Path, payload: dict[str, Any]) -> None:
    calls: list[int] = []

    def fetch() -> dict[str, Any]:
        calls.append(1)
        return payload

    path = tmp_path / "tickers.json"
    directory = TickerDirectory(fetch, path, clock=Clock())
    directory.entries()
    directory.entries(refresh=True)
    path.write_text("not json", encoding="utf-8")
    directory.entries()

    assert len(calls) == 3
