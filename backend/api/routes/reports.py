"""AI research report retrieval, administrator review/approval workflow, and Telegram publishing endpoints.

Access model (V2.4):
- Public visitors may read ONLY validated, publicly published reports
  (`visibility='public' AND publication_status='published' AND validation_status='passed'`).
- The single authorised Solana wallet administrator (verified via `require_admin_session`)
  may access internal/draft/withheld reports, the Review Desk, approval actions, and
  explicit Telegram publishing controls.
"""

from datetime import datetime
from typing import Any, Literal
import uuid
from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import (
    get_optional_admin_session,
    get_session,
    require_admin_session,
    validate_utc_query_datetime,
)
from backend.auth.service import AdminSessionContext
from backend.api.schemas import (
    AiReportDetailOut,
    AiReportSummaryOut,
    PaginatedResponse,
    PaginationMeta,
    ReportApprovalOut,
    ReportApproveRequest,
    ReportEvidenceOut,
    ReportPublicationOut,
    ReportPublishResponse,
    ReportRelationOut,
    ReportReviewActionResponse,
    ReportReviewFeedbackRequest,
    TelegramPublishRequest,
    TelegramStatusResponse,
)
from backend.reporting.taxonomy import (
    PublicationStatus,
    ReportScope,
    ReportType,
    ReportVisibility,
)
from backend.config import DatabaseSettings, get_database_settings
from backend.models.intelligence import (
    AiReport,
    ReportApproval,
    ReportEvidence,
    ReportPublication,
)
from backend.publishing import (
    TelegramAmbiguousTimeoutError,
    TelegramConfigurationError,
    TelegramPublishError,
    publish_report_to_telegram,
)
from backend.repositories import read as read_repo
from backend.repositories import reports as reports_repo

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])


def _get_app_settings(request: Request) -> DatabaseSettings:
    cfg = getattr(request.app.state, "settings", None)
    return cfg if isinstance(cfg, DatabaseSettings) else get_database_settings()


def _build_report_detail(
    report: AiReport,
    evidence: list[ReportEvidence],
    approvals: list[ReportApproval],
    publications: list[ReportPublication] | None = None,
    relations: list[dict[str, Any]] | None = None,
) -> AiReportDetailOut:
    return AiReportDetailOut(
        id=report.id,
        scope_type=report.scope_type,
        asset_id=report.asset_id,
        pool_id=report.pool_id,
        status=report.status,
        report_type=report.report_type,
        visibility=report.visibility,
        publication_status=report.publication_status,
        validation_status=report.validation_status,
        slug=report.slug,
        version=report.version,
        coverage_start_at=report.coverage_start_at,
        coverage_end_at=report.coverage_end_at,
        published_at=report.published_at,
        title=report.title,
        model_name=report.model_name,
        prompt_version=report.prompt_version,
        generated_at=report.generated_at,
        updated_at=report.updated_at,
        report_json=report.report_json,
        validation_errors_json=list(report.validation_errors_json or []),
        evidence=[ReportEvidenceOut.model_validate(ev) for ev in evidence],
        approvals=[ReportApprovalOut.model_validate(ap) for ap in approvals],
        publications=[ReportPublicationOut.model_validate(pub) for pub in (publications or [])],
        relations=[ReportRelationOut.model_validate(rel) for rel in (relations or [])],
    )


def _is_publicly_accessible_report(report: AiReport) -> bool:
    return (
        report.visibility == "public"
        and report.publication_status == "published"
        and report.validation_status == "passed"
    )


@router.get(
    "",
    response_model=PaginatedResponse[AiReportSummaryOut],
    summary="List generated AI research reports with taxonomy, visibility, publication, scope, status, and date filtering",
)
async def list_reports_endpoint(
    response: Response,
    scope: ReportScope | None = Query(default=None),
    status: Literal["draft", "in_review", "approved", "rejected", "published"] | None = Query(default=None),
    report_type: ReportType | None = Query(default=None),
    visibility: ReportVisibility | None = Query(default=None),
    publication_status: PublicationStatus | None = Query(default=None),
    public_only: bool = Query(
        default=False,
        description="If true, returns only validated publicly published reports (always enforced for unauthenticated public visitors).",
    ),
    mint: str | None = Query(default=None, min_length=32, max_length=64),
    pool_address: str | None = Query(default=None, min_length=32, max_length=64),
    start: datetime | None = Query(default=None, description="Inclusive UTC start timestamp for generated_at"),
    end: datetime | None = Query(default=None, description="Inclusive UTC end timestamp for generated_at"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
    admin: AdminSessionContext | None = Depends(get_optional_admin_session),
) -> PaginatedResponse[AiReportSummaryOut]:
    start_utc = validate_utc_query_datetime(start, param_name="start")
    end_utc = validate_utc_query_datetime(end, param_name="end")
    if start_utc is not None and end_utc is not None and start_utc > end_utc:
        raise HTTPException(status_code=422, detail="'start' must be less than or equal to 'end'")

    # Enforce strict server-side public boundary: unauthenticated callers can NEVER bypass
    # visibility='public', publication_status='published', validation_status='passed'.
    is_admin = admin is not None
    if is_admin:
        response.headers["Cache-Control"] = "no-store"
    effective_public_only = True if not is_admin else public_only
    effective_visibility = None if not is_admin else visibility
    effective_publication_status = None if not is_admin else publication_status
    effective_status = None if not is_admin else status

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

    if effective_visibility == "private":
        return PaginatedResponse(items=[], pagination=PaginationMeta(total=0, limit=limit, offset=offset))

    rows, total = await reports_repo.list_ai_reports(
        session,
        scope_type=scope,
        status=effective_status,
        report_type=report_type,
        visibility=effective_visibility,
        exclude_private=True,
        publication_status=effective_publication_status,
        public_only=effective_public_only,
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
    "/publishing/telegram/status",
    response_model=TelegramStatusResponse,
    summary="Check whether backend Telegram publishing configuration is available (administrator only)",
    description=(
        "Returns boolean configuration flags only. Requires authenticated administrator session. "
        "Never exposes TELEGRAM_BOT_TOKEN or destination chat identifiers."
    ),
)
async def telegram_publishing_status_endpoint(
    request: Request,
    response: Response,
    _admin: AdminSessionContext = Depends(require_admin_session),
) -> TelegramStatusResponse:
    response.headers["Cache-Control"] = "no-store"
    cfg = _get_app_settings(request)
    return TelegramStatusResponse(
        channel="telegram",
        configured=cfg.telegram_configured,
        bot_token_configured=cfg.telegram_bot_token_configured,
        destination_configured=cfg.telegram_destination_configured,
        channel_configured=cfg.telegram_channel_configured,
        private_chat_configured=cfg.telegram_private_chat_configured,
    )


@router.get(
    "/{report_id}",
    response_model=AiReportDetailOut,
    summary="Retrieve an individual AI research report by permanent slug or UUID, including evidence, relations, approvals, and publications",
)
async def get_report_detail(
    response: Response,
    report_id: str = Path(
        min_length=1,
        max_length=160,
        description="Permanent report slug (e.g. 'daily-brief-2026-12-14') or report UUID.",
    ),
    session: AsyncSession = Depends(get_session),
    admin: AdminSessionContext | None = Depends(get_optional_admin_session),
) -> AiReportDetailOut:
    found = await reports_repo.get_ai_report_detail_by_slug_or_id(session, report_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Report not found")
    report, evidence, approvals = found

    # Private subscriber reports are strictly owner-scoped under /api/v1/workspace/reports/*.
    if report.visibility == "private":
        raise HTTPException(status_code=404, detail="Report not found")

    if admin is None and not _is_publicly_accessible_report(report):
        raise HTTPException(status_code=404, detail="Report not found")

    if admin is not None:
        response.headers["Cache-Control"] = "no-store"

    publications = (
        await reports_repo.list_report_publications(session, report.id)
        if admin is not None
        else []
    )
    visible_approvals = approvals if admin is not None else []
    relations = await reports_repo.list_report_relations(session, report.id)
    return _build_report_detail(report, evidence, visible_approvals, publications, relations)


@router.post(
    "/{report_id}/submit-for-review",
    response_model=ReportReviewActionResponse,
    summary="Submit a draft report into the human review queue (draft -> in_review; administrator only)",
)
async def submit_report_for_review_endpoint(
    report_id: uuid.UUID,
    response: Response,
    session: AsyncSession = Depends(get_session),
    _admin: AdminSessionContext = Depends(require_admin_session),
) -> ReportReviewActionResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        report, evidence, approvals = await reports_repo.submit_report_for_review(session, report_id)
        publications = await reports_repo.list_report_publications(session, report.id)
        await session.commit()
    except reports_repo.ReportNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail="Report not found") from exc
    except reports_repo.InvalidReportTransitionError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ReportReviewActionResponse(
        report=_build_report_detail(report, evidence, approvals, publications),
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
        publications = await reports_repo.list_report_publications(session, report.id)
        await session.commit()
    except reports_repo.ReportNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail="Report not found") from exc
    except reports_repo.InvalidReportTransitionError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ReportReviewActionResponse(
        report=_build_report_detail(report, evidence, approvals, publications),
        approval=ReportApprovalOut.model_validate(approval),
    )


@router.post(
    "/{report_id}/approve",
    response_model=ReportReviewActionResponse,
    summary="Approve a report in review (in_review -> approved)",
    description=(
        "Records an append-only `approved` decision in `report_approvals` and transitions the "
        "report to `approved` without triggering publication. Requires authenticated administrator session."
    ),
)
async def approve_report_endpoint(
    report_id: uuid.UUID,
    payload: ReportApproveRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    _admin: AdminSessionContext = Depends(require_admin_session),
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
        "Requires authenticated administrator session."
    ),
)
async def request_changes_endpoint(
    report_id: uuid.UUID,
    payload: ReportReviewFeedbackRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    _admin: AdminSessionContext = Depends(require_admin_session),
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
        "Requires authenticated administrator session."
    ),
)
async def reject_report_endpoint(
    report_id: uuid.UUID,
    payload: ReportReviewFeedbackRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    _admin: AdminSessionContext = Depends(require_admin_session),
) -> ReportReviewActionResponse:
    return await _apply_decision(
        report_id=report_id,
        decision="rejected",
        reviewer=payload.reviewer,
        notes=payload.notes,
        response=response,
        session=session,
    )


@router.post(
    "/{report_id}/publish/telegram",
    response_model=ReportPublishResponse,
    summary="Publish an approved or published research report to a Telegram destination",
    description=(
        "Publishes an eligible (`approved` or `published`) non-private report to the requested Telegram "
        "destination (`channel` or `private_chat`) over HTTPS, records the outcome in "
        "`report_publications`, and transitions `approved` -> `published` upon confirmed delivery. "
        "Requires authenticated administrator session; private subscriber reports are blocked."
    ),
)
async def publish_report_telegram_endpoint(
    report_id: uuid.UUID,
    request: Request,
    response: Response,
    payload: TelegramPublishRequest = Body(default_factory=TelegramPublishRequest),
    _admin: AdminSessionContext = Depends(require_admin_session),
) -> ReportPublishResponse:
    response.headers["Cache-Control"] = "no-store"
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database session factory not initialized")

    cfg = _get_app_settings(request)
    publisher = getattr(request.app.state, "telegram_publisher", None)

    try:
        report, publication, evidence, approvals, publications = await publish_report_to_telegram(
            session_factory,
            report_id=report_id,
            settings=cfg,
            destination=payload.destination,
            publisher=publisher,
        )
    except TelegramConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except reports_repo.ReportNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Report not found") from exc
    except (reports_repo.InvalidReportTransitionError, reports_repo.DuplicatePublicationError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TelegramAmbiguousTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except TelegramPublishError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return ReportPublishResponse(
        report=_build_report_detail(report, evidence, approvals, publications),
        publication=ReportPublicationOut.model_validate(publication),
    )
