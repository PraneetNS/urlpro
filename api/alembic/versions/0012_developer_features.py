"""Phase 10: custom domains, API tokens, idempotency keys and signed webhooks.

Revision ID: 0012_developer_features
Revises: 0011_analytics
Create Date: 2026-12-31 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0012_developer_features"
down_revision: str | Sequence[str] | None = "0011_analytics"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _id() -> sa.Column:
    return sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True)


def _user() -> sa.Column:
    return sa.Column(
        "user_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )


def _time(name: str, *, now: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now() if now else None,
        nullable=not now,
    )


def upgrade() -> None:
    op.create_table(
        "domains",
        _id(),
        _user(),
        sa.Column("hostname", sa.String(length=253), nullable=False),
        sa.Column("verify_token", sa.String(length=64), nullable=False),
        _time("created_at", now=True),
        _time("verified_at"),
        sa.UniqueConstraint("user_id", "hostname", name="uq_domains_user_id_hostname"),
    )
    # Anyone may ask for a name, but only one account can prove it owns it.
    op.create_index(
        "uq_domains_verified_hostname",
        "domains",
        ["hostname"],
        unique=True,
        postgresql_where=sa.text("verified_at IS NOT NULL"),
    )
    op.add_column(
        "links",
        sa.Column(
            "domain_id",
            sa.BigInteger(),
            sa.ForeignKey("domains.id", name="fk_links_domain_id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.drop_constraint("uq_links_code", "links", type_="unique")
    op.create_index(
        "uq_links_code",
        "links",
        ["code"],
        unique=True,
        postgresql_where=sa.text("domain_id IS NULL"),
    )
    op.create_index(
        "uq_links_domain_id_code",
        "links",
        ["domain_id", "code"],
        unique=True,
        postgresql_where=sa.text("domain_id IS NOT NULL"),
    )

    op.create_table(
        "api_tokens",
        _id(),
        _user(),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("scopes", JSONB(), nullable=False),
        _time("created_at", now=True),
        _time("expires_at"),
        sa.UniqueConstraint("token_hash", name="uq_api_tokens_token_hash"),
    )
    op.create_index("ix_api_tokens_user_id", "api_tokens", ["user_id"])

    op.create_table(
        "idempotency_keys",
        _id(),
        sa.Column("scope", sa.String(length=80), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("response", JSONB(), nullable=True),
        _time("created_at", now=True),
        sa.UniqueConstraint("scope", "key_hash", name="uq_idempotency_keys_scope_key_hash"),
    )
    op.create_index("ix_idempotency_keys_created_at", "idempotency_keys", ["created_at"])

    op.create_table(
        "webhooks",
        _id(),
        _user(),
        sa.Column("url", sa.Text(), nullable=False),
        # Needed in readable form to sign each delivery.
        sa.Column("secret", sa.String(length=80), nullable=False),
        sa.Column("events", JSONB(), nullable=False),
        _time("created_at", now=True),
    )
    op.create_index("ix_webhooks_user_id", "webhooks", ["user_id"])
    op.create_table(
        "deliveries",
        _id(),
        sa.Column(
            "webhook_id",
            sa.BigInteger(),
            sa.ForeignKey("webhooks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event", sa.String(length=40), nullable=False),
        # Names the thing that happened, so it is announced once per webhook.
        sa.Column("event_key", sa.String(length=120), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        _time("next_attempt_at", now=True),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        _time("created_at", now=True),
        sa.CheckConstraint(
            "status IN ('pending', 'delivered', 'failed')", name="ck_deliveries_status"
        ),
        sa.UniqueConstraint("webhook_id", "event_key", name="uq_deliveries_webhook_id_event_key"),
    )
    op.create_index("ix_deliveries_status_next", "deliveries", ["status", "next_attempt_at"])


def downgrade() -> None:
    for table in ("deliveries", "webhooks", "idempotency_keys", "api_tokens"):
        op.drop_table(table)
    # Codes are unique across the whole table again, so links on custom domains cannot stay.
    op.execute("DELETE FROM links WHERE domain_id IS NOT NULL")
    op.drop_index("uq_links_domain_id_code", table_name="links")
    op.drop_index("uq_links_code", table_name="links")
    op.create_unique_constraint("uq_links_code", "links", ["code"])
    op.drop_column("links", "domain_id")
    op.drop_table("domains")
