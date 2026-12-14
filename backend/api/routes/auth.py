"""Solana wallet administrator authentication endpoints (challenge, verify, session, logout)."""

from datetime import datetime
from typing import Literal
import uuid
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import (
    get_app_settings,
    get_optional_authenticated_user,
    get_session,
)
from backend.api.rate_limit import (
    RateLimitExceededError,
    consume_rate_limit_bucket,
    resolve_client_ip,
)
from backend.auth.solana import validate_solana_public_key
from backend.auth.service import (
    AuthenticatedUserContext,
    AuthConfigurationError,
    AuthForbiddenError,
    AuthUnauthorizedError,
    clear_session_cookie,
    create_auth_challenge,
    revoke_admin_session,
    set_session_cookie,
    validate_csrf_and_origin,
    verify_challenge_and_create_session,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class AuthChallengeRequest(BaseModel):
    wallet_address: str = Field(min_length=32, max_length=48)


class AuthChallengeResponse(BaseModel):
    challenge_id: uuid.UUID
    wallet_address: str
    nonce: str
    domain: str
    origin: str
    message: str
    issued_at: datetime
    expires_at: datetime


class AuthVerifyRequest(BaseModel):
    challenge_id: uuid.UUID
    wallet_address: str = Field(min_length=32, max_length=48)
    signature: str = Field(min_length=64, max_length=128)


class AuthSessionResponse(BaseModel):
    authenticated: bool
    role: Literal["admin", "subscriber", "public"]
    user_id: uuid.UUID | None = None
    wallet_address: str | None = None
    display_label: str | None = None
    expires_at: datetime | None = None
    csrf_token: str | None = None
    auth_configured: bool = True


@router.post(
    "/challenge",
    response_model=AuthChallengeResponse,
    summary="Issue a short-lived, single-use Solana wallet sign-in challenge",
)
async def issue_auth_challenge(
    payload: AuthChallengeRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> AuthChallengeResponse:
    response.headers["Cache-Control"] = "no-store"
    cfg = get_app_settings(request)
    if not cfg.admin_auth_configured:
        raise HTTPException(
            status_code=503,
            detail="Wallet authentication is not configured on the backend.",
        )

    session_factory = getattr(request.app.state, "session_factory", None)
    client_ip = resolve_client_ip(request, cfg)
    ip_decision = await consume_rate_limit_bucket(
        session_factory,
        scope="auth_challenge:ip",
        identity=client_ip,
        limit=cfg.smip_rate_limit_auth_challenge_ip_per_min,
        settings=cfg,
        require_configured_secret=True,
        failure_policy="fail_closed",
    )
    if not ip_decision.allowed:
        raise RateLimitExceededError(ip_decision.retry_after_seconds)

    normalized_wallet = payload.wallet_address.strip()
    try:
        validate_solana_public_key(normalized_wallet)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Malformed Solana wallet address: {exc}") from exc

    wallet_decision = await consume_rate_limit_bucket(
        session_factory,
        scope="auth_challenge:wallet",
        identity=normalized_wallet,
        limit=cfg.smip_rate_limit_auth_challenge_wallet_per_min,
        settings=cfg,
        require_configured_secret=True,
        failure_policy="fail_closed",
    )
    if not wallet_decision.allowed:
        raise RateLimitExceededError(wallet_decision.retry_after_seconds)

    try:
        issued = await create_auth_challenge(
            session,
            wallet_address=normalized_wallet,
            request=request,
            settings=cfg,
        )
        await session.commit()
    except AuthConfigurationError as exc:
        await session.rollback()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AuthUnauthorizedError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AuthForbiddenError as exc:
        await session.rollback()
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    return AuthChallengeResponse(
        challenge_id=issued.challenge_id,
        wallet_address=issued.wallet_address,
        nonce=issued.nonce,
        domain=issued.domain,
        origin=issued.origin,
        message=issued.message,
        issued_at=issued.issued_at,
        expires_at=issued.expires_at,
    )


@router.post(
    "/verify",
    response_model=AuthSessionResponse,
    summary="Verify Ed25519 wallet signature over challenge and establish administrator session cookie",
)
async def verify_auth_challenge(
    payload: AuthVerifyRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> AuthSessionResponse:
    response.headers["Cache-Control"] = "no-store"
    cfg = get_app_settings(request)
    if not cfg.admin_auth_configured:
        raise HTTPException(
            status_code=503,
            detail="Wallet authentication is not configured on the backend.",
        )

    session_factory = getattr(request.app.state, "session_factory", None)
    client_ip = resolve_client_ip(request, cfg)
    ip_decision = await consume_rate_limit_bucket(
        session_factory,
        scope="auth_verify:ip",
        identity=client_ip,
        limit=cfg.smip_rate_limit_auth_verify_ip_per_min,
        settings=cfg,
        require_configured_secret=True,
        failure_policy="fail_closed",
    )
    if not ip_decision.allowed:
        raise RateLimitExceededError(ip_decision.retry_after_seconds)

    normalized_wallet = payload.wallet_address.strip()
    try:
        validate_solana_public_key(normalized_wallet)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=f"Malformed Solana wallet address: {exc}") from exc

    wallet_decision = await consume_rate_limit_bucket(
        session_factory,
        scope="auth_verify:wallet",
        identity=normalized_wallet,
        limit=cfg.smip_rate_limit_auth_verify_wallet_per_min,
        settings=cfg,
        require_configured_secret=True,
        failure_policy="fail_closed",
    )
    if not wallet_decision.allowed:
        raise RateLimitExceededError(wallet_decision.retry_after_seconds)

    try:
        admin_ctx, raw_token, ttl_seconds = await verify_challenge_and_create_session(
            session,
            challenge_id=payload.challenge_id,
            wallet_address=normalized_wallet,
            signature=payload.signature,
            request=request,
            settings=cfg,
        )
        await session.commit()
    except AuthConfigurationError as exc:
        await session.rollback()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AuthUnauthorizedError as exc:
        await session.rollback()
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except AuthForbiddenError as exc:
        await session.rollback()
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    set_session_cookie(
        response,
        request=request,
        settings=cfg,
        raw_token=raw_token,
        max_age_seconds=ttl_seconds,
    )
    return AuthSessionResponse(
        authenticated=True,
        role=admin_ctx.role,
        user_id=admin_ctx.user_id,
        wallet_address=admin_ctx.wallet_address,
        display_label=admin_ctx.display_label,
        expires_at=admin_ctx.expires_at,
        csrf_token=admin_ctx.csrf_token,
        auth_configured=True,
    )


@router.get(
    "/session",
    response_model=AuthSessionResponse,
    summary="Inspect current authoritative backend authentication session",
)
async def get_auth_session(
    request: Request,
    response: Response,
    user: AuthenticatedUserContext | None = Depends(get_optional_authenticated_user),
) -> AuthSessionResponse:
    response.headers["Cache-Control"] = "no-store"
    cfg = get_app_settings(request)
    if user is None:
        return AuthSessionResponse(
            authenticated=False,
            role="public",
            auth_configured=cfg.admin_auth_configured,
        )
    return AuthSessionResponse(
        authenticated=True,
        role=user.role,
        user_id=user.user_id,
        wallet_address=user.wallet_address,
        display_label=user.display_label,
        expires_at=user.expires_at,
        csrf_token=user.csrf_token,
        auth_configured=True,
    )


@router.post(
    "/logout",
    response_model=AuthSessionResponse,
    summary="Revoke authenticated session and clear session cookie",
)
async def logout_admin_session(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    user: AuthenticatedUserContext | None = Depends(get_optional_authenticated_user),
) -> AuthSessionResponse:
    response.headers["Cache-Control"] = "no-store"
    cfg = get_app_settings(request)
    if user is not None:
        try:
            validate_csrf_and_origin(
                request,
                settings=cfg,
                expected_csrf_token=user.csrf_token,
            )
        except AuthForbiddenError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        await revoke_admin_session(session, session_id=user.session_id)
        await session.commit()

    clear_session_cookie(response, request=request, settings=cfg)
    return AuthSessionResponse(
        authenticated=False,
        role="public",
        auth_configured=cfg.admin_auth_configured,
    )
