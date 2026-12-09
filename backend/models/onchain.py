from datetime import datetime
from decimal import Decimal
import uuid
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    desc,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base


class OhlcvCandle(Base):
    """Pool-level OHLCV candlesticks with unconstrained raw numeric precision."""

    __tablename__ = "ohlcv_candles"
    __table_args__ = (
        CheckConstraint("timeframe IN ('minute', 'hour', 'day')", name="timeframe_valid"),
        UniqueConstraint("pool_id", "timeframe", "source", "open_time", name="ohlcv_candles_idempotency"),
        Index("ix_ohlcv_candles_pool_tf_time", "pool_id", "timeframe", desc("open_time")),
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
    timeframe: Mapped[str] = mapped_column(Text, nullable=False)
    open_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    open: Mapped[Decimal] = mapped_column(Numeric(), nullable=False)
    high: Mapped[Decimal] = mapped_column(Numeric(), nullable=False)
    low: Mapped[Decimal] = mapped_column(Numeric(), nullable=False)
    close: Mapped[Decimal] = mapped_column(Numeric(), nullable=False)
    pool_volume_usd: Mapped[Decimal] = mapped_column(Numeric(), nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PoolTrade(Base):
    """Pool-level DEX trades. Solana tx_hash signatures are 87-88 chars (VARCHAR(128))."""

    __tablename__ = "pool_trades"
    __table_args__ = (
        CheckConstraint("kind IN ('buy', 'sell')", name="kind_valid"),
        UniqueConstraint("pool_id", "source", "external_trade_id", name="pool_trades_idempotency"),
        Index("ix_pool_trades_pool_traded", "pool_id", desc("traded_at")),
        Index("ix_pool_trades_tx_hash", "tx_hash"),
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
    external_trade_id: Mapped[str] = mapped_column(Text, nullable=False)
    tx_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    block_number: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tx_from_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    from_token_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    to_token_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    from_token_amount: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    to_token_amount: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    price_from_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    price_to_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    pool_volume_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    is_anomalous: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    traded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TokenHolderSnapshot(Base):
    """Token holder/account snapshot explicitly distinguishing token accounts from wallet owners.

    - subject_type='token_account': SPL token account address (e.g., Solana getTokenLargestAccounts).
    - subject_type='wallet_owner': Verified wallet owner address (requires owner_address IS NOT NULL).
    - subject_type='provider_unclassified': Provider-reported holder address where owner vs. token
      account resolution is not guaranteed (e.g., CoinGecko Onchain top_holders).
    """

    __tablename__ = "token_holder_snapshots"
    __table_args__ = (
        CheckConstraint(
            "subject_type IN ('token_account', 'wallet_owner', 'provider_unclassified')",
            name="subject_type_valid",
        ),
        CheckConstraint(
            "(subject_type <> 'wallet_owner') OR (owner_address IS NOT NULL)",
            name="wallet_owner_requires_owner_address",
        ),
        CheckConstraint(
            "(subject_type <> 'token_account') OR (token_account_address IS NOT NULL)",
            name="token_account_requires_account_address",
        ),
        UniqueConstraint(
            "asset_id",
            "source",
            "subject_type",
            "subject_address",
            "observed_at",
            name="token_holder_snapshots_idempotency",
        ),
        Index("ix_token_holder_snapshots_asset_observed_rank", "asset_id", desc("observed_at"), "rank"),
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
    subject_type: Mapped[str] = mapped_column(Text, nullable=False)
    subject_address: Mapped[str] = mapped_column(String(64), nullable=False)
    token_account_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    owner_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rank: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    label: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_lp_or_program: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    pct_supply: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    value_usd: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    total_supply_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    slot: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class NewsItem(Base):
    """Ingested crypto market news articles deduplicated by canonical URL."""

    __tablename__ = "news_items"
    __table_args__ = (
        Index("ix_news_items_published_at", desc("published_at")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ingestion_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion_runs.id", ondelete="SET NULL"), nullable=True
    )
    raw_api_response_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("raw_api_responses.id", ondelete="SET NULL"), nullable=True, index=True
    )
    url: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    source_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    author: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    item_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    related_coin_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default="[]"
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source: Mapped[str] = mapped_column(Text, nullable=False, server_default="coingecko")
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
