"""Tiingo client, mocked with respx: parsing, auth header, errors and retries."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from tenacity import wait_none

from invest_ai.ingestion.beta import beta_from_closes
from invest_ai.sources.market import MarketDataError
from invest_ai.sources.tiingo import PRICES_URL, TiingoMarketData, parse_history, parse_quote

HTTP = httpx.Client()  # shared: building a client loads the CA bundle, which is slow
URL = PRICES_URL.format(ticker="wen")


def client() -> TiingoMarketData:
    return TiingoMarketData("test-key", http=HTTP, wait=wait_none())


def row(day: str, close: float, adj: float, div: float = 0.0) -> dict[str, object]:
    return {"date": f"{day}T00:00:00.000Z", "close": close, "adjClose": adj, "divCash": div}


DAILY = [
    row("2026-10-30", 10.0, 9.5),
    row("2026-11-03", 10.2, 9.7),
    row("2026-11-14", 10.1, 9.6, div=0.14),
    row("2026-11-28", 10.4, 10.0),
    row("2026-12-24", 9.71, 9.71),
]


def test_history_keeps_each_months_last_close_and_the_dividends() -> None:
    closes, dividends = parse_history(DAILY)

    assert [(c.month, c.close) for c in closes] == [
        (date(2026, 10, 1), 9.5),
        (date(2026, 11, 1), 10.0),  # Nov 28, the last trading day in the data
        (date(2026, 12, 1), 9.71),
    ]
    assert [(d.paid, d.amount) for d in dividends] == [(date(2026, 11, 14), 0.14)]


def test_history_skips_rows_without_a_date_or_close() -> None:
    closes, _ = parse_history([{"close": 1.0}, {"date": "2026-12-01", "adjClose": None}])

    assert closes == []


def test_quote_is_the_latest_unadjusted_close() -> None:
    price, as_of = parse_quote(list(reversed(DAILY)))

    assert price == 9.71
    assert as_of == datetime(2026, 12, 24, tzinfo=UTC)


def test_quote_without_rows_fails() -> None:
    with pytest.raises(MarketDataError, match="no price"):
        parse_quote([])


@respx.mock
def test_quote_request_sends_the_key_in_a_header_not_the_url() -> None:
    route = respx.get(URL).respond(json=[DAILY[-1]])

    quote = client().quote("WEN")

    assert (quote.price, quote.source, quote.shares_outstanding) == (9.71, "tiingo", None)
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Token test-key"
    assert "test-key" not in str(request.url)


@respx.mock
def test_history_request_asks_for_six_years() -> None:
    route = respx.get(URL).respond(json=DAILY)

    history = client().history("WEN", 6)

    assert history.source == "tiingo" and len(history.closes) == 3
    start = date.fromisoformat(route.calls.last.request.url.params["startDate"])
    assert start.day == 1 and datetime.now(UTC).year - start.year == 6


@respx.mock
def test_rate_limit_is_not_retried() -> None:
    route = respx.get(URL).respond(429)

    with pytest.raises(MarketDataError, match="HTTP 429, rate limit reached"):
        client().quote("WEN")
    assert route.call_count == 1


@respx.mock
def test_server_errors_are_retried() -> None:
    route = respx.get(URL).mock(side_effect=[httpx.Response(502), httpx.Response(200, json=DAILY)])

    assert client().history("WEN", 6).closes
    assert route.call_count == 2


@respx.mock
def test_unknown_ticker_and_bad_replies_fail_cleanly() -> None:
    respx.get(URL).respond(404, json={"detail": "Error: Ticker 'WEN' not found"})
    with pytest.raises(MarketDataError, match="HTTP 404, unknown ticker"):
        client().quote("WEN")

    respx.get(URL).respond(json={"detail": "unexpected"})
    with pytest.raises(MarketDataError, match="unexpected response"):
        client().history("WEN", 6)


@respx.mock
def test_error_messages_never_contain_the_key() -> None:
    respx.get(URL).respond(401)

    with pytest.raises(MarketDataError) as caught:
        client().quote("WEN")

    assert "the API key was refused" in str(caught.value)
    assert "test-key" not in str(caught.value)


# --- recorded replies (scripts/record_fixtures.py --tiingo) -------------------------

RECORDED = Path(__file__).resolve().parents[2] / "fixtures" / "tiingo"


def recorded(name: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = json.loads(
        (RECORDED / f"prices_KO_{name}.json").read_text(encoding="utf-8")
    )
    return rows


def test_recorded_latest_row_gives_the_price() -> None:
    price, as_of = parse_quote(recorded("latest"))

    assert price == 94.07
    assert as_of == datetime(2026, 12, 24, tzinfo=UTC)


def test_recorded_history_gives_six_years_of_months_and_quarterly_dividends() -> None:
    closes, dividends = parse_history(recorded("history"))

    assert len(closes) >= 72  # 60 monthly returns need 61+ months
    assert [c.month for c in closes] == sorted({c.month for c in closes})
    assert all(c.close > 0 for c in closes)
    assert closes[-1].month == date(2026, 12, 1)
    # KO pays quarterly: about 4 a year over 6 years.
    assert 22 <= len(dividends) <= 26
    assert all(0 < d.amount < 1 for d in dividends)


def test_recorded_history_gives_a_sensible_beta_against_itself() -> None:
    closes, _ = parse_history(recorded("history"))

    beta = beta_from_closes(closes, closes, date(2026, 12, 27))

    assert beta.raw is not None and abs(beta.raw - 1.0) < 1e-9
