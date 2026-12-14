"""FastAPI dependency injection helpers for DB sessions, UTC queries, and admin wallet auth."""

from collections.abc import AsyncIterator
from datetime import datetime
from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.auth.service import (
    AdminSessionContext,
    AuthenticatedUserContext,
    AuthForbiddenError,
    extract_session_token_from_request,
    get_active_user_session,
    validate_csrf_and_origin,
)
from backend.config import DatabaseSettings, get_database_settings
from backend.ingestion.timestamps import require_utc_datetime


def get_app_settings(request: Request) -> DatabaseSettings:
    cfg = getattr(request.app.state, "settings", None)
    return cfg if isinstance(cfg, DatabaseSettings) else get_database_settings()


def get_engine(request: Request) -> AsyncEngine:
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        raise HTTPException(status_code=503, detail="Database engine not initialized")
    return engine


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database session factory not initialized")
    async with session_factory() as session:
        yield session


def validate_utc_query_datetime(value: datetime | None, *, param_name: str) -> datetime | None:
    if value is None:
        return None
    try:
        return require_utc_datetime(value, field_name=param_name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


async def get_optional_authenticated_user(
    request: Request,
) -> AuthenticatedUserContext | None:
    """Return active authenticated user (`admin` or `subscriber`) from PostgreSQL, or None."""
    cfg = get_app_settings(request)
    if not cfg.admin_auth_configured:
        return None
    if not extract_session_token_from_request(request):
        return None

    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        return None
    async with session_factory() as auth_session:
        return await get_active_user_session(auth_session, request=request, settings=cfg)


async def require_authenticated_user(
    request: Request,
) -> AuthenticatedUserContext:
    """Enforce active authenticated user session + CSRF/Origin checks on mutating requests."""
    cfg = get_app_settings(request)
    user_ctx = await get_optional_authenticated_user(request)
    if user_ctx is None:
        raise HTTPException(status_code=401, detail="Authentication required.")

    if request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
        try:
            validate_csrf_and_origin(
                request,
                settings=cfg,
                expected_csrf_token=user_ctx.csrf_token,
            )
        except AuthForbiddenError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    return user_ctx


async def get_optional_admin_session(
    request: Request,
) -> AdminSessionContext | None:
    """Return active administrator session if valid and `users.role == 'admin'`, else None."""
    user_ctx = await get_optional_authenticated_user(request)
    if user_ctx is None or user_ctx.role != "admin":
        return None
    return user_ctx


async def require_admin_session(
    request: Request,
) -> AdminSessionContext:
    """Enforce authenticated administrator session (`users.role == 'admin'`) + CSRF/Origin checks."""
    user_ctx = await require_authenticated_user(request)
    if user_ctx.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator privileges required.")
    return user_ctx
