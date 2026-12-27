"""price source on market snapshots; shared raw payloads

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-27 10:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4e5f6a7b8c9"
down_revision: str | None = "c3d4e5f6a7b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("market_snapshots", sa.Column("price_source", sa.String(16), nullable=True))
    # Every price stored before the fallback came from Yahoo.
    op.execute("UPDATE market_snapshots SET price_source = 'yahoo'")
    # Shared data (the SPY history used for beta) has no company.
    op.alter_column("raw_payloads", "company_id", existing_type=sa.Integer(), nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM raw_payloads WHERE company_id IS NULL")
    op.alter_column("raw_payloads", "company_id", existing_type=sa.Integer(), nullable=False)
    op.drop_column("market_snapshots", "price_source")
