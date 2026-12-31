"""Add snapshot_skip_reason to links and status to jobs.

Revision ID: 0003_snapshot_skip_and_job_status
Revises: 0002_add_deleted_link_status
Create Date: 2026-12-31 06:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_snapshot_skip_and_job_status"
down_revision: str | Sequence[str] | None = "0002_add_deleted_link_status"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("links", sa.Column("snapshot_skip_reason", sa.Text(), nullable=True))
    op.add_column(
        "jobs",
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
    )
    op.create_check_constraint(
        "ck_jobs_status",
        "jobs",
        "status IN ('pending', 'running', 'completed', 'failed')",
    )
    op.create_index("ix_jobs_status_run_at", "jobs", ["status", "run_at"])


def downgrade() -> None:
    op.drop_index("ix_jobs_status_run_at", table_name="jobs")
    op.drop_constraint("ck_jobs_status", "jobs", type_="check")
    op.drop_column("jobs", "status")
    op.drop_column("links", "snapshot_skip_reason")
