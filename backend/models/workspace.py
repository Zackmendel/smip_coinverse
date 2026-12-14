"""SQLAlchemy ORM models for V2.6 user allowlist and subscriber intelligence workspace."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    desc,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base

ALLOWED_USER_ROLES: tuple[str, ...] = ("admin", "subscriber")
ALLOWED_RESEARCH_REQUEST_TYPES: tuple[str, ...] = (
    "token_research",
    "onchain_activity",
    "price_movement",
)
ALLOWED_RESEARCH_REQUEST_STATUSES: tuple[str, ...] = (
    "pending",
    "claimed",
    "completed",
    "failed",
)


class User(Base):
    """Administrator-managed allowlisted wallet user (sole authoritative source of role & active state)."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'subscriber')", name="role_valid"),
        CheckConstraint("length(btrim(wallet_address)) > 0", name="wallet_non_empty"),
        CheckConstraint(
            "is_active = true OR deactivated_at IS NOT NULL",
            name="deactivated_requires_timestamp",
        ),
        Index("ix_users_role_active", "role", "is_active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    wallet_address: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    display_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class UserWatchlist(Base):
    """Subscriber personal watchlist item referencing exactly one asset or one pool."""

    __tablename__ = "user_watchlists"
    __table_args__ = (
        CheckConstraint(
            "(asset_id IS NOT NULL) <> (pool_id IS NOT NULL)",
            name="exact_one_target",
        ),
        Index(
            "uq_user_watchlists_user_asset",
            "user_id",
            "asset_id",
            unique=True,
            postgresql_where=text("asset_id IS NOT NULL"),
        ),
        Index(
            "uq_user_watchlists_user_pool",
            "user_id",
            "pool_id",
            unique=True,
            postgresql_where=text("pool_id IS NOT NULL"),
        ),
        Index("ix_user_watchlists_user_created", "user_id", desc("created_at")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), nullable=True
    )
    pool_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pools.id", ondelete="CASCADE"), nullable=True
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class UserAlertRule(Base):
    """Subscriber configurable alert rule over existing deterministic intelligence events."""

    __tablename__ = "user_alert_rules"
    __table_args__ = (
        CheckConstraint(
            "NOT (asset_id IS NOT NULL AND pool_id IS NOT NULL)",
            name="target_mutually_exclusive",
        ),
        CheckConstraint(
            "jsonb_typeof(event_types) = 'array'",
            name="event_types_array",
        ),
        CheckConstraint(
            "min_severity IN ('info', 'warning', 'critical')",
            name="min_severity_valid",
        ),
        CheckConstraint(
            "min_significance_score IS NULL OR (min_significance_score >= 0 AND min_significance_score <= 100)",
            name="min_significance_range",
        ),
        UniqueConstraint("id", "user_id", name="uq_user_alert_rules_id_user"),
        Index("ix_user_alert_rules_user_enabled", "user_id", "is_enabled"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), nullable=True
    )
    pool_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pools.id", ondelete="CASCADE"), nullable=True
    )
    event_types: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    min_severity: Mapped[str] = mapped_column(Text, nullable=False, server_default="warning")
    min_significance_score: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class UserAlertDelivery(Base):
    """Append-only immutable alert delivery log with composite tenant FK to user_alert_rules."""

    __tablename__ = "user_alert_deliveries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["rule_id", "user_id"],
            ["user_alert_rules.id", "user_alert_rules.user_id"],
            name="fk_user_alert_deliveries_rule_owner",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("id", "user_id", name="uq_user_alert_deliveries_id_user"),
        UniqueConstraint(
            "rule_id",
            "intelligence_event_id",
            name="user_alert_deliveries_idempotency",
        ),
        Index("ix_user_alert_deliveries_user_triggered", "user_id", desc("triggered_at")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    rule_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    intelligence_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("intelligence_events.id", ondelete="CASCADE"),
        nullable=False,
    )
    matched_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default="{}"
    )
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class UserAlertAcknowledgement(Base):
    """Append-only immutable alert acknowledgement log with composite tenant FK to user_alert_deliveries."""

    __tablename__ = "user_alert_acknowledgements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["delivery_id", "user_id"],
            ["user_alert_deliveries.id", "user_alert_deliveries.user_id"],
            name="fk_user_alert_acknowledgements_delivery_owner",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("delivery_id", name="user_alert_acknowledgements_idempotency"),
        Index("ix_user_alert_acknowledgements_user_ack", "user_id", desc("acknowledged_at")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    delivery_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    acknowledged_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class UserResearchRequest(Base):
    """Asynchronous subscriber private research request with idempotency, UTC quota, and lease state."""

    __tablename__ = "user_research_requests"
    __table_args__ = (
        CheckConstraint(
            "length(btrim(client_idempotency_key)) BETWEEN 1 AND 128",
            name="idempotency_key_len",
        ),
        CheckConstraint(
            "(report_type IN ('token_research', 'price_movement') "
            "AND scope_type = 'asset' AND asset_id IS NOT NULL AND pool_id IS NULL) "
            "OR (report_type = 'onchain_activity' AND ("
            "(scope_type = 'ecosystem' AND asset_id IS NULL AND pool_id IS NULL) "
            "OR (scope_type = 'pool' AND pool_id IS NOT NULL AND asset_id IS NULL)"
            "))",
            name="type_scope_target_valid",
        ),
        CheckConstraint(
            "status IN ('pending', 'claimed', 'completed', 'failed')",
            name="status_valid",
        ),
        CheckConstraint(
            "attempts >= 0 AND max_attempts >= 1 AND attempts <= max_attempts",
            name="attempts_bounds",
        ),
        CheckConstraint(
            "lease_expires_at IS NULL OR claimed_at IS NULL OR lease_expires_at > claimed_at",
            name="lease_after_claim",
        ),
        CheckConstraint(
            "failure_kind IS NULL OR failure_kind IN ('transient', 'permanent')",
            name="failure_kind_valid",
        ),
        CheckConstraint(
            "status <> 'completed' OR resulting_report_id IS NOT NULL",
            name="completed_requires_report",
        ),
        ForeignKeyConstraint(
            ["resulting_report_id", "user_id"],
            ["ai_reports.id", "ai_reports.owner_user_id"],
            name="fk_user_research_requests_report_owner",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "user_id",
            "client_idempotency_key",
            name="uq_user_research_requests_user_idempotency",
        ),
        Index("ix_user_research_requests_user_created", "user_id", desc("created_at")),
        Index("ix_user_research_requests_user_quota", "user_id", "quota_date_utc"),
        Index(
            "ix_user_research_requests_claimable",
            "next_retry_after",
            "created_at",
            postgresql_where=text("status = 'pending'"),
        ),
        Index(
            "ix_user_research_requests_stale_lease",
            "lease_expires_at",
            postgresql_where=text("status = 'claimed'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    quota_date_utc: Mapped[date] = mapped_column(Date, nullable=False)
    client_idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    report_type: Mapped[str] = mapped_column(Text, nullable=False)
    scope_type: Mapped[str] = mapped_column(Text, nullable=False)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    pool_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pools.id", ondelete="SET NULL"), nullable=True
    )
    custom_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    trigger_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="2")
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_retry_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    pipeline_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pipeline_runs.id", ondelete="SET NULL"), nullable=True
    )
    resulting_report_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    failure_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
