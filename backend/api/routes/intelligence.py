"""Intelligence events read-only endpoints."""

from datetime import datetime
from typing import Literal
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session, validate_utc_query_datetime
from backend.api.schemas import IntelligenceEventOut, PaginatedResponse, PaginationMeta
from backend.repositories import read as read_repo

router = APIRouter(prefix="/api/v1/intelligence", tags=["intelligence"])


@router.get(
    "/events",
    response_model=PaginatedResponse[IntelligenceEventOut],
    summary="List deterministic intelligence events with filtering and pagination",
)
async def list_intelligence_events_endpoint(
    event_type: str | None = Query(default=None, min_length=1, max_length=64),
    severity: Literal["info", "warning", "critical"] | None = Query(default=None),
    significance_tier: Literal["detected_condition", "meaningful_event", "report_worthy"] | None = Query(
        default=None
    ),
    event_group_key: str | None = Query(default=None, min_length=1, max_length=160),
    mint: str | None = Query(default=None, min_length=32, max_length=64),
    pool_address: str | None = Query(default=None, min_length=32, max_length=64),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[IntelligenceEventOut]:
    start_utc = validate_utc_query_datetime(start, param_name="start")
    end_utc = validate_utc_query_datetime(end, param_name="end")

    asset_id: uuid.UUID | None = None
    if mint is not None:
        asset = await read_repo.get_asset_by_mint(session, mint)
        if asset is None:
            return PaginatedResponse(items=[], pagination=PaginationMeta(total=0, limit=limit, offset=offset))
        asset_id = asset.id

    pool_id: uuid.UUID | None = None
    if pool_address is not None:
        found = await read_repo.get_pool_by_address(session, pool_address)
        if found is None:
            return PaginatedResponse(items=[], pagination=PaginationMeta(total=0, limit=limit, offset=offset))
        pool_id = found[0].id

    rows, total = await read_repo.list_intelligence_events(
        session,
        event_type=event_type,
        severity=severity,
        significance_tier=significance_tier,
        event_group_key=event_group_key,
        asset_id=asset_id,
        pool_id=pool_id,
        start=start_utc,
        end=end_utc,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse(
        items=[IntelligenceEventOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(total=total, limit=limit, offset=offset),
    )


@router.get(
    "/events/{event_id}",
    response_model=IntelligenceEventOut,
    summary="Retrieve an individual intelligence event and its supporting metrics",
)
async def get_intelligence_event_detail(
    event_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> IntelligenceEventOut:
    row = await read_repo.get_intelligence_event_by_id(session, event_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Intelligence event not found")
    return IntelligenceEventOut.model_validate(row)
