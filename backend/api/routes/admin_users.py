"""Administrator-only allowlisted wallet user management endpoints (V2.6-C1)."""

from datetime import datetime
from typing import Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_app_settings, get_session, require_admin_session
from backend.api.schemas import PaginatedResponse, PaginationMeta
from backend.auth.service import AdminSessionContext
from backend.repositories import users as users_repo

router = APIRouter(prefix="/api/v1/admin/users", tags=["admin-users"])


class AdminUserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    wallet_address: str
    role: Literal["admin", "subscriber"]
    display_label: str | None = None
    is_active: bool
    deactivated_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class AdminUserCreateRequest(BaseModel):
    wallet_address: str = Field(min_length=32, max_length=48)
    role: Literal["admin", "subscriber"] = "subscriber"
    display_label: str | None = Field(default=None, max_length=120)


class AdminUserUpdateRequest(BaseModel):
    display_label: str | None = Field(default=None, max_length=120)
    role: Literal["admin", "subscriber"] | None = None


class AdminUserDeactivateResponse(BaseModel):
    user: AdminUserOut
    revoked_sessions_count: int


@router.get(
    "",
    response_model=PaginatedResponse[AdminUserOut],
    summary="List allowlisted wallet users (administrator only)",
)
async def list_admin_users(
    response: Response,
    role: Literal["admin", "subscriber"] | None = Query(default=None),
    active_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _admin: AdminSessionContext = Depends(require_admin_session),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[AdminUserOut]:
    response.headers["Cache-Control"] = "no-store"
    rows, total = await users_repo.list_users(
        session,
        role=role,
        active_only=active_only,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse[AdminUserOut](
        items=[AdminUserOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(
            limit=limit,
            offset=offset,
            total=total,
            has_more=(offset + len(rows)) < total,
        ),
    )


@router.post(
    "",
    response_model=AdminUserOut,
    status_code=201,
    summary="Add an allowlisted subscriber or administrator wallet (administrator only)",
)
async def create_admin_user(
    payload: AdminUserCreateRequest,
    response: Response,
    _admin: AdminSessionContext = Depends(require_admin_session),
    session: AsyncSession = Depends(get_session),
) -> AdminUserOut:
    response.headers["Cache-Control"] = "no-store"
    try:
        user = await users_repo.create_user(
            session,
            wallet_address=payload.wallet_address,
            role=payload.role,
            display_label=payload.display_label,
        )
        await session.commit()
    except users_repo.DuplicateWalletError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return AdminUserOut.model_validate(user)


@router.patch(
    "/{user_id}",
    response_model=AdminUserOut,
    summary="Update permitted user attributes (administrator only)",
)
async def update_admin_user(
    user_id: uuid.UUID,
    payload: AdminUserUpdateRequest,
    request: Request,
    response: Response,
    _admin: AdminSessionContext = Depends(require_admin_session),
    session: AsyncSession = Depends(get_session),
) -> AdminUserOut:
    response.headers["Cache-Control"] = "no-store"
    cfg = get_app_settings(request)
    bootstrap_wallet = (cfg.smip_admin_wallet_address or "").strip()
    update_label = "display_label" in payload.model_fields_set
    try:
        user = await users_repo.update_user(
            session,
            user_id=user_id,
            bootstrap_admin_wallet=bootstrap_wallet,
            display_label=payload.display_label,
            update_display_label=update_label,
            role=payload.role,
        )
        await session.commit()
    except users_repo.UserNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except users_repo.BootstrapAdminProtectionError as exc:
        await session.rollback()
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return AdminUserOut.model_validate(user)


@router.post(
    "/{user_id}/deactivate",
    response_model=AdminUserDeactivateResponse,
    summary="Deactivate a subscriber account and immediately revoke active sessions (administrator only)",
)
async def deactivate_admin_user(
    user_id: uuid.UUID,
    request: Request,
    response: Response,
    _admin: AdminSessionContext = Depends(require_admin_session),
    session: AsyncSession = Depends(get_session),
) -> AdminUserDeactivateResponse:
    response.headers["Cache-Control"] = "no-store"
    cfg = get_app_settings(request)
    bootstrap_wallet = (cfg.smip_admin_wallet_address or "").strip()
    try:
        user, revoked_count = await users_repo.deactivate_user_and_revoke_sessions(
            session,
            user_id=user_id,
            bootstrap_admin_wallet=bootstrap_wallet,
        )
        await session.commit()
    except users_repo.UserNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except users_repo.BootstrapAdminProtectionError as exc:
        await session.rollback()
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return AdminUserDeactivateResponse(
        user=AdminUserOut.model_validate(user),
        revoked_sessions_count=revoked_count,
    )


@router.post(
    "/{user_id}/reactivate",
    response_model=AdminUserOut,
    summary="Reactivate a deactivated user account (administrator only)",
)
async def reactivate_admin_user(
    user_id: uuid.UUID,
    response: Response,
    _admin: AdminSessionContext = Depends(require_admin_session),
    session: AsyncSession = Depends(get_session),
) -> AdminUserOut:
    response.headers["Cache-Control"] = "no-store"
    try:
        user = await users_repo.reactivate_user(session, user_id=user_id)
        await session.commit()
    except users_repo.UserNotFoundError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return AdminUserOut.model_validate(user)
