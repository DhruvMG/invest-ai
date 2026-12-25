"""Load everything one company page needs from the database and S3.

Valuation is re-run from stored inputs (pure and fast), so the app's sliders can
re-value without touching the database.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from invest_ai.db.models import Company, Document, ResearchOutput, ValuationRunRow
from invest_ai.ingestion.valuation_inputs import load_inputs
from invest_ai.research.cache import latest_outputs
from invest_ai.storage.s3 import S3Storage
from invest_ai.valuation.engine import Overrides, ValuationInputs, ValuationRun, run_valuation


@dataclass(frozen=True)
class FilingRef:
    accession: str
    form: str
    filed: date
    url: str


@dataclass(frozen=True)
class StoredResearch:
    kind: str
    output: Mapping[str, Any]
    created_at: datetime
    model: str
    input_hash: str


@dataclass(frozen=True)
class AsOf:
    price: date | None
    financials: date | None  # end of the latest reported period
    latest_filing: date | None
    risk_free: date | None
    research: datetime | None


@dataclass(frozen=True)
class CompanyView:
    ticker: str
    name: str
    cik: int
    exchange: str | None
    sic: int | None
    sic_description: str | None
    inputs: ValuationInputs
    run: ValuationRun
    research: Mapping[str, StoredResearch]
    filings: Mapping[str, FilingRef]
    as_of: AsOf
    explainer_current: bool = False  # the explainer describes these valuation numbers


def _filings(session: Session, company_id: int) -> dict[str, FilingRef]:
    rows = session.scalars(select(Document).where(Document.company_id == company_id))
    return {d.accession: FilingRef(d.accession, d.form, d.filed_at, d.source_url) for d in rows}


def _research(row: ResearchOutput) -> StoredResearch:
    return StoredResearch(row.kind, row.output, row.created_at, row.model, row.input_hash)


def _financials_end(inputs: ValuationInputs) -> date | None:
    fin = inputs.financials
    ends = [v.period_end for v in fin.ttm.values()] + [fy.end for fy in fin.fiscal_years]
    return max(ends, default=None)


def _methods_key(results: Mapping[str, Any]) -> list[tuple[Any, ...]]:
    def cents(x: Any) -> Any:
        return round(x, 2) if isinstance(x, float) else x

    return [
        (m["method"], m["status"], cents(m.get("low")), cents(m.get("base")), cents(m.get("high")))
        for m in results.get("methods", [])
    ]


def _explainer_current(
    session: Session, company_id: int, explainer: StoredResearch | None, run: ValuationRun
) -> bool:
    """True when the saved run the explainer read (matched by its input hash, as
    the research cache computes it) has the same method values as `run`."""
    if explainer is None:
        return False
    rows = session.scalars(
        select(ValuationRunRow)
        .where(ValuationRunRow.company_id == company_id)
        .order_by(ValuationRunRow.id.desc())
        .limit(50)
    )
    for row in rows:
        text = json.dumps(row.results, sort_keys=True, ensure_ascii=False, indent=1)
        if hashlib.sha256(text.encode()).hexdigest() == explainer.input_hash:
            return _methods_key(row.results) == _methods_key(run.to_json())
    return False


def load_view(
    session: Session, storage: S3Storage, ticker: str, valuation_date: date
) -> CompanyView:
    """Raises NotIngestedError if the ticker has no stored financials or price."""
    company, inputs = load_inputs(session, storage, ticker, valuation_date)
    research = {k: _research(r) for k, r in latest_outputs(session, company.id).items()}
    filings = _filings(session, company.id)
    run = run_valuation(inputs)
    as_of = AsOf(
        price=inputs.market.price_date,
        financials=_financials_end(inputs),
        latest_filing=max((f.filed for f in filings.values()), default=None),
        risk_free=inputs.market.rf_date,
        research=max((r.created_at for r in research.values()), default=None),
    )
    return CompanyView(
        ticker=company.ticker,
        name=company.name,
        cik=company.cik,
        exchange=company.exchange,
        sic=company.sic,
        sic_description=company.sic_description,
        inputs=inputs,
        run=run,
        research=research,
        filings=filings,
        as_of=as_of,
        explainer_current=_explainer_current(session, company.id, research.get("explainer"), run),
    )


def revalue(view: CompanyView, overrides: Overrides) -> ValuationRun:
    """Re-run the valuation with user overrides. Pure; nothing is saved.
    Raises InvalidAssumptions for impossible inputs (e.g. gT above rf)."""
    return run_valuation(replace(view.inputs, overrides=overrides))


def researched_companies(session: Session) -> list[tuple[str, str]]:
    """(ticker, name) of companies with research outputs: the browsable ones."""
    rows = session.execute(
        select(Company.ticker, Company.name)
        .where(Company.id.in_(select(ResearchOutput.company_id)))
        .order_by(Company.ticker)
    )
    return [(t, n) for t, n in rows]
