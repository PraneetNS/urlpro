"""Phase 11: link-in-bio pages, preview cards and local threat feeds.

Revision ID: 0013_pages_threat_feeds
Revises: 0012_developer_features
Create Date: 2026-12-31 19:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0013_pages_threat_feeds"
down_revision: str | Sequence[str] | None = "0012_developer_features"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("links", sa.Column("card_title", sa.String(length=120), nullable=True))
    op.add_column("links", sa.Column("card_description", sa.String(length=300), nullable=True))
    # Set when an administrator overrules a feed, so the next import does not block it again.
    op.add_column(
        "links",
        sa.Column("threat_exempt", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_table(
        "threat_feeds",
        sa.Column("name", sa.String(length=40), primary_key=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("entry_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.create_table(
        "threat_entries",
        sa.Column(
            "feed",
            sa.String(length=40),
            sa.ForeignKey("threat_feeds.name", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("value_hash", sa.String(length=64), primary_key=True),
    )
    op.create_index("ix_threat_entries_value_hash", "threat_entries", ["value_hash"])
    op.create_table(
        "bio_pages",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.BigInteger(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slug", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("bio", sa.String(length=500), nullable=False),
        sa.Column("items", JSONB(), nullable=False),
        sa.Column("blocked", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("slug", name="uq_bio_pages_slug"),
    )
    op.create_index("ix_bio_pages_user_id", "bio_pages", ["user_id"])


def downgrade() -> None:
    op.drop_table("bio_pages")
    op.drop_table("threat_entries")
    op.drop_table("threat_feeds")
    for name in ("threat_exempt", "card_description", "card_title"):
        op.drop_column("links", name)
