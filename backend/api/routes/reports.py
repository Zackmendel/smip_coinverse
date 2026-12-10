"""Read-only AI reports endpoints (no approval or publishing mutations in Step 3.2)."""

from typing import Literal
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session
from backend.api.schemas import (
    AiReportDetailOut,
    AiReportSummaryOut,
    PaginatedResponse,
    PaginationMeta,
    ReportEvidenceOut,
)
from backend.repositories import read as read_repo
from backend.repositories import reports as reports_repo

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])


@router.get(
    "",
    response_model=PaginatedResponse[AiReportSummaryOut],
    summary="List generated AI research reports with scope and status filtering",
)
async def list_reports_endpoint(
    scope: Literal["market", "asset", "pool"] | None = Query(default=None),
    status: Literal["draft", "in_review", "approved", "rejected", "published"] | None = Query(default=None),
    mint: str | None = Query(default=None, min_length=32, max_length=64),
    pool_address: str | None = Query(default=None, min_length=32, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[AiReportSummaryOut]:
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

    rows, total = await reports_repo.list_ai_reports(
        session,
        scope_type=scope,
        status=status,
        asset_id=asset_id,
        pool_id=pool_id,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse(
        items=[AiReportSummaryOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(total=total, limit=limit, offset=offset),
    )


@router.get(
    "/{report_id}",
    response_model=AiReportDetailOut,
    summary="Retrieve an individual AI research report and its immutable evidence snapshots",
)
async def get_report_detail(
    report_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> AiReportDetailOut:
    found = await reports_repo.get_ai_report_with_evidence(session, report_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Report not found")
    report, evidence = found
    return AiReportDetailOut(
        id=report.id,
        scope_type=report.scope_type,
        asset_id=report.asset_id,
        pool_id=report.pool_id,
        status=report.status,
        title=report.title,
        model_name=report.model_name,
        prompt_version=report.prompt_version,
        generated_at=report.generated_at,
        updated_at=report.updated_at,
        report_json=report.report_json,
        evidence=[ReportEvidenceOut.model_validate(ev) for ev in evidence],
    )
