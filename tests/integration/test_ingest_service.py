"""`ingest` end to end against Postgres, with every source mocked:
SEC and FRED via respx, S3 via moto, Yahoo via a fake. A fake clock drives TTLs.
"""

import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import boto3
import httpx
import pytest
import respx
from moto import mock_aws
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from tenacity import wait_none

from invest_ai.db.models import Document, FinancialFact, IngestionJob, MarketSnapshot
from invest_ai.ingestion.resolver import TickerDirectory
from invest_ai.ingestion.service import IngestDeps, IngestError, ingest, latest_rate_on
from invest_ai.sources.fred import OBSERVATIONS_URL, FredClient
from invest_ai.sources.sec_edgar import COMPANYFACTS_URL, SUBMISSIONS_URL, SecClient, TokenBucket
from invest_ai.sources.yahoo import Dividend, MarketDataError, MonthlyClose, PriceQuote
from invest_ai.storage.s3 import S3Storage

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "sec"
CIK = 320193
BUCKET = "test-bucket"
START = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
HTTP = httpx.Client()
ARCHIVE = f"https://www.sec.gov/Archives/edgar/data/{CIK}"

TEN_K_HTML = (
    "<html><body><p>Item 1. Business</p><p>We make phones.</p>"
    "<p>Item 1A. Risk Factors</p><p>Risks abound.</p>"
    "<p>Item 7. Management's Discussion and Analysis</p><p>Sales rose.</p>"
    "<p>Item 8. Financial Statements</p></body></html>"
)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


class FakeMarket:
    def __init__(self) -> None:
        self.calls = 0
        self.fail = False

    def _hit(self) -> None:
        self.calls += 1
        if self.fail:
            raise MarketDataError("Too Many Requests")

    def quote(self, ticker: str) -> PriceQuote:
        self._hit()
        return PriceQuote(345.67, START, "USD", 14.5e9, 5.0e12)

    def monthly_closes(self, ticker: str, years: int) -> list[MonthlyClose]:
        self._hit()
        closes, value, scale = [], 100.0, 1.5 if ticker != "SPY" else 1.0
        for i in range(72):
            y, m = 2021 + i // 12, i % 12 + 1
            value *= 1 + scale * (0.02 if i % 2 else -0.01)
            closes.append(MonthlyClose(date(y, m, 1), value))
        return closes

    def dividends(self, ticker: str) -> list[Dividend]:
        self._hit()
        return [Dividend(date(2026, 11, 12), 0.27)]


def submissions(extra_10q: bool = False) -> dict[str, Any]:
    rows = [
        ("0000320193-26-000100", "10-K", "2026-10-30", "", "aapl-10k.htm"),
        ("0000320193-26-000090", "8-K", "2026-10-30", "2.02,9.01", "aapl-8k.htm"),
    ]
    if extra_10q:
        rows.append(("0000320193-27-000010", "10-Q", "2027-01-30", "", "aapl-10q.htm"))
    return {
        "cik": str(CIK),
        "name": "Apple Inc.",
        "tickers": ["AAPL"],
        "exchanges": ["Nasdaq"],
        "sic": "3571",
        "sicDescription": "Electronic Computers",
        "fiscalYearEnd": "0926",
        "filings": {
            "recent": {
                "accessionNumber": [r[0] for r in rows],
                "form": [r[1] for r in rows],
                "filingDate": [r[2] for r in rows],
                "reportDate": ["" for _ in rows],
                "acceptanceDateTime": [f"{r[2]}T20:00:00.000Z" for r in rows],
                "items": [r[3] for r in rows],
                "primaryDocument": [r[4] for r in rows],
            }
        },
    }


@pytest.fixture
def s3() -> Iterator[S3Storage]:
    with mock_aws():
        client = boto3.client(
            "s3",
            region_name="ap-southeast-1",
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
        )
        client.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-southeast-1"}
        )
        yield S3Storage(BUCKET, "dev/", client)


@pytest.fixture
def sec_mock() -> Iterator[respx.MockRouter]:
    facts = json.loads((FIXTURES / "companyfacts_AAPL.json").read_text(encoding="utf-8"))
    with respx.mock(assert_all_called=False) as router:
        router.get(SUBMISSIONS_URL.format(cik=CIK), name="submissions").respond(json=submissions())
        router.get(COMPANYFACTS_URL.format(cik=CIK), name="companyfacts").respond(json=facts)
        router.get(f"{ARCHIVE}/000032019326000100/aapl-10k.htm", name="10k").respond(
            text=TEN_K_HTML
        )
        router.get(f"{ARCHIVE}/000032019326000090/index.json", name="index").respond(
            json={"directory": {"item": [{"name": "aapl-8k.htm"}, {"name": "a8-kex991.htm"}]}}
        )
        router.get(f"{ARCHIVE}/000032019326000090/a8-kex991.htm", name="ex99").respond(
            text="<p>Apple reports fourth quarter results.</p>"
        )
        router.get(f"{ARCHIVE}/000032019327000010/aapl-10q.htm", name="10q").respond(
            text="<p>PART I</p><p>Item 2. MD&A</p><p>Good quarter.</p>"
        )
        router.get(OBSERVATIONS_URL, name="fred").respond(
            json={
                "observations": [
                    {"date": "2026-12-18", "value": "4.98"},
                    {"date": "2026-12-22", "value": "5.02"},
                ]
            }
        )
        yield router


@pytest.fixture
def deps(
    session_factory: Callable[[], Session], s3: S3Storage, tmp_path: Path, sec_mock: Any
) -> IngestDeps:
    clock = Clock()
    tickers = json.loads((FIXTURES / "company_tickers.json").read_text(encoding="utf-8"))
    no_wait = TokenBucket(rate=1e9)
    return IngestDeps(
        session_factory=session_factory,
        sec=SecClient("Test test@example.com", http=HTTP, limiter=no_wait, wait=wait_none()),
        storage=s3,
        market=FakeMarket(),
        fred=FredClient("test-key", http=HTTP, wait=wait_none()),
        tickers=TickerDirectory(lambda: tickers, tmp_path / "tickers.json", clock=clock),
        clock=clock,
        heartbeat_seconds=3600,  # never fires during a test
    )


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


def test_storage_failure_fails_the_job_cleanly(deps: IngestDeps, session: Session) -> None:
    def denied(*_: Any, **__: Any) -> Any:
        raise RuntimeError("AccessDenied: PutObject")

    deps.storage.put = denied  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="AccessDenied"):
        ingest("AAPL", deps)

    job = session.scalars(select(IngestionJob).where(IngestionJob.ticker == "AAPL")).one()
    assert job.status == "failed" and "AccessDenied" in (job.error or "")
    assert job.company_id is not None  # the company was saved before the upload failed
