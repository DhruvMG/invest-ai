"""Name/ticker resolution (SPEC.md "Name/ticker resolution").

1. An exact ticker match (case-insensitive) is returned as the answer.
2. Otherwise the top 5 fuzzy matches on company name are returned with scores.
3. The caller must confirm one: the resolver never picks a fuzzy match itself.
4. company_tickers.json is cached locally for 24 hours.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz, process, utils

from invest_ai.config import get_settings
from invest_ai.sources.sec_edgar import SecClient

CACHE_TTL = timedelta(hours=24)
MAX_CANDIDATES = 5


@dataclass(frozen=True)
class TickerEntry:
    ticker: str
    cik: int
    title: str


@dataclass(frozen=True)
class Candidate:
    entry: TickerEntry
    score: float  # 0-100


@dataclass(frozen=True)
class Resolution:
    query: str
    exact: TickerEntry | None
    candidates: tuple[Candidate, ...] = ()

    @property
    def needs_confirmation(self) -> bool:
        """True unless the query matched a ticker exactly."""
        return self.exact is None


def parse_tickers(payload: Mapping[str, Any]) -> list[TickerEntry]:
    return [
        TickerEntry(ticker=str(row["ticker"]).upper(), cik=int(row["cik_str"]), title=row["title"])
        for row in payload.values()
    ]


def _normalise_ticker(text: str) -> str:
    return text.strip().upper().replace(".", "-")  # SEC writes BRK-B, people type BRK.B


def resolve(query: str, entries: Sequence[TickerEntry], limit: int = MAX_CANDIDATES) -> Resolution:
    if not query.strip():
        raise ValueError("enter a company name or ticker")
    wanted = _normalise_ticker(query)
    for entry in entries:
        if entry.ticker == wanted:
            return Resolution(query=query, exact=entry)

    matches = process.extract(
        query,
        [e.title for e in entries],
        scorer=fuzz.WRatio,
        processor=utils.default_process,
        limit=limit,
    )
    candidates = tuple(Candidate(entries[i], round(score, 1)) for _, score, i in matches)
    return Resolution(query=query, exact=None, candidates=candidates)


class TickerDirectory:
    """company_tickers.json with a local file cache that expires after 24 hours."""

    def __init__(
        self,
        fetch: Callable[[], dict[str, Any]],
        cache_path: Path,
        *,
        ttl: timedelta = CACHE_TTL,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._fetch = fetch
        self._cache_path = cache_path
        self._ttl = ttl
        self._clock = clock
        self.last_call_fetched = False  # whether the last lookup went to the SEC

    def entries(self, refresh: bool = False) -> list[TickerEntry]:
        cached = None if refresh else self._read_cache()
        self.last_call_fetched = cached is None
        if cached is not None:
            return parse_tickers(cached)
        payload = self._fetch()
        self._write_cache(payload)
        return parse_tickers(payload)

    def resolve(self, query: str) -> Resolution:
        return resolve(query, self.entries())

    def _read_cache(self) -> dict[str, Any] | None:
        try:
            cache = json.loads(self._cache_path.read_text(encoding="utf-8"))
            fetched_at = datetime.fromisoformat(cache["fetched_at"])
            data = cache["data"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if self._clock() - fetched_at >= self._ttl or not isinstance(data, dict):
            return None
        return data

    def _write_cache(self, payload: dict[str, Any]) -> None:
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache = {"fetched_at": self._clock().isoformat(), "data": payload}
        self._cache_path.write_text(json.dumps(cache), encoding="utf-8")


def default_directory(client: SecClient) -> TickerDirectory:
    """The SEC ticker list, cached under CACHE_DIR."""
    path = get_settings().cache_dir / "sec" / "company_tickers.json"
    return TickerDirectory(client.company_tickers, path)
