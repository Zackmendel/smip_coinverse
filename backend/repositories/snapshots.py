from datetime import datetime
from decimal import Decimal
from typing import Any
import uuid
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.onchain import (
    NewsItem,
    OhlcvCandle,
    PoolTrade,
    TokenHolderSnapshot,
)
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot


def _with_raw_response_id(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure every bulk-upsert dict includes raw_api_response_id for ON CONFLICT updates."""
    return [{**row, "raw_api_response_id": row.get("raw_api_response_id")} for row in rows]


async def upsert_token_market_snapshot(
    session: AsyncSession,
    *,
    asset_id: uuid.UUID,
    source: str,
    observed_at: datetime,
    ingestion_run_id: uuid.UUID | None = None,
    raw_api_response_id: int | None = None,
    aggregated_price_usd: Decimal | None = None,
    aggregated_market_cap_usd: Decimal | None = None,
    aggregated_fdv_usd: Decimal | None = None,
    aggregated_volume_24h_usd: Decimal | None = None,
    price_change_24h_pct: Decimal | None = None,
) -> TokenMarketSnapshot:
    """Idempotently upsert an aggregated token market snapshot with raw-response traceability."""
    stmt = pg_insert(TokenMarketSnapshot).values(
        asset_id=asset_id,
        ingestion_run_id=ingestion_run_id,
        raw_api_response_id=raw_api_response_id,
        aggregated_price_usd=aggregated_price_usd,
        aggregated_market_cap_usd=aggregated_market_cap_usd,
        aggregated_fdv_usd=aggregated_fdv_usd,
        aggregated_volume_24h_usd=aggregated_volume_24h_usd,
        price_change_24h_pct=price_change_24h_pct,
        source=source,
        observed_at=observed_at,
    )
    stmt = stmt.on_conflict_do_update(
        constraint="token_market_snapshots_idempotency",
        set_={
            "ingestion_run_id": stmt.excluded.ingestion_run_id,
            "raw_api_response_id": stmt.excluded.raw_api_response_id,
            "aggregated_price_usd": stmt.excluded.aggregated_price_usd,
            "aggregated_market_cap_usd": stmt.excluded.aggregated_market_cap_usd,
            "aggregated_fdv_usd": stmt.excluded.aggregated_fdv_usd,
            "aggregated_volume_24h_usd": stmt.excluded.aggregated_volume_24h_usd,
            "price_change_24h_pct": stmt.excluded.price_change_24h_pct,
            "ingested_at": func.now(),
        },
    ).returning(TokenMarketSnapshot)
    result = await session.execute(stmt)
    return result.scalar_one()


async def upsert_pool_snapshot(
    session: AsyncSession,
    *,
    pool_id: uuid.UUID,
    source: str,
    observed_at: datetime,
    ingestion_run_id: uuid.UUID | None = None,
    raw_api_response_id: int | None = None,
    pool_base_price_usd: Decimal | None = None,
    pool_quote_price_usd: Decimal | None = None,
    pool_liquidity_usd: Decimal | None = None,
    pool_volume_24h_usd: Decimal | None = None,
    pool_volume_1h_usd: Decimal | None = None,
    pool_fdv_usd: Decimal | None = None,
    pool_market_cap_usd: Decimal | None = None,
    buys_24h: int | None = None,
    sells_24h: int | None = None,
    unique_traders_24h: int | None = None,
    price_change_24h_pct: Decimal | None = None,
    locked_liquidity_pct: Decimal | None = None,
) -> PoolSnapshot:
    """Idempotently upsert a pool-level liquidity/price/volume snapshot with raw-response traceability."""
    stmt = pg_insert(PoolSnapshot).values(
        pool_id=pool_id,
        ingestion_run_id=ingestion_run_id,
        raw_api_response_id=raw_api_response_id,
        pool_base_price_usd=pool_base_price_usd,
        pool_quote_price_usd=pool_quote_price_usd,
        pool_liquidity_usd=pool_liquidity_usd,
        pool_volume_24h_usd=pool_volume_24h_usd,
        pool_volume_1h_usd=pool_volume_1h_usd,
        pool_fdv_usd=pool_fdv_usd,
        pool_market_cap_usd=pool_market_cap_usd,
        buys_24h=buys_24h,
        sells_24h=sells_24h,
        unique_traders_24h=unique_traders_24h,
        price_change_24h_pct=price_change_24h_pct,
        locked_liquidity_pct=locked_liquidity_pct,
        source=source,
        observed_at=observed_at,
    )
    stmt = stmt.on_conflict_do_update(
        constraint="pool_snapshots_idempotency",
        set_={
            "ingestion_run_id": stmt.excluded.ingestion_run_id,
            "raw_api_response_id": stmt.excluded.raw_api_response_id,
            "pool_base_price_usd": stmt.excluded.pool_base_price_usd,
            "pool_quote_price_usd": stmt.excluded.pool_quote_price_usd,
            "pool_liquidity_usd": stmt.excluded.pool_liquidity_usd,
            "pool_volume_24h_usd": stmt.excluded.pool_volume_24h_usd,
            "pool_volume_1h_usd": stmt.excluded.pool_volume_1h_usd,
            "pool_fdv_usd": stmt.excluded.pool_fdv_usd,
            "pool_market_cap_usd": stmt.excluded.pool_market_cap_usd,
            "buys_24h": stmt.excluded.buys_24h,
            "sells_24h": stmt.excluded.sells_24h,
            "unique_traders_24h": stmt.excluded.unique_traders_24h,
            "price_change_24h_pct": stmt.excluded.price_change_24h_pct,
            "locked_liquidity_pct": stmt.excluded.locked_liquidity_pct,
            "ingested_at": func.now(),
        },
    ).returning(PoolSnapshot)
    result = await session.execute(stmt)
    return result.scalar_one()


async def upsert_ohlcv_candles(session: AsyncSession, rows: list[dict[str, Any]]) -> int:
    """Idempotently bulk-upsert pool OHLCV candles with raw-response traceability."""
    if not rows:
        return 0
    stmt = pg_insert(OhlcvCandle).values(_with_raw_response_id(rows))
    stmt = stmt.on_conflict_do_update(
        constraint="ohlcv_candles_idempotency",
        set_={
            "ingestion_run_id": stmt.excluded.ingestion_run_id,
            "raw_api_response_id": stmt.excluded.raw_api_response_id,
            "open": stmt.excluded.open,
            "high": stmt.excluded.high,
            "low": stmt.excluded.low,
            "close": stmt.excluded.close,
            "pool_volume_usd": stmt.excluded.pool_volume_usd,
            "ingested_at": func.now(),
        },
    )
    result = await session.execute(stmt)
    return int(result.rowcount or 0)


async def upsert_pool_trades(session: AsyncSession, rows: list[dict[str, Any]]) -> int:
    """Idempotently bulk-upsert pool trades keyed by (pool_id, source, external_trade_id)."""
    if not rows:
        return 0
    stmt = pg_insert(PoolTrade).values(_with_raw_response_id(rows))
    stmt = stmt.on_conflict_do_update(
        constraint="pool_trades_idempotency",
        set_={
            "ingestion_run_id": stmt.excluded.ingestion_run_id,
            "raw_api_response_id": stmt.excluded.raw_api_response_id,
            "pool_volume_usd": stmt.excluded.pool_volume_usd,
            "is_anomalous": stmt.excluded.is_anomalous,
            "ingested_at": func.now(),
        },
    )
    result = await session.execute(stmt)
    return int(result.rowcount or 0)


async def upsert_token_holder_snapshots(session: AsyncSession, rows: list[dict[str, Any]]) -> int:
    """Idempotently bulk-upsert token holder/account snapshots with raw-response traceability."""
    if not rows:
        return 0
    stmt = pg_insert(TokenHolderSnapshot).values(_with_raw_response_id(rows))
    stmt = stmt.on_conflict_do_update(
        constraint="token_holder_snapshots_idempotency",
        set_={
            "ingestion_run_id": stmt.excluded.ingestion_run_id,
            "raw_api_response_id": stmt.excluded.raw_api_response_id,
            "token_account_address": stmt.excluded.token_account_address,
            "owner_address": stmt.excluded.owner_address,
            "rank": stmt.excluded.rank,
            "label": stmt.excluded.label,
            "is_lp_or_program": stmt.excluded.is_lp_or_program,
            "amount": stmt.excluded.amount,
            "pct_supply": stmt.excluded.pct_supply,
            "value_usd": stmt.excluded.value_usd,
            "total_supply_snapshot": stmt.excluded.total_supply_snapshot,
            "slot": stmt.excluded.slot,
            "ingested_at": func.now(),
        },
    )
    result = await session.execute(stmt)
    return int(result.rowcount or 0)


async def upsert_news_items(session: AsyncSession, rows: list[dict[str, Any]]) -> int:
    """Idempotently bulk-upsert news items deduplicated by canonical URL."""
    if not rows:
        return 0
    stmt = pg_insert(NewsItem).values(_with_raw_response_id(rows))
    stmt = stmt.on_conflict_do_update(
        index_elements=[NewsItem.url],
        set_={
            "ingestion_run_id": stmt.excluded.ingestion_run_id,
            "raw_api_response_id": stmt.excluded.raw_api_response_id,
            "title": stmt.excluded.title,
            "source_name": stmt.excluded.source_name,
            "author": stmt.excluded.author,
            "image_url": stmt.excluded.image_url,
            "item_type": stmt.excluded.item_type,
            "related_coin_ids": stmt.excluded.related_coin_ids,
            "published_at": stmt.excluded.published_at,
            "ingested_at": func.now(),
        },
    )
    result = await session.execute(stmt)
    return int(result.rowcount or 0)
