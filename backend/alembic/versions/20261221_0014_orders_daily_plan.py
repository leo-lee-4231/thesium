"""orders and daily plan storage

Revision ID: 20261221_0014
Revises: 20261204_0013
Create Date: 2026-12-21 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261221_0014"
down_revision: str | None = "20261204_0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "decisions",
        sa.Column("orders", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "daily_digests",
        sa.Column("plan", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("daily_digests", "plan")
    op.drop_column("decisions", "orders")
