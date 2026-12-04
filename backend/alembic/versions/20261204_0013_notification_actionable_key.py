"""notification actionable plan key

Revision ID: 20261204_0013
Revises: 20261204_0012
Create Date: 2026-12-04 15:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261204_0013"
down_revision: str | None = "20261204_0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "notifications",
        sa.Column("actionable_key", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "ix_notifications_actionable_key",
        "notifications",
        ["actionable_key"],
    )


def downgrade() -> None:
    op.drop_index("ix_notifications_actionable_key", table_name="notifications")
    op.drop_column("notifications", "actionable_key")
