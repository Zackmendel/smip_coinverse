"""V2.2 Category J: Lightweight emerging-pool intelligence detection for probation pools.

Strictly operates on pools in `monitoring_status == 'probation'` using only
discovery metadata and lightweight `pool_snapshots` observations. Never assumes
OHLCV candles, pool trades, or deep-detail history exist, and never mutates
pool lifecycle state.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import uuid

from backend.intelligence.thresholds import IntelligenceThresholds
from backend.intelligence.types import DetectedEvent, DetectorOutcome


@dataclass(frozen=True, slots=True)
class ProbationPoolObservation:
    """Lightweight probation-pool observation combining discovery metadata and latest snapshot."""

    pool_id: uuid.UUID
    pool_address: str
    pool_name: str
    base_asset_id: uuid.UUID | None
    discovery_source: str | None
    discovered_at: datetime | None
    probation_started_at: datetime | None
    probation_expires_at: datetime | None
    probation_observation_count: int
    liquidity_usd: Decimal | None
    volume_24h_usd: Decimal | None
    buys_24h: int | None
    sells_24h: int | None
    observed_at: datetime | None
    snapshot_id: int | None
    raw_api_response_id: int | None
    source: str | None


def detect_emerging_pool_activity(
    *,
    obs: ProbationPoolObservation,
    thresholds: IntelligenceThresholds,
    now_utc: datetime | None = None,
) -> DetectorOutcome:
    """Detect meaningful early liquidity/volume activity on a probation pool."""
    name = f"emerging_pool_activity[{obs.pool_name}]"
    ref_now = now_utc or obs.observed_at or datetime.now(timezone.utc)

    if obs.observed_at is None or obs.snapshot_id is None:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=0,
            skip_reason="missing_snapshot: probation pool has no observed snapshot yet",
        )

    if obs.probation_expires_at is not None and ref_now > obs.probation_expires_at:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=1,
            skip_reason="probation_expired: pool exceeded probation window",
        )

    if obs.probation_observation_count < thresholds.emerging_pool_min_observations:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=1,
            skip_reason=(
                f"insufficient_probation_observations: need {thresholds.emerging_pool_min_observations}, "
                f"found {obs.probation_observation_count}"
            ),
        )

    if obs.discovered_at is not None:
        age_hours = (ref_now - obs.discovered_at).total_seconds() / 3600.0
        if age_hours > thresholds.emerging_pool_max_age_hours:
            return DetectorOutcome(
                detector_name=name,
                status="skipped",
                observations_analyzed=1,
                skip_reason=(
                    f"discovery_age_exceeded: pool discovered {age_hours:.1f}h ago "
                    f"(max {thresholds.emerging_pool_max_age_hours}h)"
                ),
            )

    if obs.liquidity_usd is None or obs.volume_24h_usd is None:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=1,
            skip_reason="missing_metrics: requires non-null pool liquidity and 24h volume",
        )

    events: list[DetectedEvent] = []
    if (
        obs.liquidity_usd >= thresholds.emerging_pool_min_liquidity_usd
        and obs.volume_24h_usd >= thresholds.emerging_pool_min_volume_24h_usd
    ):
        is_critical = (
            obs.liquidity_usd >= thresholds.emerging_pool_critical_liquidity_usd
            and obs.volume_24h_usd >= thresholds.emerging_pool_critical_volume_24h_usd
        )
        severity = "critical" if is_critical else "warning"
        day_bucket = obs.observed_at.astimezone(timezone.utc).strftime("%Y-%m-%d")
        win_start = obs.probation_started_at or obs.discovered_at or obs.observed_at
        if win_start > obs.observed_at:
            win_start = obs.observed_at

        events.append(
            DetectedEvent(
                asset_id=obs.base_asset_id,
                pool_id=obs.pool_id,
                event_type="emerging_pool_activity",
                severity=severity,
                title=f"Emerging probation pool {obs.pool_name} attracting early liquidity and volume",
                summary=(
                    f"Newly discovered probation pool {obs.pool_name} ({obs.discovery_source or 'unknown'}) "
                    f"recorded ${obs.liquidity_usd} total two-sided reserve liquidity and "
                    f"${obs.volume_24h_usd} 24h volume across {obs.probation_observation_count} observations."
                ),
                metrics={
                    "metric_scope": "probation_pool_early_activity",
                    "reserve_metric_scope": "total_two_sided_pool_reserve_usd",
                    "source": obs.source or "onchain",
                    "discovery_source": obs.discovery_source,
                    "discovered_at": obs.discovered_at,
                    "probation_observation_count": obs.probation_observation_count,
                    "pool_liquidity_usd": obs.liquidity_usd,
                    "pool_volume_24h_usd": obs.volume_24h_usd,
                    "buys_24h": obs.buys_24h,
                    "sells_24h": obs.sells_24h,
                    "snapshot_id": obs.snapshot_id,
                    "raw_api_response_id": obs.raw_api_response_id,
                    "observed_at": obs.observed_at,
                    "min_liquidity_threshold_usd": thresholds.emerging_pool_min_liquidity_usd,
                    "min_volume_threshold_usd": thresholds.emerging_pool_min_volume_24h_usd,
                },
                dedupe_key=f"emerging_pool_activity:{obs.pool_id}:{day_bucket}",
                detected_at=obs.observed_at,
                rule_version="v2.2",
                observation_window_start=win_start,
                observation_window_end=obs.observed_at,
                confidence_meta={
                    "lifecycle_scope": "probation_lightweight_only",
                    "has_deep_detail_history": False,
                    "exhaustive_market_coverage": False,
                },
            )
        )

    return DetectorOutcome(
        detector_name=name,
        status="ok",
        observations_analyzed=1,
        events=tuple(events),
    )
