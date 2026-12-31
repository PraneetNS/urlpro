"""Phase 9: click events and daily totals. No IP address is stored.

Revision ID: 0011_analytics
Revises: 0010_smart_routing
Create Date: 2026-12-31 17:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_analytics"
down_revision: str | Sequence[str] | None = "0010_smart_routing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _link_fk(name: str) -> sa.Column:
    return sa.Column(
        name, sa.BigInteger(), sa.ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "click_events",
        # Chosen by the API, so an event that is delivered twice is stored once.
        sa.Column("event_id", sa.Uuid(), primary_key=True),
        _link_fk("link_id"),
        _link_fk("destination_id"),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("country", sa.String(length=2), nullable=True),
        sa.Column("device", sa.String(length=8), nullable=False),
        sa.Column("referrer", sa.String(length=253), nullable=True),
        sa.Column("source", sa.String(length=8), nullable=False),
        sa.CheckConstraint("kind IN ('human', 'preview', 'crawler')", name="ck_click_events_kind"),
    )
    op.create_index("ix_click_events_occurred_at", "click_events", ["occurred_at"])
    op.create_index("ix_click_events_link_id", "click_events", ["link_id"])
    op.create_index("ix_click_events_destination_id", "click_events", ["destination_id"])
    op.create_table(
        "daily_stats",
        sa.Column(
            "link_id",
            sa.BigInteger(),
            sa.ForeignKey("links.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("kind", sa.String(length=8), primary_key=True),
        sa.Column("dimension", sa.String(length=12), primary_key=True),
        sa.Column("value", sa.String(length=253), primary_key=True),
        sa.Column("clicks", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("daily_stats")
    op.drop_table("click_events")
