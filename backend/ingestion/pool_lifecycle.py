"""V2.1 pool lifecycle foundation: structural validation, bounded probation, eligibility, and retry/backoff fairness.

Design invariants:
- Transient provider failures increment `consecutive_failures`, advance `last_attempted_at`,
  and set an exponential `next_retry_after` backoff so failing pools temporarily yield
  monitoring capacity to other pools without ever being marked `inactive` or `excluded`.
- Failed attempts NEVER update `last_observed_at`.
- Missing metrics do not prove a pool is ineligible or inactive.
- Genuine inactivity is determined ONLY by confirmed, successful observations remaining
  below activity/liquidity floors across `inactivity_grace_hours`.
- Successful observations reset failure and backoff state (`consecutive_failures = 0`,
  `next_retry_after = None`, `last_failure_at = None`, `last_failure_reason = None`).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal
import uuid
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import DatabaseSettings
from backend.ingestion.runner import sanitize_text
from backend.ingestion.timestamps import require_utc_datetime
from backend.models.registry import Pool

PoolMonitoringStatus = Literal[
    "discovered", "probation", "eligible", "monitored", "inactive", "excluded"
]

SELECTABLE_MONITORING_STATUSES: frozenset[str] = frozenset(
    {"probation", "eligible", "monitored"}
)

_BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_BASE58_INDEX: dict[str, int] = {ch: idx for idx, ch in enumerate(_BASE58_ALPHABET)}
SOLANA_PUBKEY_BYTE_LENGTH: int = 32


@dataclass(frozen=True, slots=True)
class PoolLifecyclePolicy:
    """Configurable bounds for pool probation, eligibility, inactivity, and retry backoff."""

    max_probation_pools: int = 100
    probation_min_observations: int = 4
    probation_min_span_minutes: int = 120
    probation_max_hours: int = 48
    min_liquidity_usd: Decimal = Decimal("10000")
    min_volume_24h_usd: Decimal = Decimal("5000")
    min_txns_24h: int = 10
    inactivity_grace_hours: int = 72
    retry_base_backoff_minutes: int = 15
    retry_max_backoff_minutes: int = 360
    excluded_dex_slugs: frozenset[str] = frozenset()

    @classmethod
    def from_settings(cls, settings: DatabaseSettings) -> "PoolLifecyclePolicy":
        return cls(
            max_probation_pools=settings.pool_probation_max_pools,
            probation_min_observations=settings.pool_probation_min_observations,
            probation_min_span_minutes=settings.pool_probation_min_span_minutes,
            probation_max_hours=settings.pool_probation_max_hours,
            min_liquidity_usd=settings.pool_eligibility_min_liquidity_usd,
            min_volume_24h_usd=settings.pool_eligibility_min_volume_24h_usd,
            min_txns_24h=settings.pool_eligibility_min_txns_24h,
            inactivity_grace_hours=settings.pool_inactivity_grace_hours,
            retry_base_backoff_minutes=settings.pool_retry_base_backoff_minutes,
            retry_max_backoff_minutes=settings.pool_retry_max_backoff_minutes,
            excluded_dex_slugs=frozenset(
                slug.strip().lower()
                for slug in settings.pool_excluded_dex_slugs
                if slug and slug.strip()
            ),
        )


@dataclass(frozen=True, slots=True)
class PoolDiscoveryConfig:
    """Bounded discovery sweep configuration."""

    sources: tuple[str, ...] = ("trending_pools", "new_pools")
    max_pages: int = 2
    max_results: int = 100

    @classmethod
    def from_settings(cls, settings: DatabaseSettings) -> "PoolDiscoveryConfig":
        return cls(
            sources=tuple(settings.pool_discovery_sources),
            max_pages=settings.pool_discovery_max_pages,
            max_results=settings.pool_discovery_max_results,
        )


def decode_base58(value: str) -> bytes | None:
    """Decode a Base58 string preserving leading '1' zero bytes; return None on invalid characters."""
    if not value:
        return None
    num = 0
    for ch in value:
        digit = _BASE58_INDEX.get(ch)
        if digit is None:
            return None
        num = num * 58 + digit

    leading_zeros = 0
    for ch in value:
        if ch == "1":
            leading_zeros += 1
        else:
            break

    raw = b"" if num == 0 else num.to_bytes((num.bit_length() + 7) // 8, "big")
    return (b"\x00" * leading_zeros) + raw


def is_valid_solana_address(address: str | None) -> bool:
    """Validate that a string decodes as valid Base58 to an exact 32-byte Solana public key."""
    if not address or not isinstance(address, str):
        return False
    cleaned = address.strip()
    if len(cleaned) < 32 or len(cleaned) > 44:
        return False
    decoded = decode_base58(cleaned)
    return decoded is not None and len(decoded) == SOLANA_PUBKEY_BYTE_LENGTH


def validate_pool_structure(
    *,
    pool_address: str | None,
    base_mint: str | None,
    quote_mint: str | None,
    dex_slug: str | None,
    policy: PoolLifecyclePolicy,
) -> tuple[bool, str | None]:
    """Validate structural eligibility requirements for a discovered Solana pool."""
    if not is_valid_solana_address(pool_address):
        return False, "invalid_pool_address"
    if not is_valid_solana_address(base_mint) or not is_valid_solana_address(quote_mint):
        return False, "invalid_token_mint"
    if base_mint == quote_mint:
        return False, "identical_base_quote_mint"
    if dex_slug and dex_slug.strip().lower() in policy.excluded_dex_slugs:
        return False, "unsupported_dex"
    return True, None


def evaluate_eligibility_metrics(
    *,
    base_price_usd: Decimal | None,
    liquidity_usd: Decimal | None,
    volume_24h_usd: Decimal | None,
    buys_24h: int | None,
    sells_24h: int | None,
    policy: PoolLifecyclePolicy,
) -> tuple[bool, bool, str | None]:
    """Evaluate quantitative eligibility criteria from a successful pool snapshot.

    Returns `(meets_criteria, has_complete_metrics, reason)`:
    - Missing required fields (`base_price_usd` or `liquidity_usd`) return
      `(False, False, 'missing_required_metrics')` so callers never mistake missing
      provider data for confirmed inactivity or permanent ineligibility.
    - Activity check passes when EITHER `volume_24h_usd >= min_volume_24h_usd` OR
      `(buys_24h + sells_24h) >= min_txns_24h`.
    """
    if base_price_usd is None or liquidity_usd is None:
        return False, False, "missing_required_metrics"

    if base_price_usd <= Decimal("0"):
        return False, True, "non_positive_price"

    if liquidity_usd < policy.min_liquidity_usd:
        return False, True, "below_min_liquidity"

    txns_24h: int | None = None
    if buys_24h is not None or sells_24h is not None:
        txns_24h = (buys_24h or 0) + (sells_24h or 0)

    if volume_24h_usd is None and txns_24h is None:
        return False, False, "missing_activity_metrics"

    volume_ok = volume_24h_usd is not None and volume_24h_usd >= policy.min_volume_24h_usd
    txns_ok = txns_24h is not None and txns_24h >= policy.min_txns_24h
    if not (volume_ok or txns_ok):
        return False, True, "insufficient_activity"

    return True, True, None


def compute_retry_backoff(
    consecutive_failures: int,
    policy: PoolLifecyclePolicy,
) -> timedelta:
    """Compute bounded exponential retry backoff for repeated transient provider failures."""
    failures = max(1, consecutive_failures)
    exponent = min(failures - 1, 10)
    minutes = min(policy.retry_base_backoff_minutes * (2**exponent), policy.retry_max_backoff_minutes)
    return timedelta(minutes=minutes)


def is_pool_selectable_for_attempt(pool: Pool, *, now_utc: datetime) -> bool:
    """Return True if a pool is in an active lifecycle state and not in retry backoff."""
    now = require_utc_datetime(now_utc, field_name="now_utc")
    if pool.monitoring_status not in SELECTABLE_MONITORING_STATUSES:
        return False
    if pool.next_retry_after is not None and pool.next_retry_after > now:
        return False
    return True


def build_selectable_pools_query(
    *,
    now_utc: datetime,
    statuses: tuple[str, ...] = ("monitored", "eligible", "probation"),
    tier: int | None = None,
    limit: int = 30,
):
    """Build a fairness-ordered SQLAlchemy query that yields capacity around backed-off pools.

    Pools whose `next_retry_after > now_utc` are excluded until their backoff expires.
    Eligible pools are ordered by `last_attempted_at ASC NULLS FIRST`, then
    `last_observed_at ASC NULLS FIRST`, so neither large pools nor repeatedly failing
    pools can starve other pools.
    """
    now = require_utc_datetime(now_utc, field_name="now_utc")
    stmt = select(Pool).where(
        Pool.monitoring_status.in_(statuses),
        or_(Pool.next_retry_after.is_(None), Pool.next_retry_after <= now),
    )
    if tier is not None:
        stmt = stmt.where(Pool.monitoring_tier == tier)
    return stmt.order_by(
        Pool.last_attempted_at.asc().nullsfirst(),
        Pool.last_observed_at.asc().nullsfirst(),
        Pool.id.asc(),
    ).limit(limit)


async def evict_expired_probation_pools(
    session: AsyncSession,
    *,
    now_utc: datetime,
) -> int:
    """Transition expired probation pools to `excluded` to free bounded probation capacity."""
    now = require_utc_datetime(now_utc, field_name="now_utc")
    stmt = (
        update(Pool)
        .where(
            Pool.monitoring_status == "probation",
            Pool.probation_expires_at.is_not(None),
            Pool.probation_expires_at <= now,
        )
        .values(
            monitoring_status="excluded",
            monitoring_tier=None,
            exclusion_reason="probation_expired_below_threshold",
            updated_at=now,
        )
    )
    result = await session.execute(stmt)
    return int(result.rowcount or 0)


async def count_active_probation_pools(session: AsyncSession) -> int:
    """Count pools currently occupying bounded probation slots."""
    return int(
        (
            await session.execute(
                select(func.count()).select_from(Pool).where(Pool.monitoring_status == "probation")
            )
        ).scalar_one()
    )


def apply_probation_entry(
    pool: Pool,
    *,
    now_utc: datetime,
    observed_at: datetime | None,
    policy: PoolLifecyclePolicy,
) -> None:
    """Place a structurally valid pool into bounded Tier 3 probation."""
    now = require_utc_datetime(now_utc, field_name="now_utc")
    pool.monitoring_status = "probation"
    pool.monitoring_tier = 3
    pool.exclusion_reason = None
    pool.probation_started_at = now
    pool.probation_expires_at = now + timedelta(hours=policy.probation_max_hours)
    pool.probation_observation_count = 1 if observed_at is not None else 0
    pool.low_activity_since = None
    pool.consecutive_failures = 0
    pool.last_failure_at = None
    pool.last_failure_reason = None
    pool.next_retry_after = None
    if observed_at is not None:
        obs = require_utc_datetime(observed_at, field_name="observed_at")
        if pool.last_observed_at is None or obs > pool.last_observed_at:
            pool.last_observed_at = obs
        pool.last_attempted_at = now


def reactivate_inactive_pool(
    pool: Pool,
    *,
    observed_at: datetime,
    attempted_at: datetime,
    base_price_usd: Decimal | None,
    liquidity_usd: Decimal | None,
    volume_24h_usd: Decimal | None,
    buys_24h: int | None,
    sells_24h: int | None,
    policy: PoolLifecyclePolicy,
) -> bool:
    """Explicitly reactivate an `inactive` pool into Tier 3 probation on a newer, qualifying observation.

    Returns True if reactivated, False if the pool stays `inactive`.
    """
    if pool.monitoring_status != "inactive":
        return False
    obs = require_utc_datetime(observed_at, field_name="observed_at")
    att = require_utc_datetime(attempted_at, field_name="attempted_at")
    if pool.last_observed_at is not None and obs <= pool.last_observed_at:
        return False

    meets_criteria, has_complete_metrics, _ = evaluate_eligibility_metrics(
        base_price_usd=base_price_usd,
        liquidity_usd=liquidity_usd,
        volume_24h_usd=volume_24h_usd,
        buys_24h=buys_24h,
        sells_24h=sells_24h,
        policy=policy,
    )
    if not (meets_criteria and has_complete_metrics):
        return False

    apply_probation_entry(pool, now_utc=att, observed_at=obs, policy=policy)
    return True


def evaluate_pool_after_successful_observation(
    pool: Pool,
    *,
    observed_at: datetime,
    attempted_at: datetime,
    base_price_usd: Decimal | None,
    liquidity_usd: Decimal | None,
    volume_24h_usd: Decimal | None,
    buys_24h: int | None,
    sells_24h: int | None,
    policy: PoolLifecyclePolicy,
) -> str:
    """Update pool lifecycle state in-place after a confirmed successful observation.

    - Always resets failure & retry backoff state.
    - Advances `last_observed_at` monotonically and updates `last_attempted_at`.
    - For `probation` pools: accumulates distinct observations, promotes to `eligible`
      (Tier 2) once minimum count + span + eligibility criteria are satisfied, or
      excludes if `probation_expires_at` has elapsed without meeting criteria.
    - For `eligible` / `monitored` pools: tracks genuine low activity across
      `inactivity_grace_hours` ONLY when metrics are complete (never on missing data).

    Returns a short transition label describing the outcome.
    """
    obs = require_utc_datetime(observed_at, field_name="observed_at")
    att = require_utc_datetime(attempted_at, field_name="attempted_at")

    is_newer_observation = pool.last_observed_at is None or obs > pool.last_observed_at

    # Always reset transient failure/backoff state on successful observation.
    pool.last_attempted_at = att
    if is_newer_observation:
        pool.last_observed_at = obs
    pool.consecutive_failures = 0
    pool.last_failure_at = None
    pool.last_failure_reason = None
    pool.next_retry_after = None

    meets_criteria, has_complete_metrics, _ = evaluate_eligibility_metrics(
        base_price_usd=base_price_usd,
        liquidity_usd=liquidity_usd,
        volume_24h_usd=volume_24h_usd,
        buys_24h=buys_24h,
        sells_24h=sells_24h,
        policy=policy,
    )

    if pool.monitoring_status == "probation":
        if is_newer_observation or pool.probation_observation_count == 0:
            pool.probation_observation_count += 1

        started_at = pool.probation_started_at or obs
        span_ok = (obs - started_at) >= timedelta(minutes=policy.probation_min_span_minutes)
        count_ok = pool.probation_observation_count >= policy.probation_min_observations

        if count_ok and span_ok and meets_criteria:
            pool.monitoring_status = "eligible"
            pool.monitoring_tier = 2
            pool.exclusion_reason = None
            pool.low_activity_since = None
            return "promoted_to_eligible"

        if pool.probation_expires_at is not None and att >= pool.probation_expires_at:
            pool.monitoring_status = "excluded"
            pool.monitoring_tier = None
            pool.exclusion_reason = "probation_expired_below_threshold"
            return "probation_expired"

        return "probation_accumulating"

    if pool.monitoring_status in ("eligible", "monitored"):
        if not has_complete_metrics:
            # Missing data is never treated as proof of inactivity.
            return "observed_incomplete_metrics"

        if meets_criteria:
            pool.low_activity_since = None
            return "observed_healthy"

        if pool.low_activity_since is None:
            pool.low_activity_since = obs
            return "low_activity_started"

        if (obs - pool.low_activity_since) >= timedelta(hours=policy.inactivity_grace_hours):
            pool.monitoring_status = "inactive"
            pool.monitoring_tier = None
            return "marked_inactive"

        return "low_activity_grace_period"

    return "observed"


async def record_pool_observation_failure(
    session: AsyncSession,
    *,
    pool_id: uuid.UUID,
    attempted_at: datetime,
    failure_reason: str,
    policy: PoolLifecyclePolicy,
) -> Pool:
    """Record a transient provider/ingestion failure for a pool with exponential retry backoff.

    Guarantees:
    - Updates `last_attempted_at`, `consecutive_failures`, `last_failure_at`,
      `last_failure_reason`, and `next_retry_after`.
    - Does NOT modify `last_observed_at`.
    - Does NOT transition `monitoring_status` to `inactive` or `excluded`.
    """
    att = require_utc_datetime(attempted_at, field_name="attempted_at")
    pool = (await session.execute(select(Pool).where(Pool.id == pool_id))).scalar_one()

    pool.last_attempted_at = att
    pool.consecutive_failures += 1
    pool.last_failure_at = att
    pool.last_failure_reason = sanitize_text(failure_reason)
    pool.next_retry_after = att + compute_retry_backoff(pool.consecutive_failures, policy)
    pool.updated_at = att
    await session.flush()
    return pool


async def record_pool_observation_success(
    session: AsyncSession,
    *,
    pool_id: uuid.UUID,
    observed_at: datetime,
    attempted_at: datetime,
    base_price_usd: Decimal | None,
    liquidity_usd: Decimal | None,
    volume_24h_usd: Decimal | None,
    buys_24h: int | None,
    sells_24h: int | None,
    policy: PoolLifecyclePolicy,
) -> tuple[Pool, str]:
    """Persist lifecycle updates after a successful pool snapshot observation."""
    pool = (await session.execute(select(Pool).where(Pool.id == pool_id))).scalar_one()
    outcome = evaluate_pool_after_successful_observation(
        pool,
        observed_at=observed_at,
        attempted_at=attempted_at,
        base_price_usd=base_price_usd,
        liquidity_usd=liquidity_usd,
        volume_24h_usd=volume_24h_usd,
        buys_24h=buys_24h,
        sells_24h=sells_24h,
        policy=policy,
    )
    pool.updated_at = require_utc_datetime(attempted_at, field_name="attempted_at")
    await session.flush()
    return pool, outcome
