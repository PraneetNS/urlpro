"""Add is_candidate flag to snapshots so unconfirmed candidates never become baseline.

Revision ID: 0005_snapshot_candidate_flag
Revises: 0004_dead_link_failure_tracking
Create Date: 2026-12-31 07:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_snapshot_candidate_flag"
down_revision: str | Sequence[str] | None = "0004_dead_link_failure_tracking"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "snapshots",
        sa.Column("is_candidate", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("snapshots", "is_candidate")
