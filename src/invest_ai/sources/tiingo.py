"""Tiingo end-of-day prices: the fallback when Yahoo refuses a request.

Two requests per ticker at most: the latest daily row (the price) and the daily
history (monthly adjusted closes and dividends from the same reply). Tiingo
has no shares outstanding; the valuation takes shares from SEC filings.

The free plan allows about 50 requests an hour, so a 429 is not retried: it
becomes a `MarketDataError` and the caller keeps stored data. The API key goes
in a header, never in the URL, so it can't leak into error messages or logs.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import httpx
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential
from tenacity.wait import wait_base

from invest_ai.config import MissingSettingError, get_settings
from invest_ai.sources.market import (
    Dividend,
    MarketDataError,
    MonthlyClose,
    PriceHistory,
    PriceQuote,
)

PRICES_URL = "https://api.tiingo.com/tiingo/daily/{ticker}/prices"
SOURCE = "tiingo"


def _float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result else None  # drop NaN


def _day(row: dict[str, Any]) -> date | None:
    try:
        return datetime.fromisoformat(str(row["date"]).replace("Z", "+00:00")).date()
    except (KeyError, ValueError):
        return None


def parse_history(rows: list[dict[str, Any]]) -> tuple[list[MonthlyClose], list[Dividend]]:
    """Daily rows to one adjusted close per month (the month's last trading day,
    labelled with the month's first day, as Yahoo does) and the dividends paid."""
    last_in_month: dict[date, tuple[date, float]] = {}
    dividends: list[Dividend] = []
    for row in rows:
        day = _day(row)
        if day is None:
            continue
        close = _float(row.get("adjClose"))
        month = day.replace(day=1)
        if close is not None and (month not in last_in_month or day > last_in_month[month][0]):
            last_in_month[month] = (day, close)
        cash = _float(row.get("divCash"))
        if cash:
            dividends.append(Dividend(day, cash))
    closes = [MonthlyClose(month, close) for month, (_, close) in sorted(last_in_month.items())]
    return closes, sorted(dividends, key=lambda d: d.paid)


def parse_quote(rows: list[dict[str, Any]]) -> tuple[float, datetime]:
    """The latest row's unadjusted close and its date (midnight UTC)."""
    dated = [(day, row) for row in rows if (day := _day(row)) is not None]
    if not dated:
        raise MarketDataError("no price in the response")
    day, row = max(dated, key=lambda pair: pair[0])
    price = _float(row.get("close"))
    if price is None:
        raise MarketDataError("no price in the response")
    return price, datetime(day.year, day.month, day.day, tzinfo=UTC)


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500
    return isinstance(exc, httpx.TransportError)


def _reason(exc: httpx.HTTPError) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        known = {401: "the API key was refused", 404: "unknown ticker", 429: "rate limit reached"}
        return f"HTTP {code}" + (f", {known[code]}" if code in known else "")
    return type(exc).__name__


class TiingoMarketData:
    def __init__(
        self, api_key: str, *, http: httpx.Client | None = None, wait: wait_base | None = None
    ) -> None:
        self._headers = {"Authorization": f"Token {api_key}", "Content-Type": "application/json"}
        self._http = http or httpx.Client(timeout=30.0)
        self._wait = wait if wait is not None else wait_exponential(multiplier=0.5, max=8)

    @classmethod
    def from_settings(cls) -> TiingoMarketData:
        key = get_settings().tiingo_api_key
        if key is None:
            raise MissingSettingError("TIINGO_API_KEY is not set. Get a free key from Tiingo.")
        return cls(key.get_secret_value())

    def quote(self, ticker: str) -> PriceQuote:
        rows = self._rows(ticker, {}, "price")
        try:
            price, as_of = parse_quote(rows)
        except MarketDataError as exc:
            raise MarketDataError(f"price for {ticker} unavailable: {exc}") from None
        return PriceQuote(
            price=price,
            as_of=as_of,
            currency=None,
            shares_outstanding=None,
            market_cap=None,
            source=SOURCE,
        )

    def history(self, ticker: str, years: int) -> PriceHistory:
        today = datetime.now(UTC).date()
        start = today.replace(year=today.year - years, day=1)
        rows = self._rows(ticker, {"startDate": start.isoformat()}, "price history")
        closes, dividends = parse_history(rows)
        if not closes:
            raise MarketDataError(f"price history for {ticker} unavailable: empty response")
        return PriceHistory(closes, dividends, SOURCE)

    def _rows(self, ticker: str, params: dict[str, str], what: str) -> list[dict[str, Any]]:
        retrying = Retrying(
            retry=retry_if_exception(_is_retryable),
            stop=stop_after_attempt(3),
            wait=self._wait,
            reraise=True,
        )
        try:
            response = retrying(self._get, PRICES_URL.format(ticker=ticker.lower()), params)
            payload = response.json()
        except httpx.HTTPError as exc:
            raise MarketDataError(f"{what} for {ticker} unavailable: {_reason(exc)}") from None
        except ValueError:
            raise MarketDataError(f"{what} for {ticker} unavailable: not JSON") from None
        if not isinstance(payload, list):
            raise MarketDataError(f"{what} for {ticker} unavailable: unexpected response")
        return [row for row in payload if isinstance(row, dict)]

    def _get(self, url: str, params: dict[str, str]) -> httpx.Response:
        response = self._http.get(url, params=params, headers=self._headers)
        response.raise_for_status()
        return response

    def close(self) -> None:
        self._http.close()
