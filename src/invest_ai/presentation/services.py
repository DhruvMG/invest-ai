"""Everything the Streamlit app reads or runs, behind one small surface.

The app calls only these functions, so its headless test can replace them with
fakes and run without a database, S3 or network.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select

from invest_ai.db import repositories as repo
from invest_ai.db.models import IngestionJob
from invest_ai.ingestion.service import IngestDeps, default_deps
from invest_ai.ingestion.valuation_inputs import NotIngestedError
from invest_ai.presentation.pipeline import PipelineResult, refresh_company
from invest_ai.presentation.view import CompanyView, load_view, researched_companies
from invest_ai.research.llm import AnthropicBackend


@dataclass(frozen=True)
class Match:
    ticker: str
    name: str
    cik: int
    loaded: bool  # financials and a price are already stored


@dataclass(frozen=True)
class JobProgress:
    ticker: str
    step: str | None
    status: str


def make_deps() -> IngestDeps:
    return default_deps()


def list_companies(deps: IngestDeps) -> list[tuple[str, str]]:
    with deps.session_factory() as session:
        return researched_companies(session)


def get_view(deps: IngestDeps, ticker: str, day: date) -> CompanyView | None:
    """None when the ticker has not been ingested."""
    with deps.session_factory() as session:
        try:
            return load_view(session, deps.storage, ticker, day)
        except NotIngestedError:
            return None


def search(deps: IngestDeps, query: str) -> list[Match]:
    """The exact ticker match, or up to 5 name matches to confirm. Raises
    ValueError for an empty query."""
    result = deps.tickers.resolve(query)
    entries = [result.exact] if result.exact else [c.entry for c in result.candidates]
    with deps.session_factory() as session:
        loaded = {
            e.ticker
            for e in entries
            if (c := repo.get_company(session, e.ticker)) is not None
            and repo.latest_market_snapshot(session, c.id) is not None
        }
    return [Match(e.ticker, e.title, e.cik, e.ticker in loaded) for e in entries]


def job_progress(deps: IngestDeps, since: datetime) -> JobProgress | None:
    """The newest ingestion job started since `since` (the company or a peer)."""
    with deps.session_factory() as session:
        job = session.scalars(
            select(IngestionJob)
            .where(IngestionJob.created_at >= since)
            .order_by(IngestionJob.id.desc())
            .limit(1)
        ).first()
        return JobProgress(job.ticker, job.step, job.status) if job else None


def refresh(
    deps: IngestDeps, ticker: str, day: date, on_stage: Callable[[str], None]
) -> PipelineResult:
    """Ingest, value and research (runs in a background thread)."""
    return refresh_company(ticker, deps, AnthropicBackend(), day, on_stage)
