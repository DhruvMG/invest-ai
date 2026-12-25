"""Integration-test fixtures. They run only against TEST_DATABASE_URL."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import boto3
import httpx
import pytest
import respx
from moto import mock_aws
from sqlalchemy import Engine, inspect
from sqlalchemy.orm import Session
from tenacity import wait_none

from invest_ai.config import Settings
from invest_ai.db.session import connect_engine
from invest_ai.ingestion.resolver import TickerDirectory
from invest_ai.ingestion.service import IngestDeps
from invest_ai.sources.fred import OBSERVATIONS_URL, FredClient
from invest_ai.sources.sec_edgar import COMPANYFACTS_URL, SUBMISSIONS_URL, SecClient, TokenBucket
from invest_ai.storage.s3 import S3Storage
from tests.db_guard import UnsafeTestDatabaseError, check_test_database_url
from tests.integration.mocks import (
    AAPL_CIK,
    ARCHIVE,
    BUCKET,
    FIXTURES,
    PEERS,
    TEN_K_HTML,
    Clock,
    FakeMarket,
    peer_submissions,
    submissions,
)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark every test in this folder as `integration`."""
    for item in items:
        if "tests/integration" in item.path.as_posix():
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def test_engine() -> Iterator[Engine]:
    settings = Settings()
    try:
        url = check_test_database_url(settings.test_database_url, settings.database_url)
    except UnsafeTestDatabaseError as exc:
        pytest.exit(str(exc), returncode=1)
    engine = connect_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(test_engine: Engine) -> Iterator[Callable[[], Session]]:
    """Sessions that share one outer transaction, rolled back after the test.

    Code under test may commit: with `create_savepoint`, a commit only releases a
    savepoint, so nothing outlives the test.
    """
    if "companies" not in inspect(test_engine).get_table_names():
        pytest.exit(
            "The test database has no tables. Run the migrations against it first:\n"
            "  $env:DATABASE_URL = $env:TEST_DATABASE_URL; alembic upgrade head",
            returncode=1,
        )
    connection = test_engine.connect()
    outer = connection.begin()

    def factory() -> Session:
        return Session(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )

    yield factory
    outer.rollback()
    connection.close()


@pytest.fixture
def session(session_factory: Callable[[], Session]) -> Iterator[Session]:
    with session_factory() as s:
        yield s


# --- mocked sources for ingest and value tests ------------------------------------

_HTTP = httpx.Client()  # shared: building a client loads the CA bundle, which is slow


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


def _facts(ticker: str) -> Any:
    return json.loads((FIXTURES / f"companyfacts_{ticker}.json").read_text(encoding="utf-8"))


@pytest.fixture
def sec_mock() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        router.get(SUBMISSIONS_URL.format(cik=AAPL_CIK), name="submissions").respond(
            json=submissions()
        )
        router.get(COMPANYFACTS_URL.format(cik=AAPL_CIK), name="companyfacts").respond(
            json=_facts("AAPL")
        )
        router.get(f"{ARCHIVE}/000032019326000100/aapl-10k.htm", name="10k").respond(
            text=TEN_K_HTML
        )
        router.get(
            f"{ARCHIVE}/000032019326000090/0000320193-26-000090-index-headers.html", name="index"
        ).respond(
            text="&lt;DOCUMENT&gt;\n&lt;TYPE&gt;8-K\n&lt;SEQUENCE&gt;1\n&lt;FILENAME&gt;aapl-8k.htm\n"
            "&lt;/DOCUMENT&gt;\n&lt;DOCUMENT&gt;\n&lt;TYPE&gt;EX-99.1\n&lt;SEQUENCE&gt;2\n"
            "&lt;FILENAME&gt;a8-kex991.htm\n&lt;/DOCUMENT&gt;"
        )
        router.get(f"{ARCHIVE}/000032019326000090/a8-kex991.htm", name="ex99").respond(
            text="<p>Apple reports fourth quarter results.</p>"
        )
        router.get(f"{ARCHIVE}/000032019327000010/aapl-10q.htm", name="10q").respond(
            text="<p>PART I</p><p>Item 2. MD&A</p><p>Good quarter.</p>"
        )
        for ticker, (cik, _, _) in PEERS.items():
            router.get(SUBMISSIONS_URL.format(cik=cik), name=f"{ticker}-submissions").respond(
                json=peer_submissions(ticker)
            )
            router.get(COMPANYFACTS_URL.format(cik=cik), name=f"{ticker}-companyfacts").respond(
                json=_facts(ticker)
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
    return IngestDeps(
        session_factory=session_factory,
        sec=SecClient(
            "Test test@example.com", http=_HTTP, limiter=TokenBucket(rate=1e9), wait=wait_none()
        ),
        storage=s3,
        market=FakeMarket(),
        fred=FredClient("test-key", http=_HTTP, wait=wait_none()),
        tickers=TickerDirectory(lambda: tickers, tmp_path / "tickers.json", clock=clock),
        clock=clock,
        heartbeat_seconds=3600,  # never fires during a test
    )
