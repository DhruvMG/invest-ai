"""`value` end to end: ingest (mocked sources), load stored data, run, save."""

from datetime import date

import pytest
import respx
from sqlalchemy import select
from sqlalchemy.orm import Session

from invest_ai.db import repositories as repo
from invest_ai.db.models import Document, Peer, ValuationRunRow
from invest_ai.ingestion.service import IngestDeps, ingest
from invest_ai.ingestion.valuation_inputs import NotIngestedError, value
from invest_ai.valuation.engine import NO_PEERS_REASON, Overrides

TODAY = date(2026, 12, 25)


def total_http_calls(router: respx.MockRouter) -> int:
    return sum(route.call_count for route in router.routes)


def test_value_needs_an_ingested_company(deps: IngestDeps) -> None:
    with pytest.raises(NotIngestedError, match="invest-ai ingest AAPL"):
        value("AAPL", deps, TODAY)


def test_value_saves_a_run_without_calling_the_sec(
    deps: IngestDeps, sec_mock: respx.MockRouter, session: Session
) -> None:
    ingest("AAPL", deps)
    calls = total_http_calls(sec_mock)

    run, run_id = value("AAPL", deps, TODAY)

    assert total_http_calls(sec_mock) == calls  # valuation reads stored data only
    assert run.company.price == 345.67
    assert run.assumptions.rf.value == 0.0502  # DGS10 on 2026-12-22, the latest before today
    assert run.assumptions.beta.note.startswith("Blume-adjusted beta")
    statuses = {m.method: m.status for m in run.methods}
    assert statuses["dcf"] == "ok"
    row = session.get(ValuationRunRow, run_id)
    assert row is not None
    assert row.company_type == "general"
    assert row.results["price"] == 345.67
    assert row.assumptions["rf"]["source"] == "FRED"
    assert row.code_version.startswith("0.1.0")
    pe = next(m for m in row.results["methods"] if m["method"] == "peer_pe")
    assert pe == {"method": "peer_pe", "status": "not_applicable", "reason": NO_PEERS_REASON}


def test_overrides_are_saved_as_user_overrides(deps: IngestDeps, session: Session) -> None:
    ingest("AAPL", deps)

    _, run_id = value("AAPL", deps, TODAY, Overrides(erp=0.055))

    row = session.get(ValuationRunRow, run_id)
    assert row is not None
    assert row.assumptions["erp"] == {"value": 0.055, "source": "user override", "note": "--erp"}


def test_named_peers_are_ingested_without_documents(
    deps: IngestDeps, sec_mock: respx.MockRouter, session: Session
) -> None:
    ingest("AAPL", deps)

    run, _ = value("AAPL", deps, TODAY, peer_tickers=["ko", "JPM", "NVDA"])

    assert sec_mock["KO-companyfacts"].called
    docs = session.scalars(select(Document.form)).all()
    assert sorted(docs) == ["10-K", "8-K"]  # Apple's only; none for the peers
    pe = next(m for m in run.methods if m.method == "peer_pe")
    assert pe.reason == "insufficient peers: 3 with a valid P/E, need at least 4"


def test_stored_validated_peers_are_used(deps: IngestDeps, session: Session) -> None:
    ingest("AAPL", deps)
    for ticker in ("KO", "JPM", "NVDA"):
        ingest(ticker, deps, include_documents=False)
    aapl = repo.get_company(session, "AAPL")
    assert aapl is not None
    for rank, ticker in enumerate(("KO", "JPM", "NVDA"), start=1):
        peer = repo.get_company(session, ticker)
        assert peer is not None
        session.add(
            Peer(
                company_id=aapl.id,
                peer_company_id=peer.id,
                source="SIC",
                rank=rank,
                validated=ticker != "NVDA",  # unvalidated peers are ignored
            )
        )
    session.commit()

    run, _ = value("AAPL", deps, TODAY)

    pe = next(m for m in run.methods if m.method == "peer_pe")
    assert pe.reason == "insufficient peers: 2 with a valid P/E, need at least 4"
