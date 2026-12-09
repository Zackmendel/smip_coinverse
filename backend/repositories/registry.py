from datetime import datetime
from decimal import Decimal
import uuid
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.registry import Asset, Dex, Pool, TokenPool


async def upsert_asset(
    session: AsyncSession,
    *,
    mint_address: str,
    coingecko_id: str | None = None,
    symbol: str | None = None,
    name: str | None = None,
    decimals: int | None = None,
    total_supply: Decimal | None = None,
    is_active: bool = True,
) -> Asset:
    """Idempotently insert or update a Solana asset keyed by mint_address."""
    stmt = pg_insert(Asset).values(
        mint_address=mint_address,
        coingecko_id=coingecko_id,
        symbol=symbol,
        name=name,
        decimals=decimals,
        total_supply=total_supply,
        is_active=is_active,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[Asset.mint_address],
        set_={
            "coingecko_id": func.coalesce(stmt.excluded.coingecko_id, Asset.coingecko_id),
            "symbol": func.coalesce(stmt.excluded.symbol, Asset.symbol),
            "name": func.coalesce(stmt.excluded.name, Asset.name),
            "decimals": func.coalesce(stmt.excluded.decimals, Asset.decimals),
            "total_supply": func.coalesce(stmt.excluded.total_supply, Asset.total_supply),
            "is_active": stmt.excluded.is_active,
            "updated_at": func.now(),
        },
    ).returning(Asset)
    result = await session.execute(stmt)
    return result.scalar_one()


async def upsert_dex(session: AsyncSession, *, slug: str, name: str) -> Dex:
    """Idempotently insert or update a DEX keyed by slug."""
    stmt = pg_insert(Dex).values(slug=slug, name=name)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Dex.slug],
        set_={"name": stmt.excluded.name},
    ).returning(Dex)
    result = await session.execute(stmt)
    return result.scalar_one()


async def upsert_pool(
    session: AsyncSession,
    *,
    pool_address: str,
    dex_id: uuid.UUID | None = None,
    network: str = "solana",
    name: str | None = None,
    pool_fee_pct: Decimal | None = None,
    pool_created_at: datetime | None = None,
) -> Pool:
    """Idempotently insert or update a liquidity pool keyed by pool_address."""
    stmt = pg_insert(Pool).values(
        pool_address=pool_address,
        dex_id=dex_id,
        network=network,
        name=name,
        pool_fee_pct=pool_fee_pct,
        pool_created_at=pool_created_at,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[Pool.pool_address],
        set_={
            "dex_id": func.coalesce(stmt.excluded.dex_id, Pool.dex_id),
            "network": stmt.excluded.network,
            "name": func.coalesce(stmt.excluded.name, Pool.name),
            "pool_fee_pct": func.coalesce(stmt.excluded.pool_fee_pct, Pool.pool_fee_pct),
            "pool_created_at": func.coalesce(stmt.excluded.pool_created_at, Pool.pool_created_at),
            "updated_at": func.now(),
        },
    ).returning(Pool)
    result = await session.execute(stmt)
    return result.scalar_one()


async def link_token_pool(
    session: AsyncSession,
    *,
    asset_id: uuid.UUID,
    pool_id: uuid.UUID,
    token_position: int | None = None,
) -> None:
    """Idempotently associate an asset with a pool (0=base, 1=quote)."""
    stmt = pg_insert(TokenPool).values(
        asset_id=asset_id,
        pool_id=pool_id,
        token_position=token_position,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[TokenPool.asset_id, TokenPool.pool_id],
        set_={"token_position": func.coalesce(stmt.excluded.token_position, TokenPool.token_position)},
    )
    await session.execute(stmt)
