"""Assets read-only endpoints."""

from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session, validate_utc_query_datetime
from backend.api.schemas import (
    AssetDetailResponse,
    AssetPoolLinkOut,
    AssetSummaryOut,
    DexOut,
    IntelligenceEventOut,
    NewsItemOut,
    PaginatedResponse,
    PaginationMeta,
    PoolSnapshotOut,
    TokenMarketSnapshotOut,
)
from backend.repositories import read as read_repo

router = APIRouter(prefix="/api/v1/assets", tags=["assets"])


@router.get(
    "",
    response_model=PaginatedResponse[AssetSummaryOut],
    summary="List tracked Solana assets with latest aggregated market snapshot",
)
async def list_assets_endpoint(
    q: str | None = Query(default=None, min_length=1, max_length=64),
    active_only: bool = Query(default=True),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[AssetSummaryOut]:
    assets, total = await read_repo.list_assets(
        session, q=q, active_only=active_only, limit=limit, offset=offset
    )
    latest_mkt = await read_repo.get_latest_token_market_snapshots(
        session, asset_ids=[a.id for a in assets]
    )
    items = [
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
    return PaginatedResponse(
        items=items,
        pagination=PaginationMeta(total=total, limit=limit, offset=offset),
    )


@router.get(
    "/{mint}",
    response_model=AssetDetailResponse,
    summary="Retrieve tracked asset by Solana mint address with pools, events, and news",
)
async def get_asset_detail(
    mint: str,
    events_limit: int = Query(default=10, ge=1, le=50),
    news_limit: int = Query(default=10, ge=1, le=50),
    session: AsyncSession = Depends(get_session),
) -> AssetDetailResponse:
    asset = await read_repo.get_asset_by_mint(session, mint)
    if asset is None:
        raise HTTPException(status_code=404, detail="Asset not found")

    latest_mkt_map = await read_repo.get_latest_token_market_snapshots(session, asset_ids=[asset.id])
    pool_links = await read_repo.list_pools_for_asset(session, asset_id=asset.id)
    latest_pool_map = await read_repo.get_latest_pool_snapshots(
        session, pool_ids=[p.id for p, _, _ in pool_links]
    )
    events, _ = await read_repo.list_intelligence_events(
        session, asset_id=asset.id, limit=events_limit, offset=0
    )

    news_items: list[NewsItemOut] = []
    if asset.coingecko_id:
        news_rows, _ = await read_repo.list_news_items(
            session, coingecko_id=asset.coingecko_id, limit=news_limit, offset=0
        )
        news_items = [NewsItemOut.model_validate(n) for n in news_rows]

    return AssetDetailResponse(
        id=asset.id,
        mint_address=asset.mint_address,
        coingecko_id=asset.coingecko_id,
        symbol=asset.symbol,
        name=asset.name,
        decimals=asset.decimals,
        total_supply=asset.total_supply,
        is_active=asset.is_active,
        latest_market_snapshot=(
            TokenMarketSnapshotOut.model_validate(latest_mkt_map[asset.id])
            if asset.id in latest_mkt_map
            else None
        ),
        pools=[
            AssetPoolLinkOut(
                pool_id=pool.id,
                pool_address=pool.pool_address,
                name=pool.name,
                network=pool.network,
                dex=DexOut.model_validate(dex) if dex is not None else None,
                token_position=pos,
                latest_snapshot=(
                    PoolSnapshotOut.model_validate(latest_pool_map[pool.id])
                    if pool.id in latest_pool_map
                    else None
                ),
            )
            for pool, dex, pos in pool_links
        ],
        recent_events=[IntelligenceEventOut.model_validate(e) for e in events],
        recent_news=news_items,
    )


@router.get(
    "/{mint}/market",
    response_model=PaginatedResponse[TokenMarketSnapshotOut],
    summary="Retrieve paginated historical aggregated market snapshots for an asset",
)
async def get_asset_market_history(
    mint: str,
    source: str | None = Query(default=None, min_length=1, max_length=64),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[TokenMarketSnapshotOut]:
    start_utc = validate_utc_query_datetime(start, param_name="start")
    end_utc = validate_utc_query_datetime(end, param_name="end")

    asset = await read_repo.get_asset_by_mint(session, mint)
    if asset is None:
        raise HTTPException(status_code=404, detail="Asset not found")

    rows, total = await read_repo.list_asset_market_snapshots(
        session,
        asset_id=asset.id,
        source=source,
        start=start_utc,
        end=end_utc,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse(
        items=[TokenMarketSnapshotOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(total=total, limit=limit, offset=offset),
    )


@router.get(
    "/{mint}/pools",
    response_model=list[AssetPoolLinkOut],
    summary="List liquidity pools associated with an asset",
)
async def get_asset_pools(
    mint: str,
    session: AsyncSession = Depends(get_session),
) -> list[AssetPoolLinkOut]:
    asset = await read_repo.get_asset_by_mint(session, mint)
    if asset is None:
        raise HTTPException(status_code=404, detail="Asset not found")

    pool_links = await read_repo.list_pools_for_asset(session, asset_id=asset.id)
    latest_pool_map = await read_repo.get_latest_pool_snapshots(
        session, pool_ids=[p.id for p, _, _ in pool_links]
    )
    return [
        AssetPoolLinkOut(
            pool_id=pool.id,
            pool_address=pool.pool_address,
            name=pool.name,
            network=pool.network,
            dex=DexOut.model_validate(dex) if dex is not None else None,
            token_position=pos,
            latest_snapshot=(
                PoolSnapshotOut.model_validate(latest_pool_map[pool.id])
                if pool.id in latest_pool_map
                else None
            ),
        )
        for pool, dex, pos in pool_links
    ]
