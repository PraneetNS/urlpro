"""Add link_watchers and watcher_deliveries for Atom/email watch alerts.

Revision ID: 0015_link_watchers
Revises: 0014_password_resets
Create Date: 2027-01-01 06:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015_link_watchers"
down_revision: str | Sequence[str] | None = "0014_password_resets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "link_watchers",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "link_id",
            sa.BigInteger(),
            sa.ForeignKey("links.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("confirm_token_hash", sa.String(length=128), nullable=True),
        sa.Column("unsubscribe_token_hash", sa.String(length=128), nullable=False),
        sa.Column("confirmed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("unsubscribed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("link_id", "email", name="uq_link_watchers_link_email"),
        sa.UniqueConstraint("unsubscribe_token_hash", name="uq_link_watchers_unsub_hash"),
    )
    op.create_index("ix_link_watchers_link_id", "link_watchers", ["link_id"])
    op.create_index(
        "ix_link_watchers_confirm_hash", "link_watchers", ["confirm_token_hash"]
    )

    op.create_table(
        "watcher_deliveries",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "watcher_id",
            sa.BigInteger(),
            sa.ForeignKey("link_watchers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "change_id",
            sa.BigInteger(),
            sa.ForeignKey("changes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "sent_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "watcher_id", "change_id", name="uq_watcher_deliveries_watcher_change"
        ),
    )
    op.create_index("ix_watcher_deliveries_watcher_id", "watcher_deliveries", ["watcher_id"])


def downgrade() -> None:
    op.drop_table("watcher_deliveries")
    op.drop_table("link_watchers")
