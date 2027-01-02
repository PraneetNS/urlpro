from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Link(Base):
    __tablename__ = "links"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'dead', 'blocked', 'deleted')",
            name="ck_links_status",
        ),
        CheckConstraint("redirect_type IN (301, 302)", name="ck_links_redirect_type"),
        CheckConstraint("max_clicks IS NULL OR max_clicks > 0", name="ck_links_max_clicks"),
        CheckConstraint(
            "(gate_type IS NULL AND gate_hash IS NULL)"
            " OR (gate_type = 'password' AND gate_hash IS NOT NULL)"
            " OR (gate_type = 'code' AND gate_hash IS NULL)",
            name="ck_links_gate",
        ),
        CheckConstraint(
            "redirect_type = 302 OR (gate_type IS NULL AND starts_at IS NULL"
            " AND expires_at IS NULL AND max_clicks IS NULL AND destination_rev = 0"
            " AND NOT has_routing)",
            name="ck_links_permanent_plain",
        ),
        # A code is unique within its domain; no domain means our own.
        Index(
            "uq_links_code",
            "code",
            unique=True,
            postgresql_where=text("domain_id IS NULL"),
            sqlite_where=text("domain_id IS NULL"),
        ),
        Index(
            "uq_links_domain_id_code",
            "domain_id",
            "code",
            unique=True,
            postgresql_where=text("domain_id IS NOT NULL"),
            sqlite_where=text("domain_id IS NOT NULL"),
        ),
        Index("ix_links_next_check_at", "next_check_at"),
        Index("ix_links_owner_id", "owner_id"),
        Index("ix_links_parent_id", "parent_id"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    target_url: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), server_default="active", nullable=False)
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    owner_token_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    snapshot_skip_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)
    first_failure_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    owner_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Set on routed destinations, which are hidden links reached only through their parent.
    parent_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=True
    )
    card_title: Mapped[str | None] = mapped_column(String(120), nullable=True)
    card_description: Mapped[str | None] = mapped_column(String(300), nullable=True)
    threat_exempt: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), nullable=False
    )
    domain_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("domains.id", ondelete="CASCADE"), nullable=True
    )
    domain: Mapped["Domain | None"] = relationship()
    has_routing: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), nullable=False)
    redirect_type: Mapped[int] = mapped_column(Integer, server_default="302", nullable=False)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    max_clicks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    click_count: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)
    gate_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    gate_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    destination_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    destination_rev: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)

    @property
    def host(self) -> str | None:
        """The custom domain this link lives on, if any."""
        return self.domain.hostname if self.domain_id is not None else None

    @property
    def key(self) -> str:
        """Names the link across domains, for caches."""
        return f"{self.host}/{self.code}" if self.host else self.code


class Snapshot(Base):
    __tablename__ = "snapshots"
    __table_args__ = (Index("ix_snapshots_link_id_fetched_at", "link_id", "fetched_at"),)

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    paragraphs: Mapped[list[Any]] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"),
        server_default=text("'[]'"),
        nullable=False,
    )
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_candidate: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), nullable=False
    )
    destination_rev: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)


class Change(Base):
    __tablename__ = "changes"
    __table_args__ = (
        CheckConstraint("importance IN ('low', 'medium', 'high')", name="ck_changes_importance"),
        Index("ix_changes_link_id", "link_id"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    from_snapshot: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("snapshots.id", ondelete="CASCADE"), nullable=False
    )
    to_snapshot: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("snapshots.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    before_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    importance: Mapped[str] = mapped_column(String(16), server_default="low", nullable=False)
    confirmed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), nullable=False)
    dismissed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), nullable=False)
    notice_worthy: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), nullable=False
    )
    destination_rev: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)


class NetChange(Base):
    __tablename__ = "net_changes"
    __table_args__ = (
        CheckConstraint(
            "importance IN ('low', 'medium', 'high')",
            name="ck_net_changes_importance",
        ),
        Index("ix_net_changes_link_id", "link_id"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    from_snapshot: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("snapshots.id", ondelete="CASCADE"), nullable=False
    )
    to_snapshot: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("snapshots.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    before_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    importance: Mapped[str] = mapped_column(String(16), server_default="low", nullable=False)
    notice_worthy: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), nullable=False
    )
    dismissed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), nullable=False)


class RiskCheck(Base):
    __tablename__ = "risk_checks"
    __table_args__ = (
        CheckConstraint("level IN ('low', 'caution', 'high')", name="ck_risk_checks_level"),
        Index("ix_risk_checks_link_id_checked_at", "link_id", "checked_at"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    reasons: Mapped[list[Any]] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"),
        server_default=text("'[]'"),
        nullable=False,
    )
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    destination_rev: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (Index("ix_reports_link_id", "link_id"),)

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    change_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("changes.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    resolved: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), nullable=False)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed')",
            name="ck_jobs_status",
        ),
        Index("ix_jobs_run_at_locked_at", "locked_at", "run_at"),
        Index("ix_jobs_status_run_at", "status", "run_at"),
        Index("ix_jobs_link_id", "link_id"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), server_default="pending", nullable=False)
    run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    attempts: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("email", name="uq_users_email"),)

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class UserSession(Base):
    __tablename__ = "user_sessions"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_user_sessions_token_hash"),
        Index("ix_user_sessions_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LinkEdit(Base):
    __tablename__ = "link_edits"
    __table_args__ = (Index("ix_link_edits_link_id", "link_id"),)

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    old_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    edited_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class GateCode(Base):
    """A single-use access code. Only its hash is stored."""

    __tablename__ = "gate_codes"
    __table_args__ = (
        UniqueConstraint("link_id", "code_hash", name="uq_gate_codes_link_id_code_hash"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AttemptCounter(Base):
    """Fixed-window counters for guessing limits, shared by every API process."""

    __tablename__ = "attempt_counters"
    __table_args__ = (Index("ix_attempt_counters_window_start", "window_start"),)

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    window_start: Mapped[int] = mapped_column(BigInteger, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)


class Rule(Base):
    __tablename__ = "rules"
    __table_args__ = (
        CheckConstraint("kind IN ('geo', 'device')", name="ck_rules_kind"),
        Index("ix_rules_link_id", "link_id"),
        Index("ix_rules_destination_id", "destination_id"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    device: Mapped[str | None] = mapped_column(String(8), nullable=True)
    os: Mapped[str | None] = mapped_column(String(8), nullable=True)
    country: Mapped[str | None] = mapped_column(String(2), nullable=True)
    region: Mapped[str | None] = mapped_column(String(3), nullable=True)
    language: Mapped[str | None] = mapped_column(String(35), nullable=True)
    destination_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )


class Variant(Base):
    __tablename__ = "variants"
    __table_args__ = (
        CheckConstraint("weight BETWEEN 1 AND 100", name="ck_variants_weight"),
        UniqueConstraint("link_id", "destination_id", name="uq_variants_link_destination"),
        Index("ix_variants_destination_id", "destination_id"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    weight: Mapped[int] = mapped_column(Integer, nullable=False)
    destination_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )


class ClickEvent(Base):
    """One visit, kept for a limited time. Holds no IP address."""

    __tablename__ = "click_events"
    __table_args__ = (
        CheckConstraint("kind IN ('human', 'preview', 'crawler')", name="ck_click_events_kind"),
        Index("ix_click_events_occurred_at", "occurred_at"),
        Index("ix_click_events_link_id", "link_id"),
        Index("ix_click_events_destination_id", "destination_id"),
    )

    event_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    destination_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    country: Mapped[str | None] = mapped_column(String(2), nullable=True)
    device: Mapped[str] = mapped_column(String(8), nullable=False)
    referrer: Mapped[str | None] = mapped_column(String(253), nullable=True)
    source: Mapped[str] = mapped_column(String(8), nullable=False)


class DailyStat(Base):
    """Clicks per link, UTC day and visitor kind, split by one dimension at a time."""

    __tablename__ = "daily_stats"

    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    dimension: Mapped[str] = mapped_column(String(12), primary_key=True)
    value: Mapped[str] = mapped_column(String(253), primary_key=True)
    clicks: Mapped[int] = mapped_column(Integer, nullable=False)


def _json(nullable: bool = False) -> Mapped[Any]:
    return mapped_column(JSONB().with_variant(JSON, "sqlite"), nullable=nullable)


def _pk() -> Mapped[int]:
    return mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )


def _user_fk() -> Mapped[int]:
    return mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Domain(Base):
    __tablename__ = "domains"
    __table_args__ = (
        UniqueConstraint("user_id", "hostname", name="uq_domains_user_id_hostname"),
        Index(
            "uq_domains_verified_hostname",
            "hostname",
            unique=True,
            postgresql_where=text("verified_at IS NOT NULL"),
            sqlite_where=text("verified_at IS NOT NULL"),
        ),
    )

    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user_fk()
    hostname: Mapped[str] = mapped_column(String(253), nullable=False)
    verify_token: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = _created()
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ApiToken(Base):
    __tablename__ = "api_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_api_tokens_token_hash"),
        Index("ix_api_tokens_user_id", "user_id"),
    )

    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user_fk()
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    scopes: Mapped[list[str]] = _json()
    created_at: Mapped[datetime] = _created()
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("scope", "key_hash", name="uq_idempotency_keys_scope_key_hash"),
        Index("ix_idempotency_keys_created_at", "created_at"),
    )

    id: Mapped[int] = _pk()
    scope: Mapped[str] = mapped_column(String(80), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response: Mapped[dict[str, Any] | None] = _json(nullable=True)
    created_at: Mapped[datetime] = _created()


class Webhook(Base):
    __tablename__ = "webhooks"
    __table_args__ = (Index("ix_webhooks_user_id", "user_id"),)

    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user_fk()
    url: Mapped[str] = mapped_column(Text, nullable=False)
    secret: Mapped[str] = mapped_column(String(80), nullable=False)
    events: Mapped[list[str]] = _json()
    created_at: Mapped[datetime] = _created()


class Delivery(Base):
    __tablename__ = "deliveries"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'delivered', 'failed')", name="ck_deliveries_status"
        ),
        UniqueConstraint("webhook_id", "event_key", name="uq_deliveries_webhook_id_event_key"),
        Index("ix_deliveries_status_next", "status", "next_attempt_at"),
    )

    id: Mapped[int] = _pk()
    webhook_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("webhooks.id", ondelete="CASCADE"), nullable=False
    )
    event: Mapped[str] = mapped_column(String(40), nullable=False)
    event_key: Mapped[str] = mapped_column(String(120), nullable=False)
    payload: Mapped[dict[str, Any]] = _json()
    status: Mapped[str] = mapped_column(String(16), server_default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)
    next_attempt_at: Mapped[datetime] = _created()
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = _created()


class ThreatFeed(Base):
    __tablename__ = "threat_feeds"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    entry_count: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)


class ThreatEntry(Base):
    __tablename__ = "threat_entries"
    __table_args__ = (Index("ix_threat_entries_value_hash", "value_hash"),)

    feed: Mapped[str] = mapped_column(
        String(40), ForeignKey("threat_feeds.name", ondelete="CASCADE"), primary_key=True
    )
    value_hash: Mapped[str] = mapped_column(String(64), primary_key=True)


class BioPage(Base):
    __tablename__ = "bio_pages"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_bio_pages_slug"),
        Index("ix_bio_pages_user_id", "user_id"),
    )

    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user_fk()
    slug: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    bio: Mapped[str] = mapped_column(String(500), nullable=False)
    # [{"title": ..., "link_id": ...}] in display order.
    items: Mapped[list[dict[str, Any]]] = _json()
    blocked: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), nullable=False)
    created_at: Mapped[datetime] = _created()


class PasswordReset(Base):
    """A single-use token sent by email. Only its hash is stored."""

    __tablename__ = "password_resets"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_password_resets_token_hash"),
        Index("ix_password_resets_user_id", "user_id"),
    )

    id: Mapped[int] = _pk()
    user_id: Mapped[int] = _user_fk()
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LinkWatcher(Base):
    """Email subscriber watching a link for confirmed changes."""

    __tablename__ = "link_watchers"
    __table_args__ = (
        UniqueConstraint("link_id", "email", name="uq_link_watchers_link_email"),
        UniqueConstraint("unsubscribe_token_hash", name="uq_link_watchers_unsub_hash"),
        Index("ix_link_watchers_link_id", "link_id"),
        Index("ix_link_watchers_confirm_hash", "confirm_token_hash"),
    )

    id: Mapped[int] = _pk()
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    confirm_token_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    unsubscribe_token_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    # Kept readable, unlike other tokens, because every alert email repeats it. All it can do is
    # stop emails to an address this row already holds.
    unsubscribe_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confirmed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), nullable=False)
    unsubscribed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = _created()


class WatcherDelivery(Base):
    """Deduplication ledger so multiple workers never send duplicate watch emails."""

    __tablename__ = "watcher_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "watcher_id", "change_id", name="uq_watcher_deliveries_watcher_change"
        ),
        Index("ix_watcher_deliveries_watcher_id", "watcher_id"),
    )

    id: Mapped[int] = _pk()
    watcher_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("link_watchers.id", ondelete="CASCADE"), nullable=False
    )
    change_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("changes.id", ondelete="CASCADE"), nullable=False
    )
    sent_at: Mapped[datetime] = _created()
