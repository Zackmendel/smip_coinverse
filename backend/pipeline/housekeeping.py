"""Bounded, repeatable auth & operational housekeeping for SMIP (V2.7-C2).

Prunes strictly three operational tables using `smip_app`'s existing least-privilege DELETE grants:
1. `admin_auth_challenges`: expired > 24h ago OR consumed > 24h ago.
2. `admin_auth_sessions`: revoked > 7d ago OR expired > 7d ago (never active sessions).
3. `api_rate_limit_buckets`: `window_expires_at < now_utc` (uses `ix_api_rate_limit_buckets_expires`).

Never touches `users`, `report_evidence`, `report_approvals`, `market_sentiment_snapshots`,
`onchain_activity_snapshots`, `user_alert_deliveries`, or `user_alert_acknowledgements`.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import time
from typing import Literal

from sqlalchemy import desc, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.ingestion.runner import sanitize_text
from backend.ingestion.timestamps import require_utc_datetime
from backend.models.provenance import PipelineRun

DEFAULT_HOUSEKEEPING_CADENCE = timedelta(hours=6)
DEFAULT_HOUSEKEEPING_BATCH_SIZE = 1000
DEFAULT_CHALLENGE_RETENTION = timedelta(hours=24)
DEFAULT_SESSION_RETENTION = timedelta(days=7)

HousekeepingStatus = Literal["completed", "partial", "skipped_not_due", "failed"]


@dataclass(frozen=True, slots=True)
class HousekeepingStageSummary:
    status: HousekeepingStatus
    ran_at: datetime | None = None
    challenges_deleted: int = 0
    sessions_deleted: int = 0
    rate_limit_buckets_deleted: int = 0
    batch_size: int = DEFAULT_HOUSEKEEPING_BATCH_SIZE
    has_more: bool = False
    duration_ms: int = 0
    errors: tuple[str, ...] = ()

    def to_metadata_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "ran_at": self.ran_at.isoformat() if self.ran_at is not None else None,
            "challenges_deleted": self.challenges_deleted,
            "sessions_deleted": self.sessions_deleted,
            "rate_limit_buckets_deleted": self.rate_limit_buckets_deleted,
            "batch_size": self.batch_size,
            "has_more": self.has_more,
            "duration_ms": self.duration_ms,
            "errors_count": len(self.errors),
            "errors": list(self.errors),
        }


async def prune_expired_auth_challenges(
    session: AsyncSession,
    *,
    now_utc: datetime,
    retention: timedelta = DEFAULT_CHALLENGE_RETENTION,
    batch_size: int = DEFAULT_HOUSEKEEPING_BATCH_SIZE,
) -> int:
    """Delete up to `batch_size` challenges expired or consumed beyond `retention` (24h)."""
    cutoff = require_utc_datetime(now_utc, field_name="now_utc") - retention
    bounded = max(1, batch_size)
    res = await session.execute(
        text(
            """
            DELETE FROM admin_auth_challenges
            WHERE id IN (
                SELECT id
                FROM admin_auth_challenges
                WHERE expires_at < :cutoff
                   OR (consumed_at IS NOT NULL AND consumed_at < :cutoff)
                ORDER BY expires_at ASC, id ASC
                LIMIT :batch_size
            )
            """
        ),
        {"cutoff": cutoff, "batch_size": bounded},
    )
    return int(res.rowcount or 0)


async def prune_expired_auth_sessions(
    session: AsyncSession,
    *,
    now_utc: datetime,
    retention: timedelta = DEFAULT_SESSION_RETENTION,
    batch_size: int = DEFAULT_HOUSEKEEPING_BATCH_SIZE,
) -> int:
    """Delete up to `batch_size` revoked or expired sessions older than `retention` (7d)."""
    cutoff = require_utc_datetime(now_utc, field_name="now_utc") - retention
    bounded = max(1, batch_size)
    res = await session.execute(
        text(
            """
            DELETE FROM admin_auth_sessions
            WHERE id IN (
                SELECT id
                FROM admin_auth_sessions
                WHERE expires_at < :cutoff
                   OR (revoked_at IS NOT NULL AND revoked_at < :cutoff)
                ORDER BY expires_at ASC, id ASC
                LIMIT :batch_size
            )
            """
        ),
        {"cutoff": cutoff, "batch_size": bounded},
    )
    return int(res.rowcount or 0)


async def prune_expired_rate_limit_buckets(
    session: AsyncSession,
    *,
    now_utc: datetime,
    batch_size: int = DEFAULT_HOUSEKEEPING_BATCH_SIZE,
) -> int:
    """Delete up to `batch_size` expired `api_rate_limit_buckets` windows using the expiration index."""
    now_checked = require_utc_datetime(now_utc, field_name="now_utc")
    bounded = max(1, batch_size)
    res = await session.execute(
        text(
            """
            DELETE FROM api_rate_limit_buckets
            WHERE (bucket_key, window_start) IN (
                SELECT bucket_key, window_start
                FROM api_rate_limit_buckets
                WHERE window_expires_at < :now_utc
                ORDER BY window_expires_at ASC
                LIMIT :batch_size
            )
            """
        ),
        {"now_utc": now_checked, "batch_size": bounded},
    )
    return int(res.rowcount or 0)


async def is_housekeeping_due(
    session: AsyncSession,
    *,
    now_utc: datetime,
    cadence: timedelta = DEFAULT_HOUSEKEEPING_CADENCE,
) -> bool:
    """Return True if housekeeping has not completed cleanly within `cadence` (6h).

    Failed runs (`status='failed'`) and incomplete batches (`status='partial'` / `has_more=True`)
    do NOT suppress the next cycle, guaranteeing automatic retry and backlog draining.
    """
    cutoff = require_utc_datetime(now_utc, field_name="now_utc") - cadence
    recent_runs = (
        await session.execute(
            select(PipelineRun.metadata_json)
            .where(
                PipelineRun.started_at >= cutoff,
                PipelineRun.metadata_json.has_key("v2_7_housekeeping"),  # type: ignore[attr-defined]
            )
            .order_by(desc(PipelineRun.started_at))
            .limit(20)
        )
    ).scalars().all()

    for meta in recent_runs:
        if not isinstance(meta, dict):
            continue
        hk = meta.get("v2_7_housekeeping")
        if not isinstance(hk, dict):
            continue
        if hk.get("status") == "completed" and not hk.get("has_more", False):
            ran_at_raw = hk.get("ran_at")
            if isinstance(ran_at_raw, str):
                try:
                    ran_at_dt = datetime.fromisoformat(ran_at_raw.replace("Z", "+00:00"))
                    if ran_at_dt >= cutoff:
                        return False
                except ValueError:
                    continue
            else:
                return False
    return True


async def run_housekeeping_stage(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    as_of: datetime,
    cadence: timedelta = DEFAULT_HOUSEKEEPING_CADENCE,
    batch_size: int = DEFAULT_HOUSEKEEPING_BATCH_SIZE,
    challenge_retention: timedelta = DEFAULT_CHALLENGE_RETENTION,
    session_retention: timedelta = DEFAULT_SESSION_RETENTION,
    force: bool = False,
) -> HousekeepingStageSummary:
    """Execute bounded 6-hour housekeeping in short isolated transactions."""
    now_utc = require_utc_datetime(as_of, field_name="as_of")
    t_start = time.monotonic()

    try:
        if not force:
            async with session_factory() as check_session:
                due = await is_housekeeping_due(
                    check_session, now_utc=now_utc, cadence=cadence
                )
            if not due:
                return HousekeepingStageSummary(
                    status="skipped_not_due",
                    batch_size=batch_size,
                    duration_ms=int((time.monotonic() - t_start) * 1000),
                )

        challenges_deleted = 0
        sessions_deleted = 0
        buckets_deleted = 0
        errors: list[str] = []

        # Each table runs in its own short bounded transaction to minimize lock duration.
        try:
            async with session_factory() as s1:
                challenges_deleted = await prune_expired_auth_challenges(
                    s1,
                    now_utc=now_utc,
                    retention=challenge_retention,
                    batch_size=batch_size,
                )
                await s1.commit()
        except Exception as exc:
            errors.append(sanitize_text(f"challenges: {type(exc).__name__}: {exc}"))

        try:
            async with session_factory() as s2:
                sessions_deleted = await prune_expired_auth_sessions(
                    s2,
                    now_utc=now_utc,
                    retention=session_retention,
                    batch_size=batch_size,
                )
                await s2.commit()
        except Exception as exc:
            errors.append(sanitize_text(f"sessions: {type(exc).__name__}: {exc}"))

        try:
            async with session_factory() as s3:
                buckets_deleted = await prune_expired_rate_limit_buckets(
                    s3,
                    now_utc=now_utc,
                    batch_size=batch_size,
                )
                await s3.commit()
        except Exception as exc:
            errors.append(sanitize_text(f"rate_limit_buckets: {type(exc).__name__}: {exc}"))

        duration_ms = int((time.monotonic() - t_start) * 1000)
        has_more = (
            challenges_deleted >= batch_size
            or sessions_deleted >= batch_size
            or buckets_deleted >= batch_size
        )

        if errors:
            status: HousekeepingStatus = "failed"
        elif has_more:
            status = "partial"
        else:
            status = "completed"

        return HousekeepingStageSummary(
            status=status,
            ran_at=now_utc,
            challenges_deleted=challenges_deleted,
            sessions_deleted=sessions_deleted,
            rate_limit_buckets_deleted=buckets_deleted,
            batch_size=batch_size,
            has_more=has_more,
            duration_ms=duration_ms,
            errors=tuple(errors),
        )
    except Exception as exc:
        return HousekeepingStageSummary(
            status="failed",
            ran_at=now_utc,
            batch_size=batch_size,
            duration_ms=int((time.monotonic() - t_start) * 1000),
            errors=(sanitize_text(f"housekeeping: {type(exc).__name__}: {exc}"),),
        )
