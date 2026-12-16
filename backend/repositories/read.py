"""Read-only parameterized SQLAlchemy 2.0 queries backing the SMIP REST API.

All database access for API endpoints lives in this module (never inside
FastAPI route handlers).
"""

from datetime import datetime
from decimal import Decimal
import uuid
from sqlalchemy import case, desc, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB, distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.intelligence import IntelligenceEvent
from backend.models.onchain import NewsItem, OhlcvCandle, PoolTrade
from backend.models.registry import Asset, Dex, Pool, TokenPool
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot


async def get_latest_token_market_snapshots(
    session: AsyncSession,
    *,
    asset_ids: list[uuid.UUID] | None = None,
) -> dict[uuid.UUID, TokenMarketSnapshot]:
    """Return the latest TokenMarketSnapshot per asset_id using PostgreSQL DISTINCT ON."""
    stmt = (
        select(TokenMarketSnapshot)
        .ext(distinct_on(TokenMarketSnapshot.asset_id))
        .order_by(TokenMarketSnapshot.asset_id, desc(TokenMarketSnapshot.observed_at), desc(TokenMarketSnapshot.id))
    )
    if asset_ids is not None:
        if not asset_ids:
            return {}
        stmt = stmt.where(TokenMarketSnapshot.asset_id.in_(asset_ids))
    rows = (await session.execute(stmt)).scalars().all()
    return {row.asset_id: row for row in rows}


async def get_latest_pool_snapshots(
    session: AsyncSession,
    *,
    pool_ids: list[uuid.UUID] | None = None,
) -> dict[uuid.UUID, PoolSnapshot]:
    """Return the latest PoolSnapshot per pool_id using PostgreSQL DISTINCT ON."""
    stmt = (
        select(PoolSnapshot)
        .ext(distinct_on(PoolSnapshot.pool_id))
        .order_by(PoolSnapshot.pool_id, desc(PoolSnapshot.observed_at), desc(PoolSnapshot.id))
    )
    if pool_ids is not None:
        if not pool_ids:
            return {}
        stmt = stmt.where(PoolSnapshot.pool_id.in_(pool_ids))
    rows = (await session.execute(stmt)).scalars().all()
    return {row.pool_id: row for row in rows}


def asset_market_rank_key(
    *,
    price_usd: Decimal | None,
    volume_24h_usd: Decimal | None,
    liquidity_usd: Decimal | None,
    symbol: str | None,
    mint_address: str,
) -> tuple[int, int, Decimal, int, Decimal, int, str, str]:
    """Deterministic sort key for default market table ranking (exact Decimal, NULLs last).

    1. Priced assets (`price_usd is not None`) rank before unpriced assets.
    2. Priced assets: 24h trading volume descending, then liquidity descending.
    3. Unpriced assets: available liquidity descending, then available volume descending.
    4. Missing values stay NULL (never coerced to 0) and sort after present values.
    """
    has_price = 0 if price_usd is not None else 1
    if has_price == 0:
        primary_missing = 0 if volume_24h_usd is not None else 1
        primary_val = -volume_24h_usd if volume_24h_usd is not None else Decimal(0)
        secondary_missing = 0 if liquidity_usd is not None else 1
        secondary_val = -liquidity_usd if liquidity_usd is not None else Decimal(0)
    else:
        primary_missing = 0 if liquidity_usd is not None else 1
        primary_val = -liquidity_usd if liquidity_usd is not None else Decimal(0)
        secondary_missing = 0 if volume_24h_usd is not None else 1
        secondary_val = -volume_24h_usd if volume_24h_usd is not None else Decimal(0)
    sym_missing = 0 if symbol else 1
    return (
        has_price,
        primary_missing,
        primary_val,
        secondary_missing,
        secondary_val,
        sym_missing,
        (symbol or "").upper(),
        mint_address,
    )


async def list_assets(
    session: AsyncSession,
    *,
    q: str | None = None,
    active_only: bool = True,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Asset], int]:
    """Return paginated assets ranked by price presence, 24h volume, and liquidity."""
    base = select(Asset)
    if active_only:
        base = base.where(Asset.is_active.is_(True))
    if q:
        pattern = f"%{q.strip()}%"
        base = base.where(
            or_(
                Asset.symbol.ilike(pattern),
                Asset.name.ilike(pattern),
                Asset.mint_address.ilike(pattern),
                Asset.coingecko_id.ilike(pattern),
            )
        )

    total = int((await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one())

    latest_tms_sub = (
        select(
            TokenMarketSnapshot.asset_id.label("asset_id"),
            TokenMarketSnapshot.aggregated_price_usd.label("price_usd"),
            TokenMarketSnapshot.aggregated_volume_24h_usd.label("tms_volume_24h_usd"),
        )
        .distinct(TokenMarketSnapshot.asset_id)
        .order_by(
            TokenMarketSnapshot.asset_id,
            desc(TokenMarketSnapshot.observed_at),
            desc(TokenMarketSnapshot.id),
        )
        .subquery("latest_tms")
    )

    latest_ps_sub = (
        select(
            PoolSnapshot.pool_id.label("pool_id"),
            PoolSnapshot.pool_liquidity_usd.label("pool_liquidity_usd"),
            PoolSnapshot.pool_volume_24h_usd.label("pool_volume_24h_usd"),
        )
        .distinct(PoolSnapshot.pool_id)
        .order_by(
            PoolSnapshot.pool_id,
            desc(PoolSnapshot.observed_at),
            desc(PoolSnapshot.id),
        )
        .subquery("latest_ps")
    )
    asset_pool_metrics_sub = (
        select(
            TokenPool.asset_id.label("asset_id"),
            func.max(latest_ps_sub.c.pool_liquidity_usd).label("best_liquidity_usd"),
            func.max(latest_ps_sub.c.pool_volume_24h_usd).label("best_pool_volume_24h_usd"),
        )
        .join(latest_ps_sub, latest_ps_sub.c.pool_id == TokenPool.pool_id)
        .group_by(TokenPool.asset_id)
        .subquery("asset_pool_metrics")
    )

    effective_volume = func.coalesce(
        latest_tms_sub.c.tms_volume_24h_usd,
        asset_pool_metrics_sub.c.best_pool_volume_24h_usd,
    )
    has_price_rank = case((latest_tms_sub.c.price_usd.is_not(None), 0), else_=1)
    primary_metric = case(
        (latest_tms_sub.c.price_usd.is_not(None), effective_volume),
        else_=asset_pool_metrics_sub.c.best_liquidity_usd,
    )
    secondary_metric = case(
        (latest_tms_sub.c.price_usd.is_not(None), asset_pool_metrics_sub.c.best_liquidity_usd),
        else_=asset_pool_metrics_sub.c.best_pool_volume_24h_usd,
    )

    ranked_stmt = (
        base.outerjoin(latest_tms_sub, latest_tms_sub.c.asset_id == Asset.id)
        .outerjoin(asset_pool_metrics_sub, asset_pool_metrics_sub.c.asset_id == Asset.id)
        .order_by(
            has_price_rank.asc(),
            primary_metric.desc().nulls_last(),
            secondary_metric.desc().nulls_last(),
            Asset.symbol.asc().nulls_last(),
            Asset.mint_address.asc(),
        )
        .limit(limit)
        .offset(offset)
    )
    items = list((await session.execute(ranked_stmt)).scalars().all())
    return items, total


async def get_asset_by_mint(session: AsyncSession, mint_address: str) -> Asset | None:
    stmt = select(Asset).where(Asset.mint_address == mint_address)
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_asset_market_snapshots(
    session: AsyncSession,
    *,
    asset_id: uuid.UUID,
    source: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[TokenMarketSnapshot], int]:
    """Return paginated historical aggregated market snapshots for an asset."""
    base = select(TokenMarketSnapshot).where(TokenMarketSnapshot.asset_id == asset_id)
    if source:
        base = base.where(TokenMarketSnapshot.source == source)
    if start is not None:
        base = base.where(TokenMarketSnapshot.observed_at >= start)
    if end is not None:
        base = base.where(TokenMarketSnapshot.observed_at <= end)

    total = int((await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one())
    items = list(
        (
            await session.execute(
                base.order_by(desc(TokenMarketSnapshot.observed_at), desc(TokenMarketSnapshot.id))
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    return items, total


async def list_pools_for_asset(
    session: AsyncSession,
    *,
    asset_id: uuid.UUID,
) -> list[tuple[Pool, Dex | None, int | None]]:
    """Return all pools associated with an asset, including DEX metadata and token_position."""
    stmt = (
        select(Pool, Dex, TokenPool.token_position)
        .join(TokenPool, TokenPool.pool_id == Pool.id)
        .outerjoin(Dex, Dex.id == Pool.dex_id)
        .where(TokenPool.asset_id == asset_id)
        .order_by(Pool.name.asc().nulls_last(), Pool.pool_address.asc())
    )
    rows = (await session.execute(stmt)).all()
    return [(row[0], row[1], row[2]) for row in rows]


async def list_pools(
    session: AsyncSession,
    *,
    dex_slug: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[tuple[Pool, Dex | None]], int]:
    """Return paginated pools with DEX metadata."""
    base = select(Pool, Dex).outerjoin(Dex, Dex.id == Pool.dex_id)
    if dex_slug:
        base = base.where(Dex.slug == dex_slug)

    count_stmt = select(func.count()).select_from(base.subquery())
    total = int((await session.execute(count_stmt)).scalar_one())
    rows = (
        await session.execute(
            base.order_by(Pool.name.asc().nulls_last(), Pool.pool_address.asc()).limit(limit).offset(offset)
        )
    ).all()
    return [(row[0], row[1]) for row in rows], total


async def get_pool_by_address(session: AsyncSession, pool_address: str) -> tuple[Pool, Dex | None] | None:
    stmt = (
        select(Pool, Dex)
        .outerjoin(Dex, Dex.id == Pool.dex_id)
        .where(Pool.pool_address == pool_address)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    return row[0], row[1]


async def list_assets_for_pool(
    session: AsyncSession,
    *,
    pool_id: uuid.UUID,
) -> list[tuple[Asset, int | None]]:
    """Return constituent assets for a pool ordered by token_position (0=base, 1=quote)."""
    stmt = (
        select(Asset, TokenPool.token_position)
        .join(TokenPool, TokenPool.asset_id == Asset.id)
        .where(TokenPool.pool_id == pool_id)
        .order_by(TokenPool.token_position.asc().nulls_last(), Asset.symbol.asc().nulls_last())
    )
    rows = (await session.execute(stmt)).all()
    return [(row[0], row[1]) for row in rows]


async def list_pool_ohlcv(
    session: AsyncSession,
    *,
    pool_id: uuid.UUID,
    timeframe: str = "hour",
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[OhlcvCandle], int]:
    """Return paginated OHLCV candles for a pool ordered newest-first."""
    base = select(OhlcvCandle).where(
        OhlcvCandle.pool_id == pool_id,
        OhlcvCandle.timeframe == timeframe,
    )
    if start is not None:
        base = base.where(OhlcvCandle.open_time >= start)
    if end is not None:
        base = base.where(OhlcvCandle.open_time <= end)

    total = int((await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one())
    items = list(
        (
            await session.execute(
                base.order_by(desc(OhlcvCandle.open_time), desc(OhlcvCandle.id)).limit(limit).offset(offset)
            )
        )
        .scalars()
        .all()
    )
    return items, total


async def list_pool_trades(
    session: AsyncSession,
    *,
    pool_id: uuid.UUID,
    kind: str | None = None,
    anomalous_only: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[PoolTrade], int]:
    """Return paginated recent trades for a pool ordered newest-first."""
    base = select(PoolTrade).where(PoolTrade.pool_id == pool_id)
    if kind:
        base = base.where(PoolTrade.kind == kind)
    if anomalous_only:
        base = base.where(PoolTrade.is_anomalous.is_(True))

    total = int((await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one())
    items = list(
        (
            await session.execute(
                base.order_by(desc(PoolTrade.traded_at), desc(PoolTrade.id)).limit(limit).offset(offset)
            )
        )
        .scalars()
        .all()
    )
    return items, total


async def list_intelligence_events(
    session: AsyncSession,
    *,
    event_type: str | None = None,
    severity: str | None = None,
    significance_tier: str | None = None,
    event_group_key: str | None = None,
    asset_id: uuid.UUID | None = None,
    pool_id: uuid.UUID | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[IntelligenceEvent], int]:
    """Return paginated intelligence events with optional filters."""
    base = select(IntelligenceEvent)
    if event_type:
        base = base.where(IntelligenceEvent.event_type == event_type)
    if severity:
        base = base.where(IntelligenceEvent.severity == severity)
    if significance_tier:
        base = base.where(IntelligenceEvent.significance_tier == significance_tier)
    if event_group_key:
        base = base.where(IntelligenceEvent.event_group_key == event_group_key)
    if asset_id is not None:
        base = base.where(IntelligenceEvent.asset_id == asset_id)
    if pool_id is not None:
        base = base.where(IntelligenceEvent.pool_id == pool_id)
    if start is not None:
        base = base.where(IntelligenceEvent.detected_at >= start)
    if end is not None:
        base = base.where(IntelligenceEvent.detected_at <= end)

    total = int((await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one())
    items = list(
        (
            await session.execute(
                base.order_by(desc(IntelligenceEvent.detected_at), desc(IntelligenceEvent.created_at))
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    return items, total


async def get_intelligence_event_by_id(
    session: AsyncSession,
    event_id: uuid.UUID,
) -> IntelligenceEvent | None:
    stmt = select(IntelligenceEvent).where(IntelligenceEvent.id == event_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_news_items(
    session: AsyncSession,
    *,
    coingecko_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[NewsItem], int]:
    """Return paginated news items ordered newest-first, optionally filtered by related CoinGecko ID."""
    base = select(NewsItem)
    if coingecko_id:
        base = base.where(NewsItem.related_coin_ids.cast(JSONB).contains([coingecko_id]))

    total = int((await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one())
    items = list(
        (
            await session.execute(
                base.order_by(desc(NewsItem.published_at).nulls_last(), desc(NewsItem.id))
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    return items, total
