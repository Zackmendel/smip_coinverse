"""PostgreSQL-backed challenge issuance, atomic consumption, and revocable admin session lifecycle."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
from typing import Literal
from urllib.parse import urlsplit
import uuid
from fastapi import Request, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.solana import (
    build_siws_challenge_message,
    validate_solana_public_key,
    verify_solana_signature,
)
from backend.config import DatabaseSettings
from backend.models.auth import AdminAuthChallenge, AdminAuthSession
from backend.models.workspace import User
from backend.repositories.users import get_user_by_wallet, reconcile_bootstrap_admin

# __Host- prefix is enforced over HTTPS (Secure=True, Path=/, no Domain);
# local loopback HTTP dev uses the unprefixed name because browsers reject __Host- without Secure.
ADMIN_COOKIE_NAME_HTTPS = "__Host-smip_admin_session"
ADMIN_COOKIE_NAME_HTTP = "smip_admin_session"


class AuthError(Exception):
    """Base authentication/authorization error."""


class AuthConfigurationError(AuthError):
    """Raised when required administrator auth settings are missing or invalid."""


class AuthUnauthorizedError(AuthError):
    """Raised on invalid, expired, or replayed challenge/signature/session."""


class AuthForbiddenError(AuthError):
    """Raised when a valid wallet signature is not the configured administrator wallet."""


@dataclass(frozen=True, slots=True)
class AuthenticatedUserContext:
    """Verified server-side authenticated user session context (live role from `users`)."""

    session_id: uuid.UUID
    user_id: uuid.UUID
    wallet_address: str
    role: Literal["admin", "subscriber"]
    csrf_token: str
    issued_at: datetime
    expires_at: datetime
    display_label: str | None = None


# Backward-compatible alias for V2.4 callers.
AdminSessionContext = AuthenticatedUserContext


@dataclass(frozen=True, slots=True)
class IssuedChallenge:
    challenge_id: uuid.UUID
    wallet_address: str
    nonce: str
    domain: str
    origin: str
    message: str
    issued_at: datetime
    expires_at: datetime


def _hash_session_token(raw_token: str, *, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        raw_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def is_https_request(request: Request, settings: DatabaseSettings) -> bool:
    if settings.smip_auth_cookie_secure is not None:
        return settings.smip_auth_cookie_secure
    if settings.smip_auth_trust_proxy_headers:
        forwarded_proto = (
            (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        )
        if forwarded_proto:
            return forwarded_proto == "https"
    return request.url.scheme.lower() == "https"


def _cookie_name_for_request(request: Request, settings: DatabaseSettings) -> str:
    return ADMIN_COOKIE_NAME_HTTPS if is_https_request(request, settings) else ADMIN_COOKIE_NAME_HTTP


def extract_session_token_from_request(request: Request) -> str | None:
    """Read session cookie (preferring __Host- cookie when present)."""
    for name in (ADMIN_COOKIE_NAME_HTTPS, ADMIN_COOKIE_NAME_HTTP):
        val = request.cookies.get(name)
        if val and val.strip():
            return val.strip()
    return None


def set_session_cookie(
    response: Response,
    *,
    request: Request,
    settings: DatabaseSettings,
    raw_token: str,
    max_age_seconds: int,
) -> None:
    secure = is_https_request(request, settings)
    cookie_name = ADMIN_COOKIE_NAME_HTTPS if secure else ADMIN_COOKIE_NAME_HTTP
    response.set_cookie(
        key=cookie_name,
        value=raw_token,
        max_age=max_age_seconds,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(
    response: Response,
    *,
    request: Request,
    settings: DatabaseSettings,
) -> None:
    secure = is_https_request(request, settings)
    for name, sec in (
        (ADMIN_COOKIE_NAME_HTTPS, True),
        (ADMIN_COOKIE_NAME_HTTP, secure),
    ):
        response.delete_cookie(
            key=name,
            path="/",
            httponly=True,
            secure=sec,
            samesite="lax",
        )


def resolve_trusted_origin_and_domain(
    request: Request,
    settings: DatabaseSettings,
) -> tuple[str, str]:
    """Resolve and validate request Origin/Host against configured trusted origins."""
    allowed_origins = {o.rstrip("/") for o in settings.cors_origins}
    origin_hdr = (request.headers.get("origin") or "").strip().rstrip("/")
    if origin_hdr:
        if origin_hdr in allowed_origins:
            parsed = urlsplit(origin_hdr)
            return origin_hdr, parsed.netloc
        raise AuthForbiddenError("Untrusted request origin.")

    # Fallback for direct same-origin / test-client calls without an Origin header
    scheme = "https" if is_https_request(request, settings) else "http"
    host = (request.headers.get("host") or request.url.netloc or "127.0.0.1").strip()
    derived_origin = f"{scheme}://{host}"
    return derived_origin, host


def validate_csrf_and_origin(
    request: Request,
    *,
    settings: DatabaseSettings,
    expected_csrf_token: str,
) -> None:
    """Enforce Origin/Referer allow-list and X-CSRF-Token match on state-changing admin requests."""
    allowed_origins = {o.rstrip("/") for o in settings.cors_origins}
    origin_hdr = (request.headers.get("origin") or "").strip().rstrip("/")
    if origin_hdr:
        if origin_hdr not in allowed_origins:
            raise AuthForbiddenError("Origin not permitted for state-changing request.")
    else:
        referer_hdr = (request.headers.get("referer") or "").strip()
        if referer_hdr:
            ref_parts = urlsplit(referer_hdr)
            ref_origin = f"{ref_parts.scheme}://{ref_parts.netloc}".rstrip("/")
            if ref_origin not in allowed_origins:
                raise AuthForbiddenError("Referer origin not permitted for state-changing request.")

    provided_csrf = (request.headers.get("x-csrf-token") or "").strip()
    if not provided_csrf or not hmac.compare_digest(provided_csrf, expected_csrf_token):
        raise AuthForbiddenError("Missing or invalid CSRF token.")


def _require_valid_admin_config(settings: DatabaseSettings) -> tuple[str, str]:
    try:
        admin_wallet, secret = settings.require_admin_auth_config()
        validate_solana_public_key(admin_wallet)
    except ValueError as exc:
        raise AuthConfigurationError(str(exc)) from exc
    return admin_wallet, secret


async def create_auth_challenge(
    session: AsyncSession,
    *,
    wallet_address: str,
    request: Request,
    settings: DatabaseSettings,
    now_utc: datetime | None = None,
) -> IssuedChallenge:
    """Validate wallet address and persist a single-use, short-lived SIWS challenge."""
    _require_valid_admin_config(settings)
    clean_wallet = wallet_address.strip()
    try:
        validate_solana_public_key(clean_wallet)
    except ValueError as exc:
        raise AuthUnauthorizedError(f"Malformed Solana wallet address: {exc}") from exc

    origin, domain = resolve_trusted_origin_and_domain(request, settings)
    now = now_utc or datetime.now(timezone.utc)
    expires = now + timedelta(minutes=settings.smip_auth_challenge_ttl_minutes)
    nonce = secrets.token_urlsafe(24)
    message = build_siws_challenge_message(
        domain=domain,
        origin=origin,
        wallet_address=clean_wallet,
        nonce=nonce,
        issued_at=now,
        expires_at=expires,
    )

    row = AdminAuthChallenge(
        nonce=nonce,
        wallet_address=clean_wallet,
        domain=domain,
        origin=origin,
        message=message,
        issued_at=now,
        expires_at=expires,
    )
    session.add(row)
    await session.flush()

    return IssuedChallenge(
        challenge_id=row.id,
        wallet_address=clean_wallet,
        nonce=nonce,
        domain=domain,
        origin=origin,
        message=message,
        issued_at=now,
        expires_at=expires,
    )


async def verify_challenge_and_create_session(
    session: AsyncSession,
    *,
    challenge_id: uuid.UUID,
    wallet_address: str,
    signature: str,
    request: Request,
    settings: DatabaseSettings,
    now_utc: datetime | None = None,
) -> tuple[AdminSessionContext, str, int]:
    """Atomically consume challenge, verify Ed25519 signature, check admin wallet, and create session."""
    admin_wallet, secret = _require_valid_admin_config(settings)
    clean_wallet = wallet_address.strip()
    try:
        validate_solana_public_key(clean_wallet)
    except ValueError as exc:
        raise AuthUnauthorizedError(f"Malformed Solana wallet address: {exc}") from exc

    # Validate origin matches challenge origin if browser Origin header is sent
    origin_hdr = (request.headers.get("origin") or "").strip().rstrip("/")
    now = now_utc or datetime.now(timezone.utc)

    # Atomic single-use consumption in PostgreSQL — prevents replay even under concurrency.
    consumed = (
        await session.execute(
            update(AdminAuthChallenge)
            .where(
                AdminAuthChallenge.id == challenge_id,
                AdminAuthChallenge.wallet_address == clean_wallet,
                AdminAuthChallenge.consumed_at.is_(None),
                AdminAuthChallenge.expires_at > now,
            )
            .values(consumed_at=now)
            .returning(AdminAuthChallenge)
        )
    ).scalar_one_or_none()

    if consumed is None:
        # Inspect without mutating to provide a clear, safe error reason
        existing = (
            await session.execute(
                select(AdminAuthChallenge).where(AdminAuthChallenge.id == challenge_id)
            )
        ).scalar_one_or_none()
        if existing is None:
            raise AuthUnauthorizedError("Authentication challenge not found.")
        if existing.wallet_address != clean_wallet:
            raise AuthUnauthorizedError("Challenge was issued for a different wallet address.")
        if existing.consumed_at is not None:
            raise AuthUnauthorizedError("Authentication challenge has already been used.")
        raise AuthUnauthorizedError("Authentication challenge has expired.")

    # Commit consumption immediately so even a failed signature/wallet check cannot be replayed.
    await session.commit()

    if origin_hdr and consumed.origin != origin_hdr:
        raise AuthForbiddenError("Request origin does not match the authentication challenge.")

    if not verify_solana_signature(
        wallet_address=clean_wallet,
        message=consumed.message,
        signature_b58=signature,
    ):
        raise AuthUnauthorizedError("Invalid Solana Ed25519 signature.")

    if hmac.compare_digest(clean_wallet, admin_wallet):
        user = await reconcile_bootstrap_admin(
            session,
            admin_wallet_address=admin_wallet,
            now_utc=now,
        )
    else:
        user = await get_user_by_wallet(session, clean_wallet)
        if user is None:
            raise AuthForbiddenError("Wallet address is not authorised.")
        if not user.is_active:
            raise AuthForbiddenError("User account is deactivated.")

    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_session_token(raw_token, secret=secret)
    csrf_token = secrets.token_urlsafe(24)
    ttl_seconds = settings.smip_auth_session_ttl_hours * 3600
    expires_at = now + timedelta(seconds=ttl_seconds)

    sess_row = AdminAuthSession(
        user_id=user.id,
        token_hash=token_hash,
        csrf_token=csrf_token,
        wallet_address=user.wallet_address,
        issued_at=now,
        expires_at=expires_at,
    )
    session.add(sess_row)
    await session.flush()

    ctx = AuthenticatedUserContext(
        session_id=sess_row.id,
        user_id=user.id,
        wallet_address=user.wallet_address,
        role=user.role,  # type: ignore[arg-type]
        display_label=user.display_label,
        csrf_token=csrf_token,
        issued_at=now,
        expires_at=expires_at,
    )
    return ctx, raw_token, ttl_seconds


async def get_active_user_session(
    session: AsyncSession,
    *,
    request: Request,
    settings: DatabaseSettings,
    now_utc: datetime | None = None,
) -> AuthenticatedUserContext | None:
    """Resolve and validate session cookie against PostgreSQL `admin_auth_sessions` + `users`."""
    if not settings.admin_auth_configured:
        return None
    try:
        _, secret = _require_valid_admin_config(settings)
    except AuthConfigurationError:
        return None

    raw_token = extract_session_token_from_request(request)
    if not raw_token:
        return None

    token_hash = _hash_session_token(raw_token, secret=secret)
    now = now_utc or datetime.now(timezone.utc)

    row = (
        await session.execute(
            select(AdminAuthSession, User)
            .join(User, User.id == AdminAuthSession.user_id)
            .where(
                AdminAuthSession.token_hash == token_hash,
                AdminAuthSession.revoked_at.is_(None),
                AdminAuthSession.expires_at > now,
                User.is_active.is_(True),
            )
        )
    ).one_or_none()

    if row is None:
        return None
    sess_row, user_row = row

    return AuthenticatedUserContext(
        session_id=sess_row.id,
        user_id=user_row.id,
        wallet_address=user_row.wallet_address,
        role=user_row.role,  # type: ignore[arg-type]
        display_label=user_row.display_label,
        csrf_token=sess_row.csrf_token,
        issued_at=sess_row.issued_at,
        expires_at=sess_row.expires_at,
    )


async def get_active_admin_session(
    session: AsyncSession,
    *,
    request: Request,
    settings: DatabaseSettings,
    now_utc: datetime | None = None,
) -> AdminSessionContext | None:
    """Resolve and validate an active administrator session (live `users.role == 'admin'`)."""
    ctx = await get_active_user_session(
        session,
        request=request,
        settings=settings,
        now_utc=now_utc,
    )
    if ctx is None or ctx.role != "admin":
        return None
    return ctx


async def revoke_admin_session(
    session: AsyncSession,
    *,
    session_id: uuid.UUID,
    now_utc: datetime | None = None,
) -> None:
    now = now_utc or datetime.now(timezone.utc)
    await session.execute(
        update(AdminAuthSession)
        .where(AdminAuthSession.id == session_id, AdminAuthSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    await session.flush()
