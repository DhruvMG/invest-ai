"""FRED: 10-year Treasury yield (series DGS10), as decimals.

If FRED fails, the caller keeps the stored rates; valuation falls back to 0.042
with a warning when there is no rate at all (see valuation.assumptions).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential
from tenacity.wait import wait_base

from invest_ai.config import MissingSettingError, get_settings

OBSERVATIONS_URL = "https://api.stlouisfed.org/fred/series/observations"
SERIES = "DGS10"


class FredError(RuntimeError):
    pass


@dataclass(frozen=True)
class Observation:
    day: date
    value: float  # decimal: 0.0502 = 5.02%


def parse_observations(payload: dict[str, Any]) -> list[Observation]:
    """FRED marks missing days (holidays) with "."; those are skipped."""
    result: list[Observation] = []
    for row in payload.get("observations", []):
        try:
            # Divide as a decimal so "5.02" becomes exactly 0.0502.
            value = float(Decimal(str(row["value"])) / 100)
            result.append(Observation(date.fromisoformat(row["date"]), value))
        except (KeyError, TypeError, ValueError, InvalidOperation):
            continue
    return result


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return isinstance(exc, httpx.TransportError)


class FredClient:
    def __init__(
        self, api_key: str, *, http: httpx.Client | None = None, wait: wait_base | None = None
    ) -> None:
        self._api_key = api_key
        self._http = http or httpx.Client(timeout=30.0)
        self._wait = wait if wait is not None else wait_exponential(multiplier=0.5, max=8)

    @classmethod
    def from_settings(cls) -> FredClient:
        key = get_settings().fred_api_key
        if key is None:
            raise MissingSettingError("FRED_API_KEY is not set. Get a free key from FRED.")
        return cls(key.get_secret_value())

    def observations(self, start: date, series: str = SERIES) -> list[Observation]:
        params = {
            "series_id": series,
            "api_key": self._api_key,
            "file_type": "json",
            "observation_start": start.isoformat(),
        }
        retrying = Retrying(
            retry=retry_if_exception(_is_retryable),
            stop=stop_after_attempt(3),
            wait=self._wait,
            reraise=True,
        )
        try:
            response = retrying(self._get, params)
        except httpx.HTTPError as exc:
            # Never include the URL: it carries the API key.
            raise FredError(f"FRED request for {series} failed: {type(exc).__name__}") from None
        return parse_observations(response.json())

    def _get(self, params: dict[str, str]) -> httpx.Response:
        response = self._http.get(OBSERVATIONS_URL, params=params)
        response.raise_for_status()
        return response

    def close(self) -> None:
        self._http.close()
