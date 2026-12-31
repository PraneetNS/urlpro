"""Add optional change_id to reports for 'not a real change' feedback.

Revision ID: 0006_report_change_id
Revises: 0005_snapshot_candidate_flag
Create Date: 2026-12-31 08:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_report_change_id"
down_revision: str | Sequence[str] | None = "0005_snapshot_candidate_flag"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("reports", sa.Column("change_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_reports_change_id",
        "reports",
        "changes",
        ["change_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_reports_change_id", "reports", type_="foreignkey")
    op.drop_column("reports", "change_id")
