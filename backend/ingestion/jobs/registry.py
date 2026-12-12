"""Watchlist registry seeding job (assets, dexes, pools, token_pools)."""

from datetime import datetime, timezone
import uuid
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ingestion.context import IngestionContext
from backend.ingestion.runner import JobRunHandle
from backend.repositories.registry import (
    link_token_pool,
    upsert_asset,
    upsert_dex,
    upsert_pool,
)


async def ensure_watchlist_registry(
    session: AsyncSession,
    ctx: IngestionContext,
) -> tuple[dict[str, uuid.UUID], dict[str, uuid.UUID], dict[str, uuid.UUID]]:
    """Idempotently ensure watchlist assets, dexes, pools, and token_pools exist in DB.

    Returns (mint_to_asset_id, coingecko_id_to_asset_id, pool_addr_to_pool_id).
    """
    mint_to_asset_id: dict[str, uuid.UUID] = {}
    cg_to_asset_id: dict[str, uuid.UUID] = {}
    pool_to_id: dict[str, uuid.UUID] = {}

    now_utc = datetime.now(timezone.utc)

    for asset_cfg in ctx.watchlist.assets:
        asset = await upsert_asset(
            session,
            mint_address=asset_cfg.mint_address,
            coingecko_id=asset_cfg.coingecko_id,
            symbol=asset_cfg.symbol,
            name=asset_cfg.name,
            decimals=asset_cfg.decimals,
            is_active=asset_cfg.is_active,
            discovery_source="watchlist_seed",
            discovered_at=now_utc,
            is_watchlist=True,
        )
        mint_to_asset_id[asset_cfg.mint_address] = asset.id
        if asset_cfg.coingecko_id:
            cg_to_asset_id[asset_cfg.coingecko_id] = asset.id

    for pool_cfg in ctx.watchlist.pools:
        dex = await upsert_dex(session, slug=pool_cfg.dex_slug, name=pool_cfg.dex_name)
        pool = await upsert_pool(
            session,
            pool_address=pool_cfg.pool_address,
            dex_id=dex.id,
            network=pool_cfg.network,
            name=pool_cfg.name,
            discovery_source="watchlist_seed",
            discovered_at=now_utc,
            monitoring_status="monitored",
            monitoring_tier=1,
        )
        pool_to_id[pool_cfg.pool_address] = pool.id
        await link_token_pool(
            session,
            asset_id=mint_to_asset_id[pool_cfg.base_mint],
            pool_id=pool.id,
            token_position=0,
        )
        await link_token_pool(
            session,
            asset_id=mint_to_asset_id[pool_cfg.quote_mint],
            pool_id=pool.id,
            token_position=1,
        )

    return mint_to_asset_id, cg_to_asset_id, pool_to_id


async def run_seed_job(ctx: IngestionContext, handle: JobRunHandle) -> None:
    """Persist declarative watchlist assets, DEXes, pools, and token-pool links."""
    async with ctx.session_factory() as session:
        mint_map, _, pool_map = await ensure_watchlist_registry(session, ctx)
        await session.commit()
    handle.records_written += len(mint_map) + len(pool_map)
