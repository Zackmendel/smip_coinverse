"""PostgreSQL-backed challenge and session models for single-administrator Solana wallet auth."""

from datetime import datetime
import uuid
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, Text, desc, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base


class AdminAuthChallenge(Base):
    """Short-lived, single-use Solana wallet sign-in challenge persisted in PostgreSQL."""

    __tablename__ = "admin_auth_challenges"
    __table_args__ = (
        CheckConstraint("expires_at > issued_at", name="expires_after_issued"),
        Index("ix_admin_auth_challenges_wallet_expires", "wallet_address", desc("expires_at")),
        Index("ix_admin_auth_challenges_expires", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    nonce: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    wallet_address: Mapped[str] = mapped_column(Text, nullable=False)
    domain: Mapped[str] = mapped_column(Text, nullable=False)
    origin: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AdminAuthSession(Base):
    """Revocable, expiring administrator session backed by an HMAC-hashed opaque cookie token."""

    __tablename__ = "admin_auth_sessions"
    __table_args__ = (
        CheckConstraint("expires_at > issued_at", name="expires_after_issued"),
        CheckConstraint(
            "revoked_at IS NOT NULL OR user_id IS NOT NULL",
            name="active_requires_user",
        ),
        Index("ix_admin_auth_sessions_wallet_expires", "wallet_address", desc("expires_at")),
        Index("ix_admin_auth_sessions_user_expires", "user_id", desc("expires_at")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    csrf_token: Mapped[str] = mapped_column(Text, nullable=False)
    wallet_address: Mapped[str] = mapped_column(Text, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ApiRateLimitBucket(Base):
    """PostgreSQL UNLOGGED fixed-window distributed rate-limit counter (V2.7-C1).

    Accepted limitation: an unclean PostgreSQL crash/restart resets UNLOGGED buckets.
    """

    __tablename__ = "api_rate_limit_buckets"
    __table_args__ = (
        CheckConstraint(
            "length(btrim(bucket_key)) BETWEEN 1 AND 128",
            name="key_len",
        ),
        CheckConstraint("request_count >= 1", name="count_positive"),
        CheckConstraint("window_expires_at > window_start", name="window_valid"),
        Index("ix_api_rate_limit_buckets_expires", "window_expires_at"),
        {"prefixes": ["UNLOGGED"]},
    )

    bucket_key: Mapped[str] = mapped_column(Text, primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    window_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    request_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
