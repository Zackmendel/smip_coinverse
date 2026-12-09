"""Pools read-only endpoints (pools, OHLCV candles, recent trades)."""

from datetime import datetime
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session, validate_utc_query_datetime
from backend.api.schemas import (
    DexOut,
    OhlcvCandleOut,
    PaginatedResponse,
    PaginationMeta,
    PoolAssetLinkOut,
    PoolDetailResponse,
    PoolSnapshotOut,
    PoolSummaryOut,
    PoolTradeOut,
)
from backend.repositories import read as read_repo

router = APIRouter(prefix="/api/v1/pools", tags=["pools"])


@router.get(
    "",
    response_model=PaginatedResponse[PoolSummaryOut],
    summary="List tracked DEX liquidity pools with latest snapshot",
)
async def list_pools_endpoint(
    dex_slug: str | None = Query(default=None, min_length=1, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[PoolSummaryOut]:
    pool_rows, total = await read_repo.list_pools(
        session, dex_slug=dex_slug, limit=limit, offset=offset
    )
    latest_map = await read_repo.get_latest_pool_snapshots(
        session, pool_ids=[p.id for p, _ in pool_rows]
    )
    items = [
        PoolSummaryOut(
            id=pool.id,
            pool_address=pool.pool_address,
            network=pool.network,
            name=pool.name,
            pool_fee_pct=pool.pool_fee_pct,
            pool_created_at=pool.pool_created_at,
            dex=DexOut.model_validate(dex) if dex is not None else None,
            latest_snapshot=(
                PoolSnapshotOut.model_validate(latest_map[pool.id])
                if pool.id in latest_map
                else None
            ),
        )
        for pool, dex in pool_rows
    ]
    return PaginatedResponse(
        items=items,
        pagination=PaginationMeta(total=total, limit=limit, offset=offset),
    )


@router.get(
    "/{address}",
    response_model=PoolDetailResponse,
    summary="Retrieve pool details, latest snapshot, and constituent assets",
)
async def get_pool_detail(
    address: str,
    session: AsyncSession = Depends(get_session),
) -> PoolDetailResponse:
    found = await read_repo.get_pool_by_address(session, address)
    if found is None:
        raise HTTPException(status_code=404, detail="Pool not found")
    pool, dex = found

    latest_map = await read_repo.get_latest_pool_snapshots(session, pool_ids=[pool.id])
    asset_links = await read_repo.list_assets_for_pool(session, pool_id=pool.id)

    return PoolDetailResponse(
        id=pool.id,
        pool_address=pool.pool_address,
        network=pool.network,
        name=pool.name,
        pool_fee_pct=pool.pool_fee_pct,
        pool_created_at=pool.pool_created_at,
        dex=DexOut.model_validate(dex) if dex is not None else None,
        latest_snapshot=(
            PoolSnapshotOut.model_validate(latest_map[pool.id])
            if pool.id in latest_map
            else None
        ),
        assets=[
            PoolAssetLinkOut(
                asset_id=asset.id,
                mint_address=asset.mint_address,
                symbol=asset.symbol,
                name=asset.name,
                decimals=asset.decimals,
                token_position=pos,
            )
            for asset, pos in asset_links
        ],
    )


@router.get(
    "/{address}/ohlcv",
    response_model=PaginatedResponse[OhlcvCandleOut],
    summary="Retrieve paginated OHLCV candle history for a pool",
)
async def get_pool_ohlcv(
    address: str,
    timeframe: Literal["minute", "hour", "day"] = Query(default="hour"),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[OhlcvCandleOut]:
    start_utc = validate_utc_query_datetime(start, param_name="start")
    end_utc = validate_utc_query_datetime(end, param_name="end")

    found = await read_repo.get_pool_by_address(session, address)
    if found is None:
        raise HTTPException(status_code=404, detail="Pool not found")
    pool, _ = found

    rows, total = await read_repo.list_pool_ohlcv(
        session,
        pool_id=pool.id,
        timeframe=timeframe,
        start=start_utc,
        end=end_utc,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse(
        items=[OhlcvCandleOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(total=total, limit=limit, offset=offset),
    )


@router.get(
    "/{address}/trades",
    response_model=PaginatedResponse[PoolTradeOut],
    summary="Retrieve paginated recent trades for a pool",
)
async def get_pool_trades(
    address: str,
    kind: Literal["buy", "sell"] | None = Query(default=None),
    anomalous_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[PoolTradeOut]:
    found = await read_repo.get_pool_by_address(session, address)
    if found is None:
        raise HTTPException(status_code=404, detail="Pool not found")
    pool, _ = found

    rows, total = await read_repo.list_pool_trades(
        session,
        pool_id=pool.id,
        kind=kind,
        anomalous_only=anomalous_only,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse(
        items=[PoolTradeOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(total=total, limit=limit, offset=offset),
    )
