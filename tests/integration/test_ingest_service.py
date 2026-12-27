"""`ingest` end to end against Postgres, with every source mocked:
SEC and FRED via respx, S3 via moto, Yahoo via a fake. A fake clock drives TTLs.
"""

from datetime import date, timedelta
from typing import Any

import pytest
import respx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from invest_ai.db.models import Company, Document, FinancialFact, IngestionJob, MarketSnapshot
from invest_ai.ingestion.service import IngestDeps, IngestError, ingest, latest_rate_on
from invest_ai.ingestion.valuation_inputs import value
from invest_ai.sources.market import FallbackMarketData, MarketDataError
from tests.integration.mocks import FakeMarket, submissions


def total_http_calls(router: respx.MockRouter) -> int:
    return sum(route.call_count for route in router.routes)


def actions(result: Any) -> dict[str, str]:
    return {s.step: s.action for s in result.steps}


def test_first_run_fetches_and_stores_everything(
    deps: IngestDeps, sec_mock: respx.MockRouter, session: Session
) -> None:
    result = ingest("aapl", deps)

    assert set(actions(result).values()) == {"fetched"}
    assert session.scalar(select(func.count()).select_from(FinancialFact)) > 1000
    docs = session.scalars(select(Document).order_by(Document.form)).all()
    assert [(d.form, d.source_url.rsplit("/", 1)[-1]) for d in docs] == [
        ("10-K", "aapl-10k.htm"),
        ("8-K", "a8-kex991.htm"),
    ]
    ten_k = next(d for d in docs if d.form == "10-K")
    assert set(ten_k.sections) == {"item_1", "item_1a", "item_7"}
    text = deps.storage.get(ten_k.text_uri or "").decode()
    risk = ten_k.sections["item_1a"]
    assert text[risk["start"] : risk["end"]].startswith("Item 1A. Risk Factors")
    snap = session.scalars(select(MarketSnapshot)).one()
    assert snap.price == 345.67
    assert snap.beta_raw is not None and abs(snap.beta_raw - 1.5) < 0.01
    assert latest_rate_on(session, date(2026, 12, 25)) == (date(2026, 12, 22), 0.0502)
    job = session.get(IngestionJob, result.job_id)
    assert job is not None and job.status == "done" and job.company_id == result.company_id


def test_second_run_within_ttl_makes_no_requests(
    deps: IngestDeps, sec_mock: respx.MockRouter
) -> None:
    ingest("AAPL", deps)
    http_calls = total_http_calls(sec_mock)
    market = deps.market
    assert isinstance(market, FakeMarket)
    market_calls = market.calls

    deps.clock.now += timedelta(hours=1)  # type: ignore[attr-defined]
    second = ingest("AAPL", deps)

    assert set(actions(second).values()) == {"cached"}
    assert total_http_calls(sec_mock) == http_calls
    assert market.calls == market_calls
    assert not second.fetched_anything


def test_after_two_days_only_short_ttl_data_is_refetched(
    deps: IngestDeps, sec_mock: respx.MockRouter
) -> None:
    ingest("AAPL", deps)
    deps.clock.now += timedelta(days=2)  # type: ignore[attr-defined]

    result = ingest("AAPL", deps)

    assert actions(result) == {
        "resolve": "fetched",  # the 24-hour ticker cache expired
        "filing list": "fetched",
        "financials": "cached",  # 7-day TTL, no new 10-K/10-Q
        "documents": "cached",
        "risk-free rate": "fetched",
        "price history": "cached",  # 7-day TTL
        "price": "fetched",
    }
    assert sec_mock["companyfacts"].call_count == 1


def test_new_10q_refetches_financials_within_ttl(
    deps: IngestDeps, sec_mock: respx.MockRouter
) -> None:
    ingest("AAPL", deps)
    sec_mock["submissions"].respond(json=submissions(extra_10q=True))
    deps.clock.now += timedelta(days=2)  # type: ignore[attr-defined]

    result = ingest("AAPL", deps)

    assert actions(result)["financials"] == "fetched"
    assert actions(result)["documents"] == "fetched"
    assert sec_mock["companyfacts"].call_count == 2
    assert sec_mock["10q"].call_count == 1


def test_refresh_ignores_ttls_but_not_stored_documents(
    deps: IngestDeps, sec_mock: respx.MockRouter
) -> None:
    ingest("AAPL", deps)

    result = ingest("AAPL", deps, refresh=True)

    assert actions(result)["financials"] == "fetched"
    assert actions(result)["documents"] == "cached"  # filings never change
    assert sec_mock["10k"].call_count == 1


def test_yahoo_failure_keeps_going_with_a_warning(deps: IngestDeps, session: Session) -> None:
    market = deps.market
    assert isinstance(market, FakeMarket)
    market.fail = True

    result = ingest("AAPL", deps)

    assert actions(result)["price"] == "failed"
    assert any("no stored price" in w for w in result.warnings)
    job = session.get(IngestionJob, result.job_id)
    assert job is not None and job.status == "done"


def test_unknown_ticker_fails_the_job(deps: IngestDeps, session: Session) -> None:
    with pytest.raises(IngestError, match="not a known ticker"):
        ingest("NOPE123", deps)

    job = session.scalars(select(IngestionJob).where(IngestionJob.ticker == "NOPE123")).one()
    assert job.status == "failed" and "not a known ticker" in (job.error or "")


def test_a_foreign_company_stops_at_the_filing_list(
    deps: IngestDeps, sec_mock: respx.MockRouter, session: Session
) -> None:
    payload = submissions()
    payload["filings"]["recent"]["form"] = ["20-F", "6-K"]
    sec_mock["submissions"].respond(json=payload)

    with pytest.raises(IngestError, match="files 20-F annual reports as a foreign company"):
        ingest("AAPL", deps)

    assert sec_mock["companyfacts"].call_count == 0
    assert session.scalar(select(func.count()).select_from(Company)) == 0
    job = session.scalars(select(IngestionJob).where(IngestionJob.ticker == "AAPL")).one()
    assert job.status == "failed" and "Only US companies" in (job.error or "")


def test_storage_failure_fails_the_job_cleanly(deps: IngestDeps, session: Session) -> None:
    def denied(*_: Any, **__: Any) -> Any:
        raise RuntimeError("AccessDenied: PutObject")

    deps.storage.put = denied  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="AccessDenied"):
        ingest("AAPL", deps)

    job = session.scalars(select(IngestionJob).where(IngestionJob.ticker == "AAPL")).one()
    assert job.status == "failed" and "AccessDenied" in (job.error or "")
    assert job.company_id is not None  # the company was saved before the upload failed


class RefusingMarket(FakeMarket):
    """Yahoo as seen from a cloud server: every call is refused."""

    def __init__(self) -> None:
        super().__init__()
        self.fail = True


def test_tiingo_supplies_the_price_when_yahoo_refuses(
    deps: IngestDeps, sec_mock: respx.MockRouter, session: Session
) -> None:
    tiingo = FakeMarket()
    tiingo.source = "tiingo"
    deps.market = FallbackMarketData([("yahoo", RefusingMarket()), ("tiingo", tiingo)])

    result = ingest("AAPL", deps)

    assert actions(result)["price"] == "fetched"
    snap = session.scalars(select(MarketSnapshot)).one()
    assert snap.price_source == "tiingo"
    assert snap.beta_note is not None and snap.beta_note.endswith("prices from Tiingo")
    run, _ = value("AAPL", deps, date(2026, 12, 25))
    assert run.assumptions_sources["price"].startswith("Tiingo ")


def test_both_sources_failing_names_each_reason(
    deps: IngestDeps, sec_mock: respx.MockRouter
) -> None:
    deps.market = FallbackMarketData([("yahoo", RefusingMarket()), ("tiingo", RefusingMarket())])

    result = ingest("AAPL", deps)

    assert actions(result)["price"] == "failed"
    price_warning = next(w for w in result.warnings if w.startswith("price:"))
    assert "Yahoo: Too Many Requests" in price_warning
    assert "Tiingo: Too Many Requests" in price_warning


def test_spy_history_is_fetched_once_for_all_companies(
    deps: IngestDeps, sec_mock: respx.MockRouter
) -> None:
    market = deps.market
    assert isinstance(market, FakeMarket)
    sec_mock.get(url__regex=r"/Archives/edgar/data/21344/.+").respond(
        text="<p>Item 1. Business</p>"
    )

    ingest("AAPL", deps)
    ingest("KO", deps)

    assert market.history_tickers.count("SPY") == 1
    assert market.history_tickers.count("AAPL") == market.history_tickers.count("KO") == 1


def test_peers_get_a_price_but_no_history(deps: IngestDeps, sec_mock: respx.MockRouter) -> None:
    market = deps.market
    assert isinstance(market, FakeMarket)

    result = ingest("KO", deps, include_documents=False)

    assert actions(result)["price"] == "fetched"
    assert actions(result)["price history"] == "skipped"
    assert market.history_tickers == []


def test_beta_is_worked_out_from_stored_history_when_the_price_is_new(
    deps: IngestDeps, sec_mock: respx.MockRouter, session: Session
) -> None:
    # Yahoo returned the history but refused the price, so no snapshot held the beta.
    market = deps.market
    assert isinstance(market, FakeMarket)
    real_quote = market.quote

    def refuse(ticker: str) -> Any:
        raise MarketDataError("Too Many Requests")

    market.quote = refuse  # type: ignore[method-assign]
    ingest("AAPL", deps)
    assert session.scalars(select(MarketSnapshot)).all() == []

    # The next day the history is still fresh (7 days), and the price comes through.
    market.quote = real_quote  # type: ignore[method-assign]
    deps.clock.now += timedelta(days=1)  # type: ignore[attr-defined]
    result = ingest("AAPL", deps)

    assert actions(result)["price history"] == "cached"
    snap = session.scalars(select(MarketSnapshot)).one()
    assert snap.beta_raw is not None and abs(snap.beta_raw - 1.5) < 0.01
    assert snap.beta_note is not None and snap.beta_note.endswith("prices from Yahoo")
