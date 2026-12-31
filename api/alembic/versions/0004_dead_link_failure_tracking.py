"""Add failure tracking columns for dead-link detection.

Revision ID: 0004_dead_link_failure_tracking
Revises: 0003_snapshot_skip_job_status
Create Date: 2026-12-31 07:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_dead_link_failure_tracking"
down_revision: str | Sequence[str] | None = "0003_snapshot_skip_job_status"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "links",
        sa.Column("consecutive_failures", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "links",
        sa.Column("first_failure_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("links", "first_failure_at")
    op.drop_column("links", "consecutive_failures")
