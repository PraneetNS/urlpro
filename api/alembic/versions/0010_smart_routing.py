"""Phase 8: device, geo and language rules and A/B variants.

Every routed destination is a hidden child link, so it gets its own snapshots, risk checks
and change history from the same worker that serves ordinary links.

Revision ID: 0010_smart_routing
Revises: 0009_accounts_link_controls
Create Date: 2026-12-31 16:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_smart_routing"
down_revision: str | Sequence[str] | None = "0009_accounts_link_controls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PLAIN = (
    "redirect_type = 302 OR (gate_type IS NULL AND starts_at IS NULL"
    " AND expires_at IS NULL AND max_clicks IS NULL AND destination_rev = 0"
)


def _fk(name: str, target: str = "links.id") -> sa.Column:
    return sa.Column(
        name, sa.BigInteger(), sa.ForeignKey(target, ondelete="CASCADE"), nullable=False
    )


def upgrade() -> None:
    op.add_column(
        "links",
        sa.Column(
            "parent_id",
            sa.BigInteger(),
            sa.ForeignKey("links.id", name="fk_links_parent_id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.add_column(
        "links",
        sa.Column("has_routing", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_index("ix_links_parent_id", "links", ["parent_id"])
    op.drop_constraint("ck_links_permanent_plain", "links", type_="check")
    op.create_check_constraint(
        "ck_links_permanent_plain", "links", _PLAIN + " AND NOT has_routing)"
    )
    # A routed destination that is added has no old URL; a removed one has no new URL.
    op.alter_column("link_edits", "old_url", existing_type=sa.Text(), nullable=True)
    op.alter_column("link_edits", "new_url", existing_type=sa.Text(), nullable=True)

    op.create_table(
        "rules",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        _fk("link_id"),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("device", sa.String(length=8), nullable=True),
        sa.Column("os", sa.String(length=8), nullable=True),
        sa.Column("country", sa.String(length=2), nullable=True),
        sa.Column("region", sa.String(length=3), nullable=True),
        sa.Column("language", sa.String(length=35), nullable=True),
        _fk("destination_id"),
        sa.CheckConstraint("kind IN ('geo', 'device')", name="ck_rules_kind"),
    )
    op.create_index("ix_rules_link_id", "rules", ["link_id"])
    op.create_index("ix_rules_destination_id", "rules", ["destination_id"])
    op.create_table(
        "variants",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        _fk("link_id"),
        sa.Column("weight", sa.Integer(), nullable=False),
        _fk("destination_id"),
        sa.CheckConstraint("weight BETWEEN 1 AND 100", name="ck_variants_weight"),
        sa.UniqueConstraint("link_id", "destination_id", name="uq_variants_link_destination"),
    )
    op.create_index("ix_variants_destination_id", "variants", ["destination_id"])


def downgrade() -> None:
    op.drop_table("variants")
    op.drop_table("rules")
    op.execute("DELETE FROM link_edits WHERE old_url IS NULL OR new_url IS NULL")
    op.alter_column("link_edits", "new_url", existing_type=sa.Text(), nullable=False)
    op.alter_column("link_edits", "old_url", existing_type=sa.Text(), nullable=False)
    op.execute("DELETE FROM links WHERE parent_id IS NOT NULL")
    op.drop_constraint("ck_links_permanent_plain", "links", type_="check")
    op.create_check_constraint("ck_links_permanent_plain", "links", _PLAIN + ")")
    op.drop_index("ix_links_parent_id", table_name="links")
    op.drop_column("links", "has_routing")
    op.drop_column("links", "parent_id")
