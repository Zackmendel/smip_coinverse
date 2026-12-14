"""Authenticated subscriber workspace endpoints for watchlists, personal feed, and alerts (V2.6-C2)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session, require_authenticated_user
from backend.api.routes.reports import _build_report_detail
from backend.api.schemas import (
    AiReportDetailOut,
    AiReportSummaryOut,
    IntelligenceEventOut,
    PaginatedResponse,
    PaginationMeta,
    ReportApprovalOut,
    ReportReviewActionResponse,
)
from backend.auth.service import AuthenticatedUserContext
from backend.config import DatabaseSettings, get_database_settings
from backend.publishing.telegram import (
    TELEGRAM_MAX_MESSAGE_LENGTH,
    format_subscriber_telegram_preview,
)
from backend.repositories import research_requests as research_repo
from backend.repositories import workspace as workspace_repo

router = APIRouter(prefix="/api/v1/workspace", tags=["workspace"])


# ---------------------------------------------------------------------------
# Request & Response Schemas
# ---------------------------------------------------------------------------


class WatchlistItemCreateRequest(BaseModel):
    asset_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None
    notes: str | None = Field(default=None, max_length=280)


class WatchlistItemOut(BaseModel):
    id: uuid.UUID
    target_type: Literal["asset", "pool"]
    asset_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None
    asset_symbol: str | None = None
    asset_name: str | None = None
    asset_mint_address: str | None = None
    pool_name: str | None = None
    pool_address: str | None = None
    pool_monitoring_status: str | None = None
    notes: str | None = None
    created_at: datetime


class WorkspaceFeedResponse(BaseModel):
    watched_targets_count: int
    items: list[IntelligenceEventOut]
    pagination: PaginationMeta


class AlertRuleCreateRequest(BaseModel):
    asset_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None
    event_types: list[str] = Field(default_factory=list, max_length=32)
    min_severity: Literal["info", "warning", "critical"] = "warning"
    min_significance_score: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    is_enabled: bool = True


class AlertRuleUpdateRequest(BaseModel):
    event_types: list[str] | None = Field(default=None, max_length=32)
    min_severity: Literal["info", "warning", "critical"] | None = None
    min_significance_score: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    is_enabled: bool | None = None


class AlertRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    asset_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None
    event_types: list[str] = Field(default_factory=list)
    min_severity: Literal["info", "warning", "critical"]
    min_significance_score: Decimal | None = None
    is_enabled: bool
    created_at: datetime
    updated_at: datetime


class AlertRuleDeleteResponse(BaseModel):
    rule_id: uuid.UUID
    outcome: Literal["deleted", "disabled"]


class AlertDeliveryOut(BaseModel):
    id: int
    rule_id: uuid.UUID
    intelligence_event_id: uuid.UUID
    event_type: str
    severity: str
    significance_tier: str | None = None
    significance_score: Decimal | None = None
    title: str
    summary: str | None = None
    detected_at: datetime
    triggered_at: datetime
    acknowledged: bool
    acknowledged_at: datetime | None = None
    matched_snapshot: dict[str, Any] = Field(default_factory=dict)


class AlertAcknowledgementOut(BaseModel):
    delivery_id: int
    acknowledged_at: datetime
    created: bool


# ---------------------------------------------------------------------------
# Watchlist Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "/watchlist",
    response_model=PaginatedResponse[WatchlistItemOut],
    summary="List authenticated user's personal watchlist",
)
async def get_workspace_watchlist(
    response: Response,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[WatchlistItemOut]:
    response.headers["Cache-Control"] = "no-store"
    rows, total = await workspace_repo.list_watchlist_items(
        session, owner_user_id=user.user_id, limit=limit, offset=offset
    )
    return PaginatedResponse[WatchlistItemOut](
        items=[WatchlistItemOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(
            limit=limit,
            offset=offset,
            total=total,
            has_more=(offset + len(rows)) < total,
        ),
    )


@router.post(
    "/watchlist",
    response_model=WatchlistItemOut,
    status_code=201,
    summary="Add an existing asset or pool to the user's personal watchlist",
)
async def add_workspace_watchlist_item(
    payload: WatchlistItemCreateRequest,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> WatchlistItemOut:
    response.headers["Cache-Control"] = "no-store"
    try:
        item = await workspace_repo.add_watchlist_item(
            session,
            owner_user_id=user.user_id,
            asset_id=payload.asset_id,
            pool_id=payload.pool_id,
            notes=payload.notes,
        )
        await session.commit()
    except workspace_repo.WorkspaceValidationError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except workspace_repo.WorkspaceNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except workspace_repo.WorkspaceConflictError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    rows, _ = await workspace_repo.list_watchlist_items(
        session, owner_user_id=user.user_id, limit=500, offset=0
    )
    matched = next((r for r in rows if r["id"] == item.id), None)
    assert matched is not None
    return WatchlistItemOut.model_validate(matched)


@router.delete(
    "/watchlist/{watchlist_id}",
    status_code=204,
    summary="Remove a watchlist item owned by the authenticated user",
)
async def delete_workspace_watchlist_item(
    watchlist_id: uuid.UUID,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> Response:
    response.headers["Cache-Control"] = "no-store"
    try:
        await workspace_repo.remove_watchlist_item(
            session, owner_user_id=user.user_id, watchlist_id=watchlist_id
        )
        await session.commit()
    except workspace_repo.WorkspaceNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# Personal Intelligence Feed
# ---------------------------------------------------------------------------


@router.get(
    "/feed",
    response_model=WorkspaceFeedResponse,
    summary="Personalised intelligence feed filtered by the user's watchlist",
)
async def get_workspace_feed(
    response: Response,
    min_severity: Literal["info", "warning", "critical"] | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> WorkspaceFeedResponse:
    response.headers["Cache-Control"] = "no-store"
    events, total, watched_count = await workspace_repo.list_personal_intelligence_feed(
        session,
        owner_user_id=user.user_id,
        min_severity=min_severity,
        limit=limit,
        offset=offset,
    )
    return WorkspaceFeedResponse(
        watched_targets_count=watched_count,
        items=[IntelligenceEventOut.model_validate(ev) for ev in events],
        pagination=PaginationMeta(
            limit=limit,
            offset=offset,
            total=total,
            has_more=(offset + len(events)) < total,
        ),
    )


# ---------------------------------------------------------------------------
# Alert Rules, Deliveries & Append-Only Acknowledgement
# ---------------------------------------------------------------------------


@router.get(
    "/alerts/rules",
    response_model=PaginatedResponse[AlertRuleOut],
    summary="List authenticated user's personal alert rules",
)
async def list_workspace_alert_rules(
    response: Response,
    enabled_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[AlertRuleOut]:
    response.headers["Cache-Control"] = "no-store"
    rows, total = await workspace_repo.list_alert_rules(
        session,
        owner_user_id=user.user_id,
        enabled_only=enabled_only,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse[AlertRuleOut](
        items=[AlertRuleOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(
            limit=limit,
            offset=offset,
            total=total,
            has_more=(offset + len(rows)) < total,
        ),
    )


@router.post(
    "/alerts/rules",
    response_model=AlertRuleOut,
    status_code=201,
    summary="Create a personal alert rule",
)
async def create_workspace_alert_rule(
    payload: AlertRuleCreateRequest,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> AlertRuleOut:
    response.headers["Cache-Control"] = "no-store"
    try:
        rule = await workspace_repo.create_alert_rule(
            session,
            owner_user_id=user.user_id,
            asset_id=payload.asset_id,
            pool_id=payload.pool_id,
            event_types=payload.event_types,
            min_severity=payload.min_severity,
            min_significance_score=payload.min_significance_score,
            is_enabled=payload.is_enabled,
        )
        await session.commit()
    except workspace_repo.WorkspaceValidationError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except workspace_repo.WorkspaceNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return AlertRuleOut.model_validate(rule)


@router.patch(
    "/alerts/rules/{rule_id}",
    response_model=AlertRuleOut,
    summary="Update or enable/disable an alert rule owned by the authenticated user",
)
async def update_workspace_alert_rule(
    rule_id: uuid.UUID,
    payload: AlertRuleUpdateRequest,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> AlertRuleOut:
    response.headers["Cache-Control"] = "no-store"
    update_sig = "min_significance_score" in payload.model_fields_set
    try:
        rule = await workspace_repo.update_alert_rule(
            session,
            owner_user_id=user.user_id,
            rule_id=rule_id,
            event_types=payload.event_types,
            min_severity=payload.min_severity,
            min_significance_score=payload.min_significance_score,
            update_min_significance_score=update_sig,
            is_enabled=payload.is_enabled,
        )
        await session.commit()
    except workspace_repo.WorkspaceNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except workspace_repo.WorkspaceValidationError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return AlertRuleOut.model_validate(rule)


@router.delete(
    "/alerts/rules/{rule_id}",
    response_model=AlertRuleDeleteResponse,
    summary="Delete an unused alert rule or soft-disable a rule with historical deliveries",
)
async def delete_workspace_alert_rule(
    rule_id: uuid.UUID,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> AlertRuleDeleteResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        outcome = await workspace_repo.delete_or_disable_alert_rule(
            session, owner_user_id=user.user_id, rule_id=rule_id
        )
        await session.commit()
    except workspace_repo.WorkspaceNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return AlertRuleDeleteResponse(rule_id=rule_id, outcome=outcome)


@router.get(
    "/alerts/deliveries",
    response_model=PaginatedResponse[AlertDeliveryOut],
    summary="List immutable alert deliveries and acknowledgement status for the authenticated user",
)
async def list_workspace_alert_deliveries(
    response: Response,
    unacknowledged_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[AlertDeliveryOut]:
    response.headers["Cache-Control"] = "no-store"
    rows, total = await workspace_repo.list_alert_deliveries(
        session,
        owner_user_id=user.user_id,
        unacknowledged_only=unacknowledged_only,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse[AlertDeliveryOut](
        items=[AlertDeliveryOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(
            limit=limit,
            offset=offset,
            total=total,
            has_more=(offset + len(rows)) < total,
        ),
    )


@router.post(
    "/alerts/deliveries/{delivery_id}/acknowledge",
    response_model=AlertAcknowledgementOut,
    summary="Idempotently append an immutable acknowledgement for an alert delivery",
)
async def acknowledge_workspace_alert_delivery(
    delivery_id: int,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> AlertAcknowledgementOut:
    response.headers["Cache-Control"] = "no-store"
    try:
        ack, created = await workspace_repo.acknowledge_alert_delivery(
            session, owner_user_id=user.user_id, delivery_id=delivery_id
        )
        await session.commit()
    except workspace_repo.WorkspaceNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return AlertAcknowledgementOut(
        delivery_id=ack.delivery_id,
        acknowledged_at=ack.acknowledged_at,
        created=created,
    )


# ---------------------------------------------------------------------------
# V2.6-C3: Private Research Requests & Subscriber Review Desk
# ---------------------------------------------------------------------------


def _get_app_settings(request: Request) -> DatabaseSettings:
    cfg = getattr(request.app.state, "settings", None)
    return cfg if isinstance(cfg, DatabaseSettings) else get_database_settings()


def _subscriber_reviewer_identity(user: AuthenticatedUserContext) -> str:
    label = (user.display_label or "").strip()
    short_wallet = (
        f"{user.wallet_address[:4]}...{user.wallet_address[-4:]}"
        if len(user.wallet_address) > 10
        else user.wallet_address
    )
    return f"{label} ({short_wallet})" if label else short_wallet


class ResearchRequestCreateRequest(BaseModel):
    client_idempotency_key: str = Field(min_length=1, max_length=128)
    report_type: Literal["token_research", "price_movement", "onchain_activity"]
    scope_type: Literal["asset", "pool", "ecosystem"]
    asset_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None
    custom_instructions: str | None = Field(default=None, max_length=1000)


class ResearchRequestOut(BaseModel):
    id: uuid.UUID
    quota_date_utc: date
    client_idempotency_key: str
    report_type: Literal["token_research", "price_movement", "onchain_activity"]
    scope_type: Literal["asset", "pool", "ecosystem"]
    asset_id: uuid.UUID | None = None
    asset_symbol: str | None = None
    asset_name: str | None = None
    asset_mint_address: str | None = None
    pool_id: uuid.UUID | None = None
    pool_name: str | None = None
    pool_address: str | None = None
    custom_instructions: str | None = None
    status: Literal["pending", "claimed", "completed", "failed"]
    attempts: int
    max_attempts: int
    next_retry_after: datetime | None = None
    resulting_report_id: uuid.UUID | None = None
    resulting_report_title: str | None = None
    resulting_report_status: str | None = None
    resulting_report_validation_status: str | None = None
    failure_kind: Literal["transient", "permanent"] | None = None
    error_message: str | None = None
    created_at: datetime
    completed_at: datetime | None = None


class ResearchRequestSubmitResponse(BaseModel):
    created: bool
    daily_quota: int
    used_today_utc: int
    remaining_today_utc: int
    request: ResearchRequestOut


class ResearchRequestListResponse(BaseModel):
    daily_quota: int
    used_today_utc: int
    remaining_today_utc: int
    items: list[ResearchRequestOut]
    pagination: PaginationMeta


class SocialDraftUpdateRequest(BaseModel):
    social_draft_text: str | None = Field(default=None, max_length=3800)


class SubscriberReviewDecisionRequest(BaseModel):
    notes: str | None = Field(default=None, max_length=1000)


class SubscriberReviewFeedbackRequest(BaseModel):
    notes: str = Field(min_length=1, max_length=1000)


class SubscriberTelegramPreviewOut(BaseModel):
    report_id: uuid.UUID
    preview_html: str
    uses_custom_draft: bool
    character_count: int
    max_length: int
    publishing_available: bool
    publishing_status_reason: str


class SubscriberTelegramStatusOut(BaseModel):
    verified_destinations_supported: bool
    status: Literal["verification_workflow_pending_approval"]
    destinations: list[dict[str, Any]] = Field(default_factory=list)
    note: str


@router.get(
    "/research-requests",
    response_model=ResearchRequestListResponse,
    summary="List authenticated user's private research requests and UTC daily quota status",
)
async def list_workspace_research_requests(
    request: Request,
    response: Response,
    status: Literal["pending", "claimed", "completed", "failed"] | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> ResearchRequestListResponse:
    response.headers["Cache-Control"] = "no-store"
    cfg = _get_app_settings(request)
    rows, total, used_today = await research_repo.list_research_requests(
        session,
        owner_user_id=user.user_id,
        status=status,
        limit=limit,
        offset=offset,
    )
    quota = cfg.v2_subscriber_daily_research_quota
    return ResearchRequestListResponse(
        daily_quota=quota,
        used_today_utc=used_today,
        remaining_today_utc=max(0, quota - used_today),
        items=[ResearchRequestOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(
            limit=limit,
            offset=offset,
            total=total,
            has_more=(offset + len(rows)) < total,
        ),
    )


@router.post(
    "/research-requests",
    response_model=ResearchRequestSubmitResponse,
    status_code=201,
    summary="Submit a private research request with client idempotency and atomic UTC daily quota",
)
async def submit_workspace_research_request(
    payload: ResearchRequestCreateRequest,
    request: Request,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> ResearchRequestSubmitResponse:
    response.headers["Cache-Control"] = "no-store"
    cfg = _get_app_settings(request)
    quota = cfg.v2_subscriber_daily_research_quota
    try:
        item, created = await research_repo.submit_research_request(
            session,
            owner_user_id=user.user_id,
            client_idempotency_key=payload.client_idempotency_key,
            report_type=payload.report_type,
            scope_type=payload.scope_type,
            asset_id=payload.asset_id,
            pool_id=payload.pool_id,
            custom_instructions=payload.custom_instructions,
            daily_quota=quota,
            max_attempts=cfg.v2_subscriber_request_max_attempts,
        )
        used_today = await research_repo.count_user_requests_for_utc_day(
            session, owner_user_id=user.user_id
        )
        await session.commit()
    except research_repo.ResearchValidationError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except research_repo.ResearchNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except research_repo.ResearchQuotaExceededError as exc:
        await session.rollback()
        raise HTTPException(status_code=429, detail=str(exc)) from exc

    if not created:
        response.status_code = 200
    return ResearchRequestSubmitResponse(
        created=created,
        daily_quota=quota,
        used_today_utc=used_today,
        remaining_today_utc=max(0, quota - used_today),
        request=ResearchRequestOut.model_validate(item),
    )


@router.get(
    "/research-requests/{request_id}",
    response_model=ResearchRequestOut,
    summary="Retrieve a single subscriber-owned research request",
)
async def get_workspace_research_request(
    request_id: uuid.UUID,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> ResearchRequestOut:
    response.headers["Cache-Control"] = "no-store"
    item = await research_repo.get_research_request(
        session, owner_user_id=user.user_id, request_id=request_id
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Research request not found.")
    return ResearchRequestOut.model_validate(item)


@router.get(
    "/reports",
    response_model=PaginatedResponse[AiReportSummaryOut],
    summary="List authenticated user's private research reports",
)
async def list_workspace_private_reports(
    response: Response,
    status: Literal["draft", "in_review", "approved", "changes_requested", "rejected"] | None = Query(
        default=None
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[AiReportSummaryOut]:
    response.headers["Cache-Control"] = "no-store"
    rows, total = await research_repo.list_private_reports(
        session,
        owner_user_id=user.user_id,
        status=status,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse[AiReportSummaryOut](
        items=[AiReportSummaryOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(
            limit=limit,
            offset=offset,
            total=total,
            has_more=(offset + len(rows)) < total,
        ),
    )


@router.get(
    "/reports/{report_id}",
    response_model=AiReportDetailOut,
    summary="Retrieve a subscriber-owned private research report with evidence, approvals, and publications",
)
async def get_workspace_private_report(
    report_id: uuid.UUID,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> AiReportDetailOut:
    response.headers["Cache-Control"] = "no-store"
    found = await research_repo.get_private_report_detail(
        session, owner_user_id=user.user_id, report_id=report_id
    )
    if found is None:
        raise HTTPException(status_code=404, detail="Private report not found.")
    report, evidence, approvals, publications, relations = found
    return _build_report_detail(report, evidence, approvals, publications, relations)


@router.patch(
    "/reports/{report_id}/social-draft",
    response_model=AiReportDetailOut,
    summary="Edit the subscriber social publication draft for an owned validated private report",
)
async def update_workspace_private_report_social_draft(
    report_id: uuid.UUID,
    payload: SocialDraftUpdateRequest,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> AiReportDetailOut:
    response.headers["Cache-Control"] = "no-store"
    try:
        await research_repo.update_private_report_social_draft(
            session,
            owner_user_id=user.user_id,
            report_id=report_id,
            social_draft_text=payload.social_draft_text,
        )
        await session.commit()
    except research_repo.ResearchNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except research_repo.ResearchValidationError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except research_repo.ResearchConflictError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    found = await research_repo.get_private_report_detail(
        session, owner_user_id=user.user_id, report_id=report_id
    )
    assert found is not None
    report, evidence, approvals, publications, relations = found
    return _build_report_detail(report, evidence, approvals, publications, relations)


@router.get(
    "/reports/{report_id}/telegram-preview",
    response_model=SubscriberTelegramPreviewOut,
    summary="Preview formatted Telegram HTML for an owned private report",
)
async def get_workspace_private_report_telegram_preview(
    report_id: uuid.UUID,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> SubscriberTelegramPreviewOut:
    response.headers["Cache-Control"] = "no-store"
    found = await research_repo.get_private_report_detail(
        session, owner_user_id=user.user_id, report_id=report_id
    )
    if found is None:
        raise HTTPException(status_code=404, detail="Private report not found.")
    report, *_ = found
    preview_html, uses_custom = format_subscriber_telegram_preview(report)
    return SubscriberTelegramPreviewOut(
        report_id=report.id,
        preview_html=preview_html,
        uses_custom_draft=uses_custom,
        character_count=len(preview_html),
        max_length=TELEGRAM_MAX_MESSAGE_LENGTH,
        publishing_available=False,
        publishing_status_reason=(
            "Per-subscriber verified Telegram destination onboarding is pending architecture "
            "approval; arbitrary subscriber chat IDs are not permitted."
        ),
    )


@router.post(
    "/reports/{report_id}/submit-for-review",
    response_model=ReportReviewActionResponse,
    summary="Submit an owned validated private report into the Subscriber Review Desk (draft -> in_review)",
)
async def submit_workspace_private_report_for_review(
    report_id: uuid.UUID,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> ReportReviewActionResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        report, evidence, approvals, publications, relations = (
            await research_repo.submit_private_report_for_review(
                session, owner_user_id=user.user_id, report_id=report_id
            )
        )
        await session.commit()
    except research_repo.ResearchNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except research_repo.ResearchConflictError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ReportReviewActionResponse(
        report=_build_report_detail(report, evidence, approvals, publications, relations),
        approval=None,
    )


async def _apply_subscriber_decision(
    *,
    report_id: uuid.UUID,
    decision: Literal["approved", "changes_requested", "rejected"],
    notes: str | None,
    user: AuthenticatedUserContext,
    response: Response,
    session: AsyncSession,
) -> ReportReviewActionResponse:
    response.headers["Cache-Control"] = "no-store"
    reviewer = _subscriber_reviewer_identity(user)
    try:
        report, approval, evidence, approvals, publications, relations = (
            await research_repo.record_private_report_review_decision(
                session,
                owner_user_id=user.user_id,
                report_id=report_id,
                decision=decision,
                reviewer=reviewer,
                notes=notes,
            )
        )
        await session.commit()
    except research_repo.ResearchNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except research_repo.ResearchConflictError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ReportReviewActionResponse(
        report=_build_report_detail(report, evidence, approvals, publications, relations),
        approval=ReportApprovalOut.model_validate(approval),
    )


@router.post(
    "/reports/{report_id}/approve",
    response_model=ReportReviewActionResponse,
    summary="Approve an owned private report in review (in_review -> approved; does not auto-publish)",
)
async def approve_workspace_private_report(
    report_id: uuid.UUID,
    payload: SubscriberReviewDecisionRequest,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> ReportReviewActionResponse:
    return await _apply_subscriber_decision(
        report_id=report_id,
        decision="approved",
        notes=payload.notes,
        user=user,
        response=response,
        session=session,
    )


@router.post(
    "/reports/{report_id}/request-changes",
    response_model=ReportReviewActionResponse,
    summary="Request changes on an owned private report in review (in_review -> changes_requested)",
)
async def request_changes_workspace_private_report(
    report_id: uuid.UUID,
    payload: SubscriberReviewFeedbackRequest,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> ReportReviewActionResponse:
    return await _apply_subscriber_decision(
        report_id=report_id,
        decision="changes_requested",
        notes=payload.notes,
        user=user,
        response=response,
        session=session,
    )


@router.post(
    "/reports/{report_id}/reject",
    response_model=ReportReviewActionResponse,
    summary="Reject an owned private report in review (in_review -> rejected)",
)
async def reject_workspace_private_report(
    report_id: uuid.UUID,
    payload: SubscriberReviewFeedbackRequest,
    response: Response,
    user: AuthenticatedUserContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_session),
) -> ReportReviewActionResponse:
    return await _apply_subscriber_decision(
        report_id=report_id,
        decision="rejected",
        notes=payload.notes,
        user=user,
        response=response,
        session=session,
    )


@router.get(
    "/telegram/status",
    response_model=SubscriberTelegramStatusOut,
    summary="Return subscriber Telegram destination verification status",
)
async def get_workspace_telegram_status(
    response: Response,
    _user: AuthenticatedUserContext = Depends(require_authenticated_user),
) -> SubscriberTelegramStatusOut:
    response.headers["Cache-Control"] = "no-store"
    return SubscriberTelegramStatusOut(
        verified_destinations_supported=False,
        status="verification_workflow_pending_approval",
        destinations=[],
        note=(
            "Subscriber external Telegram publishing requires an approved administrator-managed "
            "verified destination table and ownership-verification workflow. Arbitrary subscriber "
            "chat IDs and admin global channels are intentionally blocked."
        ),
    )
