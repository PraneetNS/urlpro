"""Add notice_worthy on changes and store worker-computed net_changes.

Revision ID: 0008_net_changes_and_notice
Revises: 0007_change_dismissed_flag
Create Date: 2026-12-31 13:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_net_changes_and_notice"
down_revision: str | Sequence[str] | None = "0007_change_dismissed_flag"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "changes",
        sa.Column(
            "notice_worthy",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )

    op.create_table(
        "net_changes",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "link_id",
            sa.BigInteger(),
            sa.ForeignKey("links.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "from_snapshot",
            sa.BigInteger(),
            sa.ForeignKey("snapshots.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "to_snapshot",
            sa.BigInteger(),
            sa.ForeignKey("snapshots.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("before_excerpt", sa.Text(), nullable=True),
        sa.Column("after_excerpt", sa.Text(), nullable=True),
        sa.Column(
            "importance",
            sa.String(length=16),
            server_default="low",
            nullable=False,
        ),
        sa.Column(
            "notice_worthy",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "dismissed",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "importance IN ('low', 'medium', 'high')",
            name="ck_net_changes_importance",
        ),
    )
    op.create_index("ix_net_changes_link_id", "net_changes", ["link_id"])


def downgrade() -> None:
    op.drop_index("ix_net_changes_link_id", table_name="net_changes")
    op.drop_table("net_changes")
    op.drop_column("changes", "notice_worthy")
