"""PostgreSQL UNLOGGED distributed fixed-window rate limiting for SMIP (V2.7-C1).

Security & concurrency invariants:
- Uses atomic `INSERT ... ON CONFLICT (bucket_key, window_start) DO UPDATE` in
  `api_rate_limit_buckets` so concurrent requests and multiple Uvicorn workers share
  the exact same counters without Redis or external services.
- Never stores raw wallet addresses, IP addresses, session tokens, or signatures.
  Bucket keys are derived via keyed HMAC-SHA256 (`SMIP_AUTH_SESSION_SECRET`).
- Auth and authenticated mutation endpoints fail closed (HTTP 503) if the rate-limit
  store is unavailable. Public read-only GET endpoints use an explicit configurable
  failure policy (`fallback_memory` emergency limiter by default, or `fail_closed`).
- Honors `X-Forwarded-For` ONLY when `smip_auth_trust_proxy_headers=True`, validating
  parsed IP addresses and safely falling back to `request.client.host` on malformed input.
- Accepted operational limitation: an unclean PostgreSQL crash/restart resets UNLOGGED
  rate-limit buckets.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import logging
import math
import secrets
import threading
from typing import Literal

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.config import DatabaseSettings

logger = logging.getLogger(__name__)

RateLimitFailurePolicy = Literal["fail_closed", "fallback_memory"]

# Per-process random fallback key used ONLY for non-wallet public read buckets when
# SMIP_AUTH_SESSION_SECRET is unconfigured in local development.
_EPHEMERAL_PUBLIC_HMAC_KEY: bytes = secrets.token_bytes(32)

# Bounded in-process emergency fallback store for public GET when PostgreSQL is unavailable.
_FALLBACK_LOCK = threading.Lock()
_FALLBACK_BUCKETS: dict[tuple[str, int], int] = {}
_FALLBACK_MAX_KEYS = 4096


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    retry_after_seconds: int


class RateLimitExceededError(Exception):
    """Raised when a rate-limit bucket is exceeded."""

    def __init__(self, retry_after_seconds: int) -> None:
        self.retry_after_seconds = max(1, retry_after_seconds)
        super().__init__("Rate limit exceeded.")


class RateLimitStoreError(RuntimeError):
    """Raised when the PostgreSQL rate-limit store is unavailable under a fail-closed policy."""


def clear_fallback_memory_buckets() -> None:
    """Test helper to reset the in-process emergency fallback buckets."""
    with _FALLBACK_LOCK:
        _FALLBACK_BUCKETS.clear()


def _normalize_ip(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    # Strip optional IPv6 brackets or host:port on IPv4
    if cleaned.startswith("[") and "]" in cleaned:
        cleaned = cleaned[1 : cleaned.index("]")]
    elif cleaned.count(":") == 1 and "." in cleaned:
        cleaned = cleaned.split(":", 1)[0]
    try:
        return str(ipaddress.ip_address(cleaned))
    except ValueError:
        return None


def resolve_client_ip(request: Request, settings: DatabaseSettings) -> str:
    """Extract normalized client IP while respecting `smip_auth_trust_proxy_headers`.

    Never trusts arbitrary forwarded headers when proxy trust is disabled.
    Malformed forwarded values fall back safely to `request.client.host`.
    """
    direct_host = request.client.host if request.client is not None else None
    normalized_direct = _normalize_ip(direct_host)

    if settings.smip_auth_trust_proxy_headers:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            leftmost = xff.split(",", 1)[0].strip()
            normalized_xff = _normalize_ip(leftmost)
            if normalized_xff is not None:
                return normalized_xff

    if normalized_direct is not None:
        return normalized_direct
    return "unknown"


def _get_hmac_key(settings: DatabaseSettings, *, require_configured_secret: bool) -> bytes:
    secret_str = (
        settings.smip_auth_session_secret.get_secret_value().strip()
        if settings.smip_auth_session_secret is not None
        else ""
    )
    if len(secret_str) >= 32:
        return secret_str.encode("utf-8")
    if require_configured_secret:
        raise RateLimitStoreError("Rate-limit hashing secret is not configured.")
    return _EPHEMERAL_PUBLIC_HMAC_KEY


def derive_bucket_key(
    *,
    scope: str,
    identity: str,
    settings: DatabaseSettings,
    require_configured_secret: bool = False,
) -> str:
    """Derive a privacy-preserving, offline-enumeration-resistant HMAC bucket key."""
    key_bytes = _get_hmac_key(
        settings, require_configured_secret=require_configured_secret
    )
    digest = hmac.new(
        key_bytes,
        f"smip-rl-v1:{scope}:{identity}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:32]
    return f"{scope}:{digest}"


def compute_fixed_window(
    now_utc: datetime,
    *,
    window_seconds: int = 60,
) -> tuple[datetime, datetime, int]:
    """Return `(window_start, window_expires_at, retry_after_seconds)` for UTC fixed window."""
    epoch_sec = int(now_utc.timestamp())
    window_start_sec = (epoch_sec // window_seconds) * window_seconds
    window_start = datetime.fromtimestamp(window_start_sec, tz=timezone.utc)
    window_expires_at = window_start + timedelta(seconds=window_seconds)
    remaining = (window_expires_at - now_utc).total_seconds()
    retry_after = max(1, min(window_seconds, math.ceil(remaining)))
    return window_start, window_expires_at, retry_after


def _consume_fallback_memory_bucket(
    *,
    bucket_key: str,
    window_start_epoch: int,
    limit: int,
    retry_after_seconds: int,
) -> RateLimitDecision:
    with _FALLBACK_LOCK:
        if len(_FALLBACK_BUCKETS) >= _FALLBACK_MAX_KEYS:
            # Prune older windows before inserting
            stale_keys = [k for k in _FALLBACK_BUCKETS if k[1] < window_start_epoch]
            for k in stale_keys:
                _FALLBACK_BUCKETS.pop(k, None)
            if len(_FALLBACK_BUCKETS) >= _FALLBACK_MAX_KEYS:
                _FALLBACK_BUCKETS.clear()

        map_key = (bucket_key, window_start_epoch)
        next_count = _FALLBACK_BUCKETS.get(map_key, 0) + 1
        _FALLBACK_BUCKETS[map_key] = next_count
        if not (next_count <= limit):
            logger.warning(
                "rate_limit_rejected scope=%s retry_after_s=%d fallback=true",
                bucket_key.split(":", 2)[0] + ":" + bucket_key.split(":", 2)[1]
                if bucket_key.count(":") >= 2
                else "unknown",
                retry_after_seconds,
            )
        return RateLimitDecision(
            allowed=(next_count <= limit),
            retry_after_seconds=retry_after_seconds,
        )


async def consume_rate_limit_bucket(
    session_factory: async_sessionmaker[AsyncSession] | None,
    *,
    scope: str,
    identity: str,
    limit: int,
    settings: DatabaseSettings,
    window_seconds: int | None = None,
    require_configured_secret: bool = False,
    failure_policy: RateLimitFailurePolicy = "fail_closed",
    now_utc: datetime | None = None,
) -> RateLimitDecision:
    """Atomically increment and evaluate a PostgreSQL fixed-window rate-limit bucket."""
    if not settings.smip_rate_limit_enabled:
        return RateLimitDecision(allowed=True, retry_after_seconds=0)

    win_sec = window_seconds or settings.smip_rate_limit_window_seconds
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    window_start, window_expires_at, retry_after = compute_fixed_window(
        now, window_seconds=win_sec
    )
    bucket_key = derive_bucket_key(
        scope=scope,
        identity=identity,
        settings=settings,
        require_configured_secret=require_configured_secret,
    )

    if session_factory is None:
        if failure_policy == "fallback_memory":
            logger.warning(
                "Rate-limit session factory unavailable for scope=%s; using emergency memory limiter.",
                scope,
            )
            return _consume_fallback_memory_bucket(
                bucket_key=bucket_key,
                window_start_epoch=int(window_start.timestamp()),
                limit=limit,
                retry_after_seconds=retry_after,
            )
        raise RateLimitStoreError("Rate-limit database session factory unavailable.")

    try:
        async with session_factory() as rl_session:
            count = int(
                (
                    await rl_session.execute(
                        text(
                            """
                            INSERT INTO api_rate_limit_buckets (
                                bucket_key,
                                window_start,
                                window_expires_at,
                                request_count,
                                updated_at
                            )
                            VALUES (
                                :bucket_key,
                                :window_start,
                                :window_expires_at,
                                1,
                                :now_utc
                            )
                            ON CONFLICT (bucket_key, window_start)
                            DO UPDATE SET
                                request_count = api_rate_limit_buckets.request_count + 1,
                                updated_at = EXCLUDED.updated_at
                            RETURNING request_count
                            """
                        ),
                        {
                            "bucket_key": bucket_key,
                            "window_start": window_start,
                            "window_expires_at": window_expires_at,
                            "now_utc": now,
                        },
                    )
                ).scalar_one()
            )
            await rl_session.commit()
        allowed = count <= limit
        if not allowed:
            logger.warning(
                "rate_limit_rejected scope=%s retry_after_s=%d fallback=false",
                scope,
                retry_after,
            )
        return RateLimitDecision(allowed=allowed, retry_after_seconds=retry_after)
    except Exception as exc:
        if failure_policy == "fallback_memory":
            logger.warning(
                "PostgreSQL rate-limit store error for scope=%s (%s); activating emergency memory limiter.",
                scope,
                type(exc).__name__,
            )
            return _consume_fallback_memory_bucket(
                bucket_key=bucket_key,
                window_start_epoch=int(window_start.timestamp()),
                limit=limit,
                retry_after_seconds=retry_after,
            )
        logger.error(
            "PostgreSQL rate-limit store unavailable for sensitive scope=%s (%s); failing closed.",
            scope,
            type(exc).__name__,
        )
        raise RateLimitStoreError("Rate-limit store unavailable.") from exc


def build_rate_limit_429_response(retry_after_seconds: int) -> JSONResponse:
    """Return a generic HTTP 429 response with Retry-After and no internal details."""
    return JSONResponse(
        status_code=429,
        content={"detail": "Rate limit exceeded. Please retry later."},
        headers={
            "Retry-After": str(max(1, retry_after_seconds)),
            "Cache-Control": "no-store",
        },
    )


def build_rate_limit_503_response() -> JSONResponse:
    """Return a generic HTTP 503 response when a fail-closed rate-limit store is unavailable."""
    return JSONResponse(
        status_code=503,
        content={"detail": "Service temporarily unavailable. Please retry later."},
        headers={"Cache-Control": "no-store"},
    )
