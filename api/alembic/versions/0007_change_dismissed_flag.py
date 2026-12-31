"""Add dismissed flag to changes for admin moderation.

Revision ID: 0007_change_dismissed_flag
Revises: 0006_report_change_id
Create Date: 2026-12-31 08:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_change_dismissed_flag"
down_revision: str | Sequence[str] | None = "0006_report_change_id"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "changes",
        sa.Column("dismissed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("changes", "dismissed")
