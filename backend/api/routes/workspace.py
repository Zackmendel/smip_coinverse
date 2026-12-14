"""Authenticated subscriber workspace endpoints for watchlists, personal feed, and alerts (V2.6-C2)."""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session, require_authenticated_user
from backend.api.schemas import IntelligenceEventOut, PaginatedResponse, PaginationMeta
from backend.auth.service import AuthenticatedUserContext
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
