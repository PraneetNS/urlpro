"""Phase 7: accounts, link ownership, destination edits, access controls and gates.

Revision ID: 0009_accounts_link_controls
Revises: 0008_net_changes_and_notice
Create Date: 2026-12-31 15:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_accounts_link_controls"
down_revision: str | Sequence[str] | None = "0008_net_changes_and_notice"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REV_TABLES = ("links", "snapshots", "changes", "risk_checks")


def _id_column() -> sa.Column:
    return sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True)


def _created_at(name: str = "created_at") -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _link_fk() -> sa.Column:
    return sa.Column(
        "link_id",
        sa.BigInteger(),
        sa.ForeignKey("links.id", ondelete="CASCADE"),
        nullable=False,
    )


def upgrade() -> None:
    op.create_table(
        "users",
        _id_column(),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        _created_at(),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )
    op.create_table(
        "user_sessions",
        _id_column(),
        sa.Column(
            "user_id",
            sa.BigInteger(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        _created_at(),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("token_hash", name="uq_user_sessions_token_hash"),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])

    # destination_rev ties every stored observation to the destination it was made of.
    for table in _REV_TABLES:
        op.add_column(
            table,
            sa.Column("destination_rev", sa.Integer(), server_default="0", nullable=False),
        )
    op.add_column(
        "links",
        sa.Column(
            "owner_id",
            sa.BigInteger(),
            sa.ForeignKey("users.id", name="fk_links_owner_id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "links", sa.Column("redirect_type", sa.Integer(), server_default="302", nullable=False)
    )
    for name in ("starts_at", "expires_at", "disabled_at", "destination_changed_at"):
        op.add_column("links", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.add_column("links", sa.Column("max_clicks", sa.Integer(), nullable=True))
    op.add_column(
        "links", sa.Column("click_count", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column("links", sa.Column("gate_type", sa.String(length=16), nullable=True))
    op.add_column("links", sa.Column("gate_hash", sa.String(length=255), nullable=True))
    op.create_index("ix_links_owner_id", "links", ["owner_id"])
    op.create_check_constraint("ck_links_redirect_type", "links", "redirect_type IN (301, 302)")
    op.create_check_constraint(
        "ck_links_max_clicks", "links", "max_clicks IS NULL OR max_clicks > 0"
    )
    op.create_check_constraint(
        "ck_links_gate",
        "links",
        "(gate_type IS NULL AND gate_hash IS NULL)"
        " OR (gate_type = 'password' AND gate_hash IS NOT NULL)"
        " OR (gate_type = 'code' AND gate_hash IS NULL)",
    )
    op.create_check_constraint(
        "ck_links_permanent_plain",
        "links",
        "redirect_type = 302 OR (gate_type IS NULL AND starts_at IS NULL"
        " AND expires_at IS NULL AND max_clicks IS NULL AND destination_rev = 0)",
    )

    op.create_table(
        "link_edits",
        _id_column(),
        _link_fk(),
        sa.Column("old_url", sa.Text(), nullable=False),
        sa.Column("new_url", sa.Text(), nullable=False),
        _created_at("edited_at"),
    )
    op.create_index("ix_link_edits_link_id", "link_edits", ["link_id"])

    op.create_table(
        "gate_codes",
        _id_column(),
        _link_fk(),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        _created_at(),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("link_id", "code_hash", name="uq_gate_codes_link_id_code_hash"),
    )

    op.create_table(
        "attempt_counters",
        sa.Column("key", sa.String(length=80), primary_key=True),
        sa.Column("window_start", sa.BigInteger(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
    )
    op.create_index("ix_attempt_counters_window_start", "attempt_counters", ["window_start"])


def downgrade() -> None:
    op.drop_table("attempt_counters")
    op.drop_table("gate_codes")
    op.drop_table("link_edits")
    for name in (
        "ck_links_permanent_plain",
        "ck_links_gate",
        "ck_links_max_clicks",
        "ck_links_redirect_type",
    ):
        op.drop_constraint(name, "links", type_="check")
    op.drop_index("ix_links_owner_id", table_name="links")
    for name in (
        "gate_hash",
        "gate_type",
        "click_count",
        "max_clicks",
        "destination_changed_at",
        "disabled_at",
        "expires_at",
        "starts_at",
        "redirect_type",
        "owner_id",
    ):
        op.drop_column("links", name)
    for table in reversed(_REV_TABLES):
        op.drop_column(table, "destination_rev")
    op.drop_table("user_sessions")
    op.drop_table("users")
