from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Link(Base):
    __tablename__ = "links"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'dead', 'blocked', 'deleted')",
            name="ck_links_status",
        ),
        UniqueConstraint("code", name="uq_links_code"),
        Index("ix_links_next_check_at", "next_check_at"),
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
