"""Market overview read-only endpoint."""

from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session
from backend.api.schemas import (
    AssetSummaryOut,
    DexOut,
    IntelligenceEventOut,
    MarketOverviewResponse,
    PoolSnapshotOut,
    PoolSummaryOut,
    TokenMarketSnapshotOut,
)
from backend.repositories import read as read_repo

router = APIRouter(prefix="/api/v1/market", tags=["market"])


@router.get(
    "/overview",
    response_model=MarketOverviewResponse,
    summary="Latest aggregated token snapshots, pool snapshots, and recent intelligence events",
)
async def market_overview(
    events_limit: int = Query(default=10, ge=1, le=50),
    session: AsyncSession = Depends(get_session),
) -> MarketOverviewResponse:
    assets, _ = await read_repo.list_assets(session, active_only=True, limit=100, offset=0)
    asset_ids = [a.id for a in assets]
    latest_mkt = await read_repo.get_latest_token_market_snapshots(session, asset_ids=asset_ids)

    pool_rows, _ = await read_repo.list_pools(session, limit=100, offset=0)
    pool_ids = [p.id for p, _ in pool_rows]
    latest_pool = await read_repo.get_latest_pool_snapshots(session, pool_ids=pool_ids)

    events, _ = await read_repo.list_intelligence_events(session, limit=events_limit, offset=0)

    asset_summaries = [
        AssetSummaryOut(
            id=a.id,
            mint_address=a.mint_address,
            coingecko_id=a.coingecko_id,
            symbol=a.symbol,
            name=a.name,
            decimals=a.decimals,
            total_supply=a.total_supply,
            is_active=a.is_active,
            latest_market_snapshot=(
                TokenMarketSnapshotOut.model_validate(latest_mkt[a.id])
                if a.id in latest_mkt
                else None
            ),
        )
        for a in assets
    ]

    pool_summaries = [
        PoolSummaryOut(
            id=pool.id,
            pool_address=pool.pool_address,
            network=pool.network,
            name=pool.name,
            pool_fee_pct=pool.pool_fee_pct,
            pool_created_at=pool.pool_created_at,
            dex=DexOut.model_validate(dex) if dex is not None else None,
            latest_snapshot=(
                PoolSnapshotOut.model_validate(latest_pool[pool.id])
                if pool.id in latest_pool
                else None
            ),
        )
        for pool, dex in pool_rows
    ]

    return MarketOverviewResponse(
        as_of=datetime.now(timezone.utc),
        assets=asset_summaries,
        pools=pool_summaries,
        recent_events=[IntelligenceEventOut.model_validate(e) for e in events],
    )
