from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Identity,
    Index,
    Numeric,
    Text,
    UniqueConstraint,
    desc,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base

DEFAULT_SENTIMENT_METHODOLOGY_VERSION: str = "smip-sentiment-v1.0"

ALLOWED_SENTIMENT_STATUSES: tuple[str, ...] = (
    "computed",
    "insufficient_data",
)

ALLOWED_SENTIMENT_CLASSIFICATIONS: tuple[str, ...] = (
    "bearish",
    "moderately_bearish",
    "neutral",
    "moderately_bullish",
    "bullish",
)

ALLOWED_SENTIMENT_CONFIDENCES: tuple[str, ...] = (
    "low",
    "medium",
    "high",
)

ALLOWED_ONCHAIN_ACTIVITY_SCOPES: tuple[str, ...] = (
    "dex_aggregate",
    "network",
)


class MarketSentimentSnapshot(Base):
    """Immutable deterministic composite market sentiment observation (V2.5).

    Stores exact Decimal values in unconstrained PostgreSQL NUMERIC columns.
    When `status == 'insufficient_data'`, `composite_score` and `classification`
    must be NULL and `confidence` must be `'low'`.
    """

    __tablename__ = "market_sentiment_snapshots"
    __table_args__ = (
        CheckConstraint("window_end >= window_start", name="window_valid"),
        CheckConstraint(
            "length(btrim(methodology_version)) > 0",
            name="methodology_non_empty",
        ),
        CheckConstraint(
            "status IN ('computed', 'insufficient_data')",
            name="status_valid",
        ),
        CheckConstraint(
            "classification IS NULL OR classification IN ("
            "'bearish', 'moderately_bearish', 'neutral', 'moderately_bullish', 'bullish'"
            ")",
            name="classification_valid",
        ),
        CheckConstraint(
            "confidence IN ('low', 'medium', 'high')",
            name="confidence_valid",
        ),
        CheckConstraint(
            "pillar_completeness >= 0 AND pillar_completeness <= 1",
            name="completeness_range",
        ),
        CheckConstraint(
            "composite_score IS NULL OR (composite_score >= 0 AND composite_score <= 100)",
            name="score_range",
        ),
        CheckConstraint(
            "(status = 'computed' AND composite_score IS NOT NULL AND classification IS NOT NULL) "
            "OR (status = 'insufficient_data' AND composite_score IS NULL AND classification IS NULL AND confidence = 'low')",
            name="status_score_consistency",
        ),
        UniqueConstraint(
            "methodology_version",
            "window_start",
            "window_end",
            name="market_sentiment_snapshots_idempotency",
        ),
        Index(
            "ix_market_sentiment_snapshots_method_computed",
            "methodology_version",
            desc("computed_at"),
        ),
        Index(
            "ix_market_sentiment_snapshots_computed_at",
            desc("computed_at"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    methodology_version: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=DEFAULT_SENTIMENT_METHODOLOGY_VERSION
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    composite_score: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    classification: Mapped[str | None] = mapped_column(Text, nullable=True)
    pillar_completeness: Mapped[Decimal] = mapped_column(Numeric(), nullable=False)
    confidence: Mapped[str] = mapped_column(Text, nullable=False)
    contributing_indicators: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default="{}"
    )
    coverage_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default="{}"
    )
    limitations: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default="[]"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OnchainActivitySnapshot(Base):
    """Immutable deterministic on-chain / DEX activity telemetry snapshot (V2.5).

    Strictly separates tracked DEX aggregate metrics (`activity_scope='dex_aggregate'`)
    from Solana RPC network throughput telemetry (`activity_scope='network'`).
    """

    __tablename__ = "onchain_activity_snapshots"
    __table_args__ = (
        CheckConstraint("window_end >= window_start", name="window_valid"),
        CheckConstraint(
            "activity_scope IN ('dex_aggregate', 'network')",
            name="scope_valid",
        ),
        CheckConstraint(
            "length(btrim(source_provider)) > 0",
            name="source_non_empty",
        ),
        UniqueConstraint(
            "activity_scope",
            "source_provider",
            "window_start",
            "window_end",
            name="onchain_activity_snapshots_idempotency",
        ),
        Index(
            "ix_onchain_activity_snapshots_scope_computed",
            "activity_scope",
            desc("computed_at"),
        ),
        Index(
            "ix_onchain_activity_snapshots_computed_at",
            desc("computed_at"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    activity_scope: Mapped[str] = mapped_column(Text, nullable=False)
    source_provider: Mapped[str] = mapped_column(Text, nullable=False)
    is_exhaustive: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    is_stale: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    metrics_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default="{}"
    )
    coverage_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default="{}"
    )
    limitations: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default="[]"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
