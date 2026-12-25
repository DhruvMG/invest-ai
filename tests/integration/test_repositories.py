"""Repositories against Postgres 17 (Neon `test` branch, or CI's container)."""

from datetime import UTC, date, datetime, timedelta

from sqlalchemy.orm import Session

from invest_ai.db import repositories as repo
from invest_ai.db.models import IngestionJob
from invest_ai.financials.normalized import FactValue, LineItem

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


def make_company(session: Session, ticker: str = "TEST", cik: int = 9_999_001) -> int:
    company = repo.upsert_company(
        session,
        ticker=ticker,
        cik=cik,
        name="Test Co",
        exchange="Nasdaq",
        sic=3571,
        sic_description="Computers",
        fiscal_year_end="1231",
    )
    return company.id


def fact(item: LineItem, value: float, start: date | None, end: date, period: str) -> FactValue:
    return FactValue(
        line_item=item,
        period_start=start,
        period_end=end,
        fiscal_year=end.year,
        fiscal_period=period,
        value=value,
        unit="USD",
        xbrl_tag="Tag",
        form="10-K",
        accession="0000000000-26-000001",
    )


def test_upsert_company_updates_in_place(session: Session) -> None:
    first = make_company(session)
    company = repo.upsert_company(
        session,
        ticker="TEST",
        cik=9_999_001,
        name="Renamed Co",
        exchange=None,
        sic=6022,
        sic_description=None,
        fiscal_year_end=None,
    )

    assert company.id == first
    assert (company.name, company.sic) == ("Renamed Co", 6022)
    assert repo.get_company(session, "test") is not None


def test_fact_upsert_is_idempotent_including_instants(session: Session) -> None:
    company_id = make_company(session)
    end = date(2025, 12, 31)
    facts = [
        fact(LineItem.REVENUE, 100, date(2025, 1, 1), end, "FY"),
        fact(LineItem.EQUITY, 50, None, end, "FY"),  # instant: no period_start
    ]

    repo.upsert_financial_facts(session, company_id, facts)
    repo.upsert_financial_facts(
        session, company_id, [fact(LineItem.EQUITY, 55, None, end, "FY"), *facts[:1]]
    )

    assert repo.count_financial_facts(session, company_id) == 2


def test_duplicate_keys_in_one_batch_keep_the_last(session: Session) -> None:
    company_id = make_company(session)
    end = date(2025, 12, 31)

    repo.upsert_financial_facts(
        session,
        company_id,
        [fact(LineItem.EQUITY, 1, None, end, "FY"), fact(LineItem.EQUITY, 2, None, end, "FY")],
    )

    assert repo.count_financial_facts(session, company_id) == 1


def test_risk_free_rate_for_a_date(session: Session) -> None:
    repo.upsert_risk_free_rates(
        session,
        "TEST10",
        [(date(2026, 12, 18), 0.0498), (date(2026, 12, 22), 0.0502)],
        NOW,
    )
    repo.upsert_risk_free_rates(session, "TEST10", [(date(2026, 12, 22), 0.0503)], NOW)

    saturday = repo.risk_free_rate_on(session, "TEST10", date(2026, 12, 20))
    assert saturday is not None and saturday.observation_date == date(2026, 12, 18)
    latest = repo.risk_free_rate_on(session, "TEST10", date(2026, 12, 25))
    assert latest is not None and latest.value == 0.0503
    assert repo.latest_risk_free_date(session, "TEST10") == date(2026, 12, 22)
    assert repo.risk_free_rate_on(session, "TEST10", date(2020, 1, 1)) is None


def test_stale_running_jobs_are_failed(session: Session) -> None:
    stale = repo.create_job(session, "OLD", NOW - timedelta(minutes=10))
    live = repo.create_job(session, "NEW", NOW - timedelta(minutes=1))

    assert repo.fail_stale_jobs(session, NOW) >= 1

    session.refresh(stale)
    session.refresh(live)
    assert stale.status == "failed" and "no heartbeat" in (stale.error or "")
    assert live.status == "running"


def test_job_lifecycle(session: Session) -> None:
    job = repo.create_job(session, "aapl", NOW)
    repo.set_job_step(session, job.id, "documents", NOW + timedelta(seconds=5))
    repo.finish_job(session, job.id, NOW + timedelta(seconds=9))

    row = session.get(IngestionJob, job.id, populate_existing=True)
    assert row is not None
    assert (row.ticker, row.status, row.step) == ("AAPL", "done", "documents")
    assert row.finished_at is not None
