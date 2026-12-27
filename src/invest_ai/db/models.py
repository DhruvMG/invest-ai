"""Database tables (SPEC.md "Data model and document storage").

Ingestion tables, `peers`, `valuation_runs`, the research cache
(`research_outputs`) and the LLM spend log (`llm_calls`). Timestamps are
timezone-aware UTC.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def _now_column() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Company(Base):
    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(16), unique=True)
    cik: Mapped[int] = mapped_column(BigInteger, unique=True)
    name: Mapped[str] = mapped_column(String(255))
    exchange: Mapped[str | None] = mapped_column(String(32))
    sic: Mapped[int | None] = mapped_column(Integer)
    sic_description: Mapped[str | None] = mapped_column(String(255))
    fiscal_year_end: Mapped[str | None] = mapped_column(String(4))  # "MMDD", e.g. "0926"
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class MarketSnapshot(Base):
    """One row per price fetch, so price history is kept."""

    __tablename__ = "market_snapshots"
    __table_args__ = (Index("ix_market_snapshots_company_as_of", "company_id", "as_of"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # when we fetched it
    quoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # price's own time
    price: Mapped[float] = mapped_column(Double)
    shares_outstanding: Mapped[float | None] = mapped_column(Double)
    market_cap: Mapped[float | None] = mapped_column(Double)
    beta_raw: Mapped[float | None] = mapped_column(Double)
    beta_adjusted: Mapped[float | None] = mapped_column(Double)
    beta_note: Mapped[str | None] = mapped_column(Text)  # how beta was set, or why it's 1.0
    price_source: Mapped[str | None] = mapped_column(String(16))  # yahoo, tiingo


class RawPayload(Base):
    """A raw API response stored as a file in S3; drives freshness for its source."""

    __tablename__ = "raw_payloads"
    __table_args__ = (
        Index("ix_raw_payloads_company_source_fetched", "company_id", "source", "fetched_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # None for data shared by all companies (the SPY history used for beta).
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"))
    source: Mapped[str] = mapped_column(String(64))  # sec_companyfacts, sec_submissions, ...
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    storage_uri: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))


class FinancialFact(Base):
    """One canonical value per line item per period (annual and quarterly)."""

    __tablename__ = "financial_facts"
    __table_args__ = (
        UniqueConstraint(
            "company_id",
            "line_item",
            "period_start",
            "period_end",
            name="uq_financial_facts_period",
            postgresql_nulls_not_distinct=True,  # instants have no period_start
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    line_item: Mapped[str] = mapped_column(String(32))
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    fiscal_year: Mapped[int] = mapped_column(Integer)
    fiscal_period: Mapped[str] = mapped_column(String(4))  # FY, Q1..Q4
    form: Mapped[str] = mapped_column(String(16))
    value: Mapped[float] = mapped_column(Double)
    unit: Mapped[str] = mapped_column(String(16))
    xbrl_tag: Mapped[str] = mapped_column(Text)
    accession: Mapped[str] = mapped_column(String(32))
    derivation: Mapped[str | None] = mapped_column(String(64))  # e.g. "FY - Q1 - Q2 - Q3"


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (Index("ix_documents_company_filed", "company_id", "filed_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    accession: Mapped[str] = mapped_column(String(32), unique=True)
    form: Mapped[str] = mapped_column(String(16))
    filed_at: Mapped[date] = mapped_column(Date)
    period_of_report: Mapped[date | None] = mapped_column(Date)
    item_codes: Mapped[str | None] = mapped_column(String(128))  # 8-K items, e.g. "2.02,9.01"
    source_url: Mapped[str] = mapped_column(Text)  # the file on sec.gov, for citations
    storage_uri: Mapped[str] = mapped_column(Text)
    text_uri: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    sections: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class IngestionJob(Base):
    __tablename__ = "ingestion_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"))
    ticker: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))  # queued, running, done, failed
    step: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now_column()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RiskFreeRate(Base):
    """One FRED observation per date, so a valuation can use the rate for its date."""

    __tablename__ = "risk_free_rates"
    __table_args__ = (UniqueConstraint("series", "observation_date", name="uq_risk_free_rates"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    series: Mapped[str] = mapped_column(String(16))  # DGS10
    observation_date: Mapped[date] = mapped_column(Date)
    value: Mapped[float] = mapped_column(Double)  # decimal: 0.0502 = 5.02%
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Peer(Base):
    """A company's peer for the multiples method. Filled by the research step."""

    __tablename__ = "peers"
    __table_args__ = (UniqueConstraint("company_id", "peer_company_id", name="uq_peers_pair"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    peer_company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    source: Mapped[str] = mapped_column(String(32))  # 10-K, SIC, full-text, LLM
    evidence: Mapped[str | None] = mapped_column(Text)
    rank: Mapped[int | None] = mapped_column(Integer)
    validated: Mapped[bool] = mapped_column(default=False)


class ValuationRunRow(Base):
    """Every valuation run, with its inputs, so it can be reproduced."""

    __tablename__ = "valuation_runs"
    __table_args__ = (Index("ix_valuation_runs_company_created", "company_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    created_at: Mapped[datetime] = _now_column()
    company_type: Mapped[str] = mapped_column(String(16))
    assumptions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    results: Mapped[dict[str, Any]] = mapped_column(JSONB)
    code_version: Mapped[str] = mapped_column(String(64))


class ResearchOutput(Base):
    """A checked LLM research output. Cache key: kind + input hash + prompt version + model."""

    __tablename__ = "research_outputs"
    __table_args__ = (
        UniqueConstraint(
            "company_id",
            "kind",
            "input_hash",
            "prompt_version",
            "model",
            name="uq_research_outputs_key",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    kind: Mapped[str] = mapped_column(String(32))  # profile, peers, risks, themes, explainer
    input_hash: Mapped[str] = mapped_column(String(64))
    prompt_version: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(64))
    output: Mapped[dict[str, Any]] = mapped_column(JSONB)
    citations_valid: Mapped[float | None] = mapped_column(Double)
    created_at: Mapped[datetime] = _now_column()


class LlmCall(Base):
    """One LLM request: tokens and cost for the daily cap, and the raw response,
    so an interrupted or batched run can pick up where it stopped."""

    __tablename__ = "llm_calls"
    __table_args__ = (
        Index("ix_llm_calls_created", "created_at"),
        Index("ix_llm_calls_request_hash", "request_hash"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"))
    task: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(64))
    request_hash: Mapped[str] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    batch: Mapped[bool] = mapped_column(default=False)
    cost_usd: Mapped[float] = mapped_column(Double)
    response: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _now_column()
