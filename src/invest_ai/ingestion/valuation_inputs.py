"""Read stored data into the valuation engine's inputs, and save its runs.

Valuation is pure computation over stored data: `invest-ai value` never calls the
SEC. Financials are normalised again from the latest raw companyfacts payload in
S3 (raw payloads are kept for this), which also gives TTM values.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from invest_ai.db import repositories as repo
from invest_ai.db.models import Company, Peer, ValuationRunRow
from invest_ai.financials.normalized import NormalizedFinancials
from invest_ai.financials.xbrl_mapping import normalize
from invest_ai.ingestion.service import (
    RF_SERIES,
    SOURCE_COMPANYFACTS,
    IngestDeps,
    ingest,
)
from invest_ai.sources.market import source_label
from invest_ai.storage.s3 import S3Storage
from invest_ai.valuation.engine import (
    MarketInputs,
    Overrides,
    PeerData,
    ValuationInputs,
    ValuationRun,
    assumptions_json,
    run_valuation,
)
from invest_ai.version import code_version


class NotIngestedError(RuntimeError):
    """The ticker has not been ingested (or has no stored price)."""


def _company(session: Session, ticker: str) -> Company:
    company = repo.get_company(session, ticker)
    if company is None:
        raise NotIngestedError(
            f"{ticker.upper()} has not been ingested; run `invest-ai ingest {ticker.upper()}`"
        )
    return company


def load_financials(session: Session, storage: S3Storage, company: Company) -> NormalizedFinancials:
    row = repo.latest_raw_payload(session, company.id, SOURCE_COMPANYFACTS)
    if row is None:
        raise NotIngestedError(f"{company.ticker} has no stored financials; run `invest-ai ingest`")
    return normalize(json.loads(storage.get(row.storage_uri)))


def load_market(session: Session, company: Company, valuation_date: date) -> MarketInputs:
    snapshot = repo.latest_market_snapshot(session, company.id)
    if snapshot is None:
        raise NotIngestedError(f"{company.ticker} has no stored price; run `invest-ai ingest`")
    rate = repo.risk_free_rate_on(session, RF_SERIES, valuation_date)
    quoted = snapshot.quoted_at or snapshot.as_of
    return MarketInputs(
        price=snapshot.price,
        price_date=quoted.date(),
        shares_outstanding=snapshot.shares_outstanding,
        beta=snapshot.beta_adjusted,
        beta_note=snapshot.beta_note,
        beta_is_default=snapshot.beta_adjusted is not None and snapshot.beta_raw is None,
        rf=rate.value if rate else None,
        rf_date=rate.observation_date if rate else None,
        price_source=source_label(snapshot.price_source),
    )


def _peer_data(session: Session, storage: S3Storage, company: Company) -> PeerData:
    snapshot = repo.latest_market_snapshot(session, company.id)
    return PeerData(
        ticker=company.ticker,
        financials=load_financials(session, storage, company),
        price=snapshot.price if snapshot else None,
        shares_outstanding=snapshot.shares_outstanding if snapshot else None,
    )


def stored_peers(session: Session, company: Company) -> list[Company]:
    """Validated peers saved by the research step, best first."""
    rows = session.execute(
        select(Company)
        .join(Peer, Peer.peer_company_id == Company.id)
        .where(Peer.company_id == company.id, Peer.validated.is_(True))
        .order_by(Peer.rank)
    )
    return list(rows.scalars())


def load_inputs(
    session: Session,
    storage: S3Storage,
    ticker: str,
    valuation_date: date,
    overrides: Overrides | None = None,
    peer_tickers: Sequence[str] | None = None,
) -> tuple[Company, ValuationInputs]:
    company = _company(session, ticker)
    peers = (
        [_company(session, t) for t in peer_tickers]
        if peer_tickers is not None
        else stored_peers(session, company)
    )
    inputs = ValuationInputs(
        ticker=company.ticker,
        sic=company.sic,
        financials=load_financials(session, storage, company),
        market=load_market(session, company, valuation_date),
        valuation_date=valuation_date,
        peers=tuple(_peer_data(session, storage, p) for p in peers if p.id != company.id),
        overrides=overrides or Overrides(),
    )
    return company, inputs


def save_run(session: Session, company_id: int, run: ValuationRun) -> ValuationRunRow:
    row = ValuationRunRow(
        company_id=company_id,
        company_type=run.company_type.value,
        assumptions=assumptions_json(run.assumptions),
        results=run.to_json(),
        code_version=code_version(),
    )
    session.add(row)
    session.flush()
    return row


def value(
    ticker: str,
    deps: IngestDeps,
    valuation_date: date,
    overrides: Overrides | None = None,
    peer_tickers: Sequence[str] | None = None,
) -> tuple[ValuationRun, int]:
    """Value a stored company and save the run. Peers named here are ingested
    first (financials and market data only, fresh data reused)."""
    peers = [t.strip().upper() for t in peer_tickers or [] if t.strip()] or None
    for peer in peers or []:
        ingest(peer, deps, include_documents=False)
    with deps.session_factory() as session:
        company, inputs = load_inputs(
            session, deps.storage, ticker, valuation_date, overrides, peers
        )
        run = run_valuation(inputs)
        row = save_run(session, company.id, run)
        session.commit()
        return run, row.id
