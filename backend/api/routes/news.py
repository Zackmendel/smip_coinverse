"""News read-only endpoint."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session
from backend.api.schemas import NewsItemOut, PaginatedResponse, PaginationMeta
from backend.repositories import read as read_repo

router = APIRouter(prefix="/api/v1/news", tags=["news"])


@router.get(
    "",
    response_model=PaginatedResponse[NewsItemOut],
    summary="List ingested crypto news items ordered newest-first with optional asset filtering",
)
async def list_news_endpoint(
    mint: str | None = Query(default=None, min_length=32, max_length=64),
    coingecko_id: str | None = Query(default=None, min_length=1, max_length=128),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[NewsItemOut]:
    resolved_cg_id = coingecko_id
    if mint is not None and resolved_cg_id is None:
        asset = await read_repo.get_asset_by_mint(session, mint)
        if asset is None or not asset.coingecko_id:
            return PaginatedResponse(items=[], pagination=PaginationMeta(total=0, limit=limit, offset=offset))
        resolved_cg_id = asset.coingecko_id

    rows, total = await read_repo.list_news_items(
        session, coingecko_id=resolved_cg_id, limit=limit, offset=offset
    )
    return PaginatedResponse(
        items=[NewsItemOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(total=total, limit=limit, offset=offset),
    )
