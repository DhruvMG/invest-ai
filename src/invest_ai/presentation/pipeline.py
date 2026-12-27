"""Ingest, value and research one company: used by `invest-ai report` and the app.

Each step reuses fresh data, so a second run within the TTLs makes no SEC or LLM
calls. Research stops cleanly at the daily LLM cap (`research.stopped`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from invest_ai.ingestion.service import IngestDeps, IngestResult, ingest
from invest_ai.ingestion.valuation_inputs import NotIngestedError, value
from invest_ai.research.llm import LlmBackend
from invest_ai.research.service import ResearchDeps, ResearchReport, research

STAGES = ("ingest", "value", "research")


class PriceUnavailableError(RuntimeError):
    """The price fetch failed and no price is stored, so the company can't be valued."""


@dataclass
class PipelineResult:
    ticker: str
    ingest: IngestResult
    run_id: int
    research: ResearchReport | None = None


def refresh_company(
    ticker: str,
    deps: IngestDeps,
    backend: LlmBackend | None,
    valuation_date: date,
    on_stage: Callable[[str], None] | None = None,
) -> PipelineResult:
    """Without a backend, research is skipped (ingest and value only)."""
    stage = on_stage or (lambda _: None)
    ticker = ticker.strip().upper()
    stage("ingest")
    ingested = ingest(ticker, deps)
    stage("value")
    try:
        _, run_id = value(ticker, deps, valuation_date)
    except NotIngestedError as exc:
        price_warnings = [w for w in ingested.warnings if w.startswith("price:")]
        if not price_warnings:
            raise
        raise PriceUnavailableError(
            f"No share price for {ticker}: the price service did not answer "
            f"({price_warnings[0].removeprefix('price: ')}). Its filings were saved, "
            "but it can't be valued without a price. Please try again later."
        ) from exc
    result = PipelineResult(ticker, ingested, run_id)
    if backend is not None:
        stage("research")
        result.research = research(ticker, ResearchDeps(deps, backend))
    return result
