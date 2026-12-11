"""AI research report retrieval and human review/approval workflow endpoints.

TODO(security): Approval endpoints currently rely on a temporary client-supplied
`reviewer` field intended strictly for local / trusted-network development.
They do NOT authenticate or authorize the caller. Do NOT expose these endpoints
publicly until real authentication (e.g., Supabase Auth JWT), RBAC reviewer
roles, CSRF protection, and rate limiting are implemented.
"""

from datetime import datetime
from typing import Literal
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session, validate_utc_query_datetime
from backend.api.schemas import (
    AiReportDetailOut,
    AiReportSummaryOut,
    PaginatedResponse,
    PaginationMeta,
    ReportApprovalOut,
    ReportApproveRequest,
    ReportEvidenceOut,
    ReportReviewActionResponse,
    ReportReviewFeedbackRequest,
)
from backend.models.intelligence import AiReport, ReportApproval, ReportEvidence
from backend.repositories import read as read_repo
from backend.repositories import reports as reports_repo

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])


def _build_report_detail(
    report: AiReport,
    evidence: list[ReportEvidence],
    approvals: list[ReportApproval],
) -> AiReportDetailOut:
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
        approvals=[ReportApprovalOut.model_validate(ap) for ap in approvals],
    )


@router.get(
    "",
    response_model=PaginatedResponse[AiReportSummaryOut],
    summary="List generated AI research reports with scope, status, and generation date filtering",
)
async def list_reports_endpoint(
    scope: Literal["market", "asset", "pool"] | None = Query(default=None),
    status: Literal["draft", "in_review", "approved", "rejected", "published"] | None = Query(default=None),
    mint: str | None = Query(default=None, min_length=32, max_length=64),
    pool_address: str | None = Query(default=None, min_length=32, max_length=64),
    start: datetime | None = Query(default=None, description="Inclusive UTC start timestamp for generated_at"),
    end: datetime | None = Query(default=None, description="Inclusive UTC end timestamp for generated_at"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[AiReportSummaryOut]:
    start_utc = validate_utc_query_datetime(start, param_name="start")
    end_utc = validate_utc_query_datetime(end, param_name="end")
    if start_utc is not None and end_utc is not None and start_utc > end_utc:
        raise HTTPException(status_code=422, detail="'start' must be less than or equal to 'end'")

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
        start=start_utc,
        end=end_utc,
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
    summary="Retrieve an individual AI research report, its immutable evidence, and approval history",
)
async def get_report_detail(
    report_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> AiReportDetailOut:
    found = await reports_repo.get_ai_report_detail(session, report_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Report not found")
    report, evidence, approvals = found
    return _build_report_detail(report, evidence, approvals)


@router.post(
    "/{report_id}/submit-for-review",
    response_model=ReportReviewActionResponse,
    summary="Submit a draft report into the human review queue (draft -> in_review)",
    description=(
        "Transitions a `draft` report to `in_review` using a PostgreSQL row lock. "
        "Local/trusted-network development endpoint; authentication is not yet enabled."
    ),
)
async def submit_report_for_review_endpoint(
    report_id: uuid.UUID,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> ReportReviewActionResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        report, evidence, approvals = await reports_repo.submit_report_for_review(session, report_id)
        await session.commit()
    except reports_repo.ReportNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail="Report not found") from exc
    except reports_repo.InvalidReportTransitionError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ReportReviewActionResponse(
        report=_build_report_detail(report, evidence, approvals),
        approval=None,
    )


async def _apply_decision(
    *,
    report_id: uuid.UUID,
    decision: reports_repo.ReviewDecision,
    reviewer: str,
    notes: str | None,
    response: Response,
    session: AsyncSession,
) -> ReportReviewActionResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        report, approval, evidence, approvals = await reports_repo.record_report_review_decision(
            session,
            report_id=report_id,
            decision=decision,
            reviewer=reviewer,
            notes=notes,
        )
        await session.commit()
    except reports_repo.ReportNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail="Report not found") from exc
    except reports_repo.InvalidReportTransitionError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ReportReviewActionResponse(
        report=_build_report_detail(report, evidence, approvals),
        approval=ReportApprovalOut.model_validate(approval),
    )


@router.post(
    "/{report_id}/approve",
    response_model=ReportReviewActionResponse,
    summary="Approve a report in review (in_review -> approved)",
    description=(
        "Records an append-only `approved` decision in `report_approvals` and transitions the "
        "report to `approved` without triggering publication. "
        "Temporary local/trusted-network endpoint; `reviewer` is not an authenticated identity."
    ),
)
async def approve_report_endpoint(
    report_id: uuid.UUID,
    payload: ReportApproveRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> ReportReviewActionResponse:
    return await _apply_decision(
        report_id=report_id,
        decision="approved",
        reviewer=payload.reviewer,
        notes=payload.notes,
        response=response,
        session=session,
    )


@router.post(
    "/{report_id}/request-changes",
    response_model=ReportReviewActionResponse,
    summary="Request changes on a report in review (in_review -> draft)",
    description=(
        "Records an append-only `changes_requested` decision with required notes in "
        "`report_approvals` and returns the report to `draft` while preserving all prior history. "
        "Temporary local/trusted-network endpoint; `reviewer` is not an authenticated identity."
    ),
)
async def request_changes_endpoint(
    report_id: uuid.UUID,
    payload: ReportReviewFeedbackRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> ReportReviewActionResponse:
    return await _apply_decision(
        report_id=report_id,
        decision="changes_requested",
        reviewer=payload.reviewer,
        notes=payload.notes,
        response=response,
        session=session,
    )


@router.post(
    "/{report_id}/reject",
    response_model=ReportReviewActionResponse,
    summary="Reject a report in review (in_review -> rejected)",
    description=(
        "Records an append-only `rejected` decision with required notes in `report_approvals` "
        "and transitions the report to `rejected`. Rejected reports cannot be approved or published. "
        "Temporary local/trusted-network endpoint; `reviewer` is not an authenticated identity."
    ),
)
async def reject_report_endpoint(
    report_id: uuid.UUID,
    payload: ReportReviewFeedbackRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> ReportReviewActionResponse:
    return await _apply_decision(
        report_id=report_id,
        decision="rejected",
        reviewer=payload.reviewer,
        notes=payload.notes,
        response=response,
        session=session,
    )
