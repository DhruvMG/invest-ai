"""Small read/write functions per table. Callers own the session and commit.

Re-runs update rows in place (upserts on unique keys); nothing here deletes data.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from invest_ai.db.models import (
    Company,
    Document,
    FinancialFact,
    IngestionJob,
    MarketSnapshot,
    RawPayload,
    RiskFreeRate,
)
from invest_ai.financials.normalized import FactValue
from invest_ai.storage.s3 import StoredObject

STALE_JOB_AFTER = timedelta(minutes=5)

# --- companies ------------------------------------------------------------------


def get_company(session: Session, ticker: str) -> Company | None:
    return session.scalar(select(Company).where(Company.ticker == ticker.upper()))


def upsert_company(
    session: Session,
    *,
    ticker: str,
    cik: int,
    name: str,
    exchange: str | None,
    sic: int | None,
    sic_description: str | None,
    fiscal_year_end: str | None,
) -> Company:
    values = {
        "ticker": ticker.upper(),
        "cik": cik,
        "name": name,
        "exchange": exchange,
        "sic": sic,
        "sic_description": sic_description,
        "fiscal_year_end": fiscal_year_end,
    }
    insert_stmt = insert(Company).values(**values)
    stmt = insert_stmt.on_conflict_do_update(
        index_elements=[Company.cik],
        set_={**{k: v for k, v in values.items() if k != "cik"}, "updated_at": func.now()},
    ).returning(Company.id)
    company_id = session.execute(stmt).scalar_one()
    company = session.get(Company, company_id, populate_existing=True)
    assert company is not None
    return company


# --- raw payloads ---------------------------------------------------------------


def add_raw_payload(
    session: Session,
    company_id: int | None,
    source: str,
    fetched_at: datetime,
    stored: StoredObject,
) -> RawPayload:
    row = RawPayload(
        company_id=company_id,
        source=source,
        fetched_at=fetched_at,
        storage_uri=stored.uri,
        sha256=stored.sha256,
    )
    session.add(row)
    session.flush()
    return row


def latest_raw_payload(session: Session, company_id: int | None, source: str) -> RawPayload | None:
    """`company_id=None` finds shared data, such as the market proxy's history."""
    owner = (
        RawPayload.company_id.is_(None)
        if company_id is None
        else RawPayload.company_id == company_id
    )
    return session.scalar(
        select(RawPayload)
        .where(owner, RawPayload.source == source)
        .order_by(RawPayload.fetched_at.desc())
        .limit(1)
    )


# --- financial facts ------------------------------------------------------------


def upsert_financial_facts(session: Session, company_id: int, facts: Iterable[FactValue]) -> int:
    rows: list[dict[str, Any]] = [
        {
            "company_id": company_id,
            "line_item": f.line_item.value,
            "period_start": f.period_start,
            "period_end": f.period_end,
            "fiscal_year": f.fiscal_year,
            "fiscal_period": f.fiscal_period,
            "form": f.form,
            "value": f.value,
            "unit": f.unit,
            "xbrl_tag": f.xbrl_tag,
            "accession": f.accession,
            "derivation": f.derivation,
        }
        for f in facts
    ]
    # One row per unique key: Postgres refuses to upsert the same row twice in one
    # statement. Later facts win.
    rows = list({(r["line_item"], r["period_start"], r["period_end"]): r for r in rows}.values())
    if not rows:
        return 0
    for start in range(0, len(rows), 1000):
        chunk = rows[start : start + 1000]
        stmt = insert(FinancialFact).values(chunk)
        updatable = ("fiscal_year", "fiscal_period", "form", "value", "unit", "xbrl_tag")
        stmt = stmt.on_conflict_do_update(
            constraint="uq_financial_facts_period",
            set_={c: stmt.excluded[c] for c in (*updatable, "accession", "derivation")},
        )
        session.execute(stmt)
    return len(rows)


def count_financial_facts(session: Session, company_id: int) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(FinancialFact)
            .where(FinancialFact.company_id == company_id)
        )
        or 0
    )


# --- documents ------------------------------------------------------------------


def document_accessions(session: Session, company_id: int) -> set[str]:
    return set(session.scalars(select(Document.accession).where(Document.company_id == company_id)))


def add_document(session: Session, **values: Any) -> Document:
    doc = Document(**values)
    session.add(doc)
    session.flush()
    return doc


# --- market data ----------------------------------------------------------------


def add_market_snapshot(session: Session, **values: Any) -> MarketSnapshot:
    snap = MarketSnapshot(**values)
    session.add(snap)
    session.flush()
    return snap


def latest_market_snapshot(session: Session, company_id: int) -> MarketSnapshot | None:
    return session.scalar(
        select(MarketSnapshot)
        .where(MarketSnapshot.company_id == company_id)
        .order_by(MarketSnapshot.as_of.desc(), MarketSnapshot.id.desc())
        .limit(1)
    )


def upsert_risk_free_rates(
    session: Session, series: str, observations: Sequence[tuple[date, float]], fetched_at: datetime
) -> int:
    if not observations:
        return 0
    rows = [
        {"series": series, "observation_date": d, "value": v, "fetched_at": fetched_at}
        for d, v in observations
    ]
    stmt = insert(RiskFreeRate).values(rows)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_risk_free_rates",
        set_={"value": stmt.excluded.value, "fetched_at": stmt.excluded.fetched_at},
    )
    session.execute(stmt)
    return len(rows)


def latest_risk_free_fetch(session: Session, series: str) -> datetime | None:
    return session.scalar(
        select(func.max(RiskFreeRate.fetched_at)).where(RiskFreeRate.series == series)
    )


def latest_risk_free_date(session: Session, series: str) -> date | None:
    return session.scalar(
        select(func.max(RiskFreeRate.observation_date)).where(RiskFreeRate.series == series)
    )


def risk_free_rate_on(session: Session, series: str, day: date) -> RiskFreeRate | None:
    """The latest observation on or before `day` (weekends and holidays have none)."""
    return session.scalar(
        select(RiskFreeRate)
        .where(RiskFreeRate.series == series, RiskFreeRate.observation_date <= day)
        .order_by(RiskFreeRate.observation_date.desc())
        .limit(1)
    )


# --- ingestion jobs -------------------------------------------------------------


def create_job(session: Session, ticker: str, now: datetime) -> IngestionJob:
    job = IngestionJob(
        ticker=ticker.upper(), status="running", step="start", started_at=now, heartbeat_at=now
    )
    session.add(job)
    session.flush()
    return job


def set_job_step(session: Session, job_id: int, step: str, now: datetime) -> None:
    session.execute(
        update(IngestionJob).where(IngestionJob.id == job_id).values(step=step, heartbeat_at=now)
    )


def heartbeat(session: Session, job_id: int, now: datetime) -> None:
    session.execute(
        update(IngestionJob)
        .where(IngestionJob.id == job_id, IngestionJob.status == "running")
        .values(heartbeat_at=now)
    )


def finish_job(
    session: Session,
    job_id: int,
    now: datetime,
    *,
    error: str | None = None,
    company_id: int | None = None,
) -> None:
    values: dict[str, Any] = {
        "status": "failed" if error else "done",
        "error": error,
        "finished_at": now,
        "heartbeat_at": now,
    }
    if company_id is not None:
        values["company_id"] = company_id
    session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(**values))


def fail_stale_jobs(
    session: Session, now: datetime, stale_after: timedelta = STALE_JOB_AFTER
) -> int:
    """Mark `running` jobs with no heartbeat for `stale_after` as failed."""
    result = session.execute(
        update(IngestionJob)
        .where(
            IngestionJob.status == "running",
            IngestionJob.heartbeat_at < now - stale_after,
        )
        .values(
            status="failed",
            error="no heartbeat for 5 minutes; the app probably restarted mid-job",
            finished_at=now,
        )
    )
    return int(getattr(result, "rowcount", 0) or 0)
