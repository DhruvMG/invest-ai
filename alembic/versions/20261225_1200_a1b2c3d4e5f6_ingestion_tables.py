"""ingestion tables

Revision ID: a1b2c3d4e5f6
Revises:
Create Date: 2026-12-25 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a1b2c3d4e5f6"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "companies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ticker", sa.String(16), nullable=False),
        sa.Column("cik", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("exchange", sa.String(32), nullable=True),
        sa.Column("sic", sa.Integer(), nullable=True),
        sa.Column("sic_description", sa.String(255), nullable=True),
        sa.Column("fiscal_year_end", sa.String(4), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("ticker"),
        sa.UniqueConstraint("cik"),
    )
    op.create_table(
        "market_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("quoted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("price", sa.Double(), nullable=False),
        sa.Column("shares_outstanding", sa.Double(), nullable=True),
        sa.Column("market_cap", sa.Double(), nullable=True),
        sa.Column("beta_raw", sa.Double(), nullable=True),
        sa.Column("beta_adjusted", sa.Double(), nullable=True),
        sa.Column("beta_note", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_market_snapshots_company_as_of", "market_snapshots", ["company_id", "as_of"]
    )
    op.create_table(
        "raw_payloads",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("storage_uri", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
    )
    op.create_index(
        "ix_raw_payloads_company_source_fetched",
        "raw_payloads",
        ["company_id", "source", "fetched_at"],
    )
    op.create_table(
        "financial_facts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("line_item", sa.String(32), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=True),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=False),
        sa.Column("fiscal_period", sa.String(4), nullable=False),
        sa.Column("form", sa.String(16), nullable=False),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("unit", sa.String(16), nullable=False),
        sa.Column("xbrl_tag", sa.Text(), nullable=False),
        sa.Column("accession", sa.String(32), nullable=False),
        sa.Column("derivation", sa.String(64), nullable=True),
        sa.UniqueConstraint(
            "company_id",
            "line_item",
            "period_start",
            "period_end",
            name="uq_financial_facts_period",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_table(
        "documents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("accession", sa.String(32), nullable=False),
        sa.Column("form", sa.String(16), nullable=False),
        sa.Column("filed_at", sa.Date(), nullable=False),
        sa.Column("period_of_report", sa.Date(), nullable=True),
        sa.Column("item_codes", sa.String(128), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("storage_uri", sa.Text(), nullable=False),
        sa.Column("text_uri", sa.Text(), nullable=True),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("sections", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("accession"),
    )
    op.create_index("ix_documents_company_filed", "documents", ["company_id", "filed_at"])
    op.create_table(
        "ingestion_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=True),
        sa.Column("ticker", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("step", sa.String(64), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "risk_free_rates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("series", sa.String(16), nullable=False),
        sa.Column("observation_date", sa.Date(), nullable=False),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("series", "observation_date", name="uq_risk_free_rates"),
    )


def downgrade() -> None:
    op.drop_table("risk_free_rates")
    op.drop_table("ingestion_jobs")
    op.drop_index("ix_documents_company_filed", table_name="documents")
    op.drop_table("documents")
    op.drop_table("financial_facts")
    op.drop_index("ix_raw_payloads_company_source_fetched", table_name="raw_payloads")
    op.drop_table("raw_payloads")
    op.drop_index("ix_market_snapshots_company_as_of", table_name="market_snapshots")
    op.drop_table("market_snapshots")
    op.drop_table("companies")
