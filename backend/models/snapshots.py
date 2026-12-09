from datetime import datetime
from decimal import Decimal
import uuid
from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    desc,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base


class TokenMarketSnapshot(Base):
    """Aggregated token-level market observations (distinct from pool-level metrics).

    Raw provider values are stored in unconstrained PostgreSQL NUMERIC columns
    with zero silent rounding or truncation. Every row retains its provider
    source and observation timestamp.
    """

    __tablename__ = "token_market_snapshots"
    __table_args__ = (
        UniqueConstraint("asset_id", "source", "observed_at", name="token_market_snapshots_idempotency"),
        Index("ix_token_market_snapshots_asset_observed", "asset_id", desc("observed_at")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), nullable=False
    )
    ingestion_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion_runs.id", ondelete="SET NULL"), nullable=True
    )
    raw_api_response_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("raw_api_responses.id", ondelete="SET NULL"), nullable=True, index=True
    )
    aggregated_price_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    aggregated_market_cap_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    aggregated_fdv_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    aggregated_volume_24h_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    price_change_24h_pct: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PoolSnapshot(Base):
    """Pool-specific liquidity, price, and trading volume observations.

    Explicitly separates pool-level prices and volumes from aggregated
    token-level market snapshots.
    """

    __tablename__ = "pool_snapshots"
    __table_args__ = (
        UniqueConstraint("pool_id", "source", "observed_at", name="pool_snapshots_idempotency"),
        Index("ix_pool_snapshots_pool_observed", "pool_id", desc("observed_at")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    pool_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pools.id", ondelete="CASCADE"), nullable=False
    )
    ingestion_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion_runs.id", ondelete="SET NULL"), nullable=True
    )
    raw_api_response_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("raw_api_responses.id", ondelete="SET NULL"), nullable=True, index=True
    )
    pool_base_price_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    pool_quote_price_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    pool_liquidity_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    pool_volume_24h_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    pool_volume_1h_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    pool_fdv_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    pool_market_cap_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    buys_24h: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sells_24h: Mapped[int | None] = mapped_column(Integer, nullable=True)
    unique_traders_24h: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_change_24h_pct: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    locked_liquidity_pct: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
