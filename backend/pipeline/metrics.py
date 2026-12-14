"""60-minute V2.5 sentiment and on-chain activity snapshot pipeline stage.

Integrates with the existing 15-minute `run_pipeline_once()` orchestrator under the
same PostgreSQL advisory lock, without altering `DEFAULT_PIPELINE_SCHEDULE` or
adding any external scheduler/queue infrastructure.

Isolation guarantees:
- Each of `sentiment`, `onchain_dex_aggregate`, and `onchain_network` evaluates its
  own 60-minute due cadence from persisted immutable snapshots.
- A Solana RPC failure in `onchain_network` is strictly isolated and never blocks
  `onchain_dex_aggregate` or `sentiment`.
- `insufficient_data` and partial coverage are persisted normally and never treated
  as pipeline failures.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.ingestion.runner import sanitize_text
from backend.ingestion.timestamps import require_utc_datetime
from backend.intelligence.onchain_activity import (
    DEX_SOURCE_PROVIDER,
    NETWORK_SOURCE_PROVIDER,
    compute_and_persist_dex_aggregate,
    compute_and_persist_network_telemetry,
)
from backend.intelligence.sentiment import compute_and_persist_market_sentiment
from backend.models.metrics import DEFAULT_SENTIMENT_METHODOLOGY_VERSION
from backend.repositories.metrics import (
    get_latest_market_sentiment_snapshot,
    get_latest_onchain_activity_snapshot,
)

METRICS_SNAPSHOT_INTERVAL = timedelta(minutes=60)


@dataclass(frozen=True, slots=True)
class MetricsStageSummary:
    sentiment_due: bool = False
    sentiment_created: bool = False
    sentiment_snapshot_id: int | None = None
    sentiment_status: str | None = None
    dex_aggregate_due: bool = False
    dex_aggregate_created: bool = False
    dex_aggregate_snapshot_id: int | None = None
    network_due: bool = False
    network_created: bool = False
    network_snapshot_id: int | None = None
    network_skipped_reason: str | None = None
    errors: tuple[str, ...] = ()


def is_snapshot_due(
    *,
    now: datetime,
    latest_computed_at: datetime | None,
    interval: timedelta = METRICS_SNAPSHOT_INTERVAL,
) -> bool:
    """Return True if no prior snapshot exists or `now - latest_computed_at >= interval`."""
    now_utc = require_utc_datetime(now, field_name="now")
    if latest_computed_at is None:
        return True
    latest_utc = require_utc_datetime(latest_computed_at, field_name="latest_computed_at")
    return (now_utc - latest_utc) >= interval


async def run_v2_5_metrics_stage(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    as_of: datetime,
    rpc_provider: Any = None,
    current_cycle_detection_succeeded: bool = False,
    interval: timedelta = METRICS_SNAPSHOT_INTERVAL,
) -> MetricsStageSummary:
    """Evaluate 60-minute due cadence and persist V2.5 sentiment & on-chain snapshots."""
    as_of_utc = require_utc_datetime(as_of, field_name="as_of")
    errors: list[str] = []

    # 1. Check latest computed timestamps in one read-only session.
    async with session_factory() as session:
        latest_sentiment = await get_latest_market_sentiment_snapshot(
            session, methodology_version=DEFAULT_SENTIMENT_METHODOLOGY_VERSION
        )
        latest_dex = await get_latest_onchain_activity_snapshot(
            session, activity_scope="dex_aggregate", source_provider=DEX_SOURCE_PROVIDER
        )
        latest_network = await get_latest_onchain_activity_snapshot(
            session, activity_scope="network", source_provider=NETWORK_SOURCE_PROVIDER
        )

    sentiment_due = is_snapshot_due(
        now=as_of_utc,
        latest_computed_at=latest_sentiment.computed_at if latest_sentiment else None,
        interval=interval,
    )
    dex_due = is_snapshot_due(
        now=as_of_utc,
        latest_computed_at=latest_dex.computed_at if latest_dex else None,
        interval=interval,
    )
    network_due = is_snapshot_due(
        now=as_of_utc,
        latest_computed_at=latest_network.computed_at if latest_network else None,
        interval=interval,
    )

    sentiment_created = False
    sentiment_id: int | None = None
    sentiment_status: str | None = None

    dex_created = False
    dex_id: int | None = None

    network_created = False
    network_id: int | None = None
    network_skipped_reason: str | None = None

    # 2. Compute & persist Market Sentiment (isolated transaction).
    if sentiment_due:
        try:
            async with session_factory() as session:
                snap, created = await compute_and_persist_market_sentiment(
                    session,
                    as_of=as_of_utc,
                    current_cycle_detection_succeeded=current_cycle_detection_succeeded,
                )
                await session.commit()
                sentiment_created = created
                sentiment_id = snap.id
                sentiment_status = snap.status
        except Exception as exc:
            errors.append(sanitize_text(f"sentiment: {type(exc).__name__}: {exc}"))

    # 3. Compute & persist Tracked DEX Aggregate (isolated transaction).
    if dex_due:
        try:
            async with session_factory() as session:
                snap, created = await compute_and_persist_dex_aggregate(
                    session, as_of=as_of_utc
                )
                await session.commit()
                dex_created = created
                dex_id = snap.id
        except Exception as exc:
            errors.append(sanitize_text(f"onchain_dex_aggregate: {type(exc).__name__}: {exc}"))

    # 4. Compute & persist Solana Network Telemetry (strictly isolated from DEX & sentiment).
    if network_due:
        if rpc_provider is None or not hasattr(rpc_provider, "sol_get_recent_performance_samples"):
            network_skipped_reason = "rpc_provider_unavailable"
        else:
            try:
                async with session_factory() as session:
                    snap, created = await compute_and_persist_network_telemetry(
                        session,
                        rpc_provider=rpc_provider,
                        as_of=as_of_utc,
                    )
                    await session.commit()
                    network_created = created
                    network_id = snap.id
            except Exception as exc:
                errors.append(sanitize_text(f"onchain_network: {type(exc).__name__}: {exc}"))

    return MetricsStageSummary(
        sentiment_due=sentiment_due,
        sentiment_created=sentiment_created,
        sentiment_snapshot_id=sentiment_id,
        sentiment_status=sentiment_status,
        dex_aggregate_due=dex_due,
        dex_aggregate_created=dex_created,
        dex_aggregate_snapshot_id=dex_id,
        network_due=network_due,
        network_created=network_created,
        network_snapshot_id=network_id,
        network_skipped_reason=network_skipped_reason,
        errors=tuple(errors),
    )
