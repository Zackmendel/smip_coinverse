from datetime import datetime
from decimal import Decimal
import uuid
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.db.base import Base


class Asset(Base):
    """Master registry of tracked Solana tokens."""

    __tablename__ = "assets"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    mint_address: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    coingecko_id: Mapped[str | None] = mapped_column(Text, nullable=True, unique=True)
    symbol: Mapped[str | None] = mapped_column(Text, nullable=True)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    decimals: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    total_supply: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    token_pools: Mapped[list["TokenPool"]] = relationship(
        back_populates="asset", cascade="all, delete-orphan"
    )


class Dex(Base):
    """Registry of Solana decentralized exchanges."""

    __tablename__ = "dexes"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    pools: Mapped[list["Pool"]] = relationship(back_populates="dex")


class Pool(Base):
    """Registry of on-chain DEX liquidity pools."""

    __tablename__ = "pools"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    pool_address: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    dex_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("dexes.id", ondelete="SET NULL"), nullable=True
    )
    network: Mapped[str] = mapped_column(Text, nullable=False, server_default="solana")
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    pool_fee_pct: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    pool_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    dex: Mapped["Dex | None"] = relationship(back_populates="pools")
    token_pools: Mapped[list["TokenPool"]] = relationship(
        back_populates="pool", cascade="all, delete-orphan"
    )


class TokenPool(Base):
    """Association between assets and liquidity pools (0=base, 1=quote)."""

    __tablename__ = "token_pools"
    __table_args__ = (
        CheckConstraint("token_position IN (0, 1)", name="token_position_valid"),
        Index("ix_token_pools_pool_position", "pool_id", "token_position"),
    )

    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True
    )
    pool_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pools.id", ondelete="CASCADE"), primary_key=True
    )
    token_position: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    asset: Mapped["Asset"] = relationship(back_populates="token_pools")
    pool: Mapped["Pool"] = relationship(back_populates="token_pools")
