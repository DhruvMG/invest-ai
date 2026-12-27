"""The report and app data layer against Postgres: load_view, the explainer check,
the Markdown report and the ingest-value pipeline. SEC, S3 and Yahoo are mocked."""

from datetime import date

import pytest
import respx
from sqlalchemy import update
from sqlalchemy.orm import Session

from invest_ai.db.models import ResearchOutput
from invest_ai.ingestion.service import IngestDeps, ingest
from invest_ai.presentation.markdown import render
from invest_ai.presentation.pipeline import PriceUnavailableError, refresh_company
from invest_ai.presentation.services import search
from invest_ai.presentation.view import load_view, researched_companies, revalue
from invest_ai.research.service import research
from invest_ai.valuation.engine import Overrides
from tests.integration.mocks import FakeMarket
from tests.integration.test_research import ACC, RICH_10K, FakeBackend, research_deps

TODAY = date.today()


@pytest.fixture
def ingested(deps: IngestDeps, sec_mock: respx.MockRouter) -> IngestDeps:
    sec_mock.routes["10k"].respond(text=RICH_10K)
    ingest("AAPL", deps)
    return deps


def test_view_has_research_filings_and_a_current_explainer(
    ingested: IngestDeps,
    session: Session,
) -> None:
    research("AAPL", research_deps(ingested, FakeBackend()))

    view = load_view(session, ingested.storage, "AAPL", TODAY)

    assert set(view.research) == {"profile", "risks", "themes", "peers", "explainer"}
    assert view.filings[ACC].url.startswith("https://www.sec.gov/Archives/edgar/data/320193/")
    assert view.explainer_current
    assert view.as_of.latest_filing is not None and view.as_of.research is not None
    assert researched_companies(session) == [("AAPL", view.name)]

    text = render(view)
    assert "Several methods were tried." in text
    assert "([sec.gov](https://www.sec.gov/Archives/edgar/data/320193/" in text
    assert "partially verified" in text


def test_explainer_for_other_numbers_is_flagged_stale(
    ingested: IngestDeps,
    session: Session,
) -> None:
    research("AAPL", research_deps(ingested, FakeBackend()))
    session.execute(
        update(ResearchOutput).where(ResearchOutput.kind == "explainer").values(input_hash="x")
    )
    session.flush()

    view = load_view(session, ingested.storage, "AAPL", TODAY)

    assert not view.explainer_current
    assert "Several methods were tried." not in render(view)


def test_revalue_changes_values_and_saves_nothing(
    ingested: IngestDeps,
    session: Session,
) -> None:
    research("AAPL", research_deps(ingested, FakeBackend()))
    view = load_view(session, ingested.storage, "AAPL", TODAY)

    adjusted = revalue(view, Overrides(erp=0.07))

    assert adjusted.assumptions.erp.value == 0.07
    assert adjusted.methods != view.run.methods
    assert load_view(session, ingested.storage, "AAPL", TODAY).run.methods == view.run.methods


def test_pipeline_ingests_and_values_without_research(
    deps: IngestDeps, sec_mock: respx.MockRouter, session: Session
) -> None:
    stages: list[str] = []

    result = refresh_company("aapl", deps, None, TODAY, on_stage=stages.append)

    assert stages == ["ingest", "value"]
    assert result.ticker == "AAPL" and result.run_id > 0 and result.research is None
    view = load_view(session, deps.storage, "AAPL", TODAY)
    assert view.research == {} and not view.explainer_current


def test_search_offers_open_only_for_researched_companies(ingested: IngestDeps) -> None:
    # Stored financials and a price (as a peer would have) are not enough:
    # without research the company still needs the access code to load.
    assert search(ingested, "AAPL")[0].loaded is False

    research("AAPL", research_deps(ingested, FakeBackend()))

    assert search(ingested, "AAPL")[0].loaded is True


def test_a_failed_price_fetch_is_explained_plainly(
    deps: IngestDeps, sec_mock: respx.MockRouter
) -> None:
    # On cloud hosts the price service can refuse requests; say so instead of
    # pointing a visitor at a command-line tool.
    market = deps.market
    assert isinstance(market, FakeMarket)
    market.fail = True

    with pytest.raises(PriceUnavailableError, match="No share price for AAPL") as caught:
        refresh_company("AAPL", deps, None, TODAY)

    assert "invest-ai" not in str(caught.value)
    assert "try again later" in str(caught.value)
