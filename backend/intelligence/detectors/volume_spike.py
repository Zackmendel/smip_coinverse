"""Category C: Pool volume spike detection over hourly OHLCV candles.

Strictly evaluates pool-specific volume (`ohlcv_candles.pool_volume_usd`)
against its own rolling median baseline, never mixing aggregated token volume.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

from backend.db.precision import round_derived_ratio
from backend.intelligence.thresholds import IntelligenceThresholds
from backend.intelligence.types import DetectedEvent, DetectorOutcome


@dataclass(frozen=True, slots=True)
class CandlePoint:
    candle_id: int
    raw_api_response_id: int | None
    open_time: datetime
    pool_volume_usd: Decimal
    source: str


@dataclass(frozen=True, slots=True)
class PoolVolumeSnapshotPoint:
    """Pool snapshot volume observation used only as fallback when OHLCV history is unavailable."""

    snapshot_id: int
    raw_api_response_id: int | None
    volume_1h_usd: Decimal | None
    liquidity_usd: Decimal | None
    observed_at: datetime
    source: str


def _decimal_median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / Decimal("2")


def detect_pool_volume_spike(
    *,
    pool_id: uuid.UUID,
    pool_name: str,
    candles: list[CandlePoint],
    thresholds: IntelligenceThresholds,
) -> DetectorOutcome:
    """Compare latest hourly candle volume against prior rolling median baseline."""
    name = f"pool_volume_spike[{pool_name}]"
    ordered = sorted(candles, key=lambda c: c.open_time)

    if len(ordered) < thresholds.volume_spike_min_baseline_candles + 1:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(ordered),
            skip_reason=(
                f"insufficient_history: need {thresholds.volume_spike_min_baseline_candles + 1} "
                f"hourly candles, found {len(ordered)}"
            ),
        )

    latest = ordered[-1]
    prior = ordered[-(thresholds.volume_spike_lookback_candles + 1) : -1]
    baseline = _decimal_median([c.pool_volume_usd for c in prior])

    if baseline <= 0:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(prior) + 1,
            skip_reason="zero_baseline: median prior hourly pool volume is 0",
        )

    ratio = round_derived_ratio(latest.pool_volume_usd / baseline)
    events: list[DetectedEvent] = []

    if (
        latest.pool_volume_usd >= thresholds.volume_spike_min_current_usd
        and ratio >= thresholds.volume_spike_warning_ratio
    ):
        severity = "critical" if ratio >= thresholds.volume_spike_critical_ratio else "warning"
        events.append(
            DetectedEvent(
                pool_id=pool_id,
                event_type="pool_volume_spike",
                severity=severity,
                title=f"{pool_name} hourly pool volume spike ({ratio}x baseline)",
                summary=(
                    f"Pool {pool_name} recorded ${latest.pool_volume_usd} hourly volume at "
                    f"{latest.open_time.isoformat()}, {ratio}x the prior {len(prior)}-hour "
                    f"median baseline of ${baseline}."
                ),
                metrics={
                    "metric_scope": "pool_specific_hourly_volume",
                    "source": latest.source,
                    "current_volume_usd": latest.pool_volume_usd,
                    "baseline_median_volume_usd": baseline,
                    "spike_ratio": ratio,
                    "baseline_candle_count": len(prior),
                    "candle_id": latest.candle_id,
                    "raw_api_response_id": latest.raw_api_response_id,
                    "open_time": latest.open_time,
                    "warning_ratio": thresholds.volume_spike_warning_ratio,
                    "critical_ratio": thresholds.volume_spike_critical_ratio,
                },
                dedupe_key=f"pool_volume_spike:{pool_id}:{latest.open_time.isoformat()}",
                detected_at=latest.open_time,
            )
        )

    return DetectorOutcome(
        detector_name=name,
        status="ok",
        observations_analyzed=len(prior) + 1,
        events=tuple(events),
    )


def detect_pool_snapshot_volume_anomaly(
    *,
    pool_id: uuid.UUID,
    pool_name: str,
    snapshots: list[PoolVolumeSnapshotPoint],
    thresholds: IntelligenceThresholds,
    now_utc: datetime | None = None,
) -> DetectorOutcome:
    """Fallback volume anomaly detector over `pool_snapshots.pool_volume_1h_usd`.

    Invoked ONLY when a pool lacks >= 24 fresh hourly OHLCV candles, preventing
    duplicate volume events across OHLCV and snapshot sources.
    """
    name = f"pool_snapshot_volume_spike[{pool_name}]"
    valid = sorted(
        [s for s in snapshots if s.volume_1h_usd is not None and s.volume_1h_usd >= 0],
        key=lambda s: s.observed_at,
    )
    min_needed = thresholds.snapshot_volume_min_baseline_obs + 1
    if len(valid) < min_needed:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(valid),
            skip_reason=(
                f"insufficient_history: need {min_needed} pool volume snapshots, found {len(valid)}"
            ),
        )

    latest = valid[-1]
    assert latest.volume_1h_usd is not None
    if now_utc is not None:
        age_seconds = (now_utc - latest.observed_at).total_seconds()
        if age_seconds > thresholds.snapshot_volume_max_age_seconds:
            return DetectorOutcome(
                detector_name=name,
                status="skipped",
                observations_analyzed=len(valid),
                skip_reason=(
                    f"stale_observation: latest snapshot is {int(age_seconds)}s old "
                    f"(max {thresholds.snapshot_volume_max_age_seconds}s)"
                ),
            )

    if (
        latest.liquidity_usd is None
        or latest.liquidity_usd < thresholds.snapshot_volume_min_liquidity_usd
    ):
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(valid),
            skip_reason="below_min_liquidity: pool liquidity missing or below snapshot volume floor",
        )

    prior = valid[-(thresholds.snapshot_volume_lookback_obs + 1) : -1]
    baseline = _decimal_median([s.volume_1h_usd for s in prior if s.volume_1h_usd is not None])
    if baseline <= 0:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(prior) + 1,
            skip_reason="zero_baseline: median prior 1h snapshot volume is 0",
        )

    ratio = round_derived_ratio(latest.volume_1h_usd / baseline)
    events: list[DetectedEvent] = []

    if (
        latest.volume_1h_usd >= thresholds.snapshot_volume_min_current_usd
        and ratio >= thresholds.snapshot_volume_warning_ratio
    ):
        severity = "critical" if ratio >= thresholds.snapshot_volume_critical_ratio else "warning"
        hour_bucket = latest.observed_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:00Z")
        events.append(
            DetectedEvent(
                pool_id=pool_id,
                event_type="pool_snapshot_volume_spike",
                severity=severity,
                title=f"{pool_name} snapshot 1h volume spike ({ratio}x baseline)",
                summary=(
                    f"Pool {pool_name} recorded ${latest.volume_1h_usd} 1h snapshot volume at "
                    f"{latest.observed_at.isoformat()}, {ratio}x the prior {len(prior)}-snapshot "
                    f"median baseline of ${baseline} (snapshot fallback; OHLCV unavailable)."
                ),
                metrics={
                    "metric_scope": "pool_snapshot_1h_volume_fallback",
                    "source": latest.source,
                    "current_volume_usd": latest.volume_1h_usd,
                    "baseline_median_volume_usd": baseline,
                    "spike_ratio": ratio,
                    "baseline_snapshot_count": len(prior),
                    "pool_liquidity_usd": latest.liquidity_usd,
                    "snapshot_id": latest.snapshot_id,
                    "raw_api_response_id": latest.raw_api_response_id,
                    "observed_at": latest.observed_at,
                    "prior_observed_at": prior[0].observed_at,
                    "warning_ratio": thresholds.snapshot_volume_warning_ratio,
                    "critical_ratio": thresholds.snapshot_volume_critical_ratio,
                },
                dedupe_key=f"pool_snapshot_volume_spike:{pool_id}:{hour_bucket}",
                detected_at=latest.observed_at,
                rule_version="v2.2",
                observation_window_start=latest.observed_at - timedelta(hours=1),
                observation_window_end=latest.observed_at,
                confidence_meta={
                    "volume_source": "pool_snapshots_fallback",
                    "ohlcv_available": False,
                },
            )
        )

    return DetectorOutcome(
        detector_name=name,
        status="ok",
        observations_analyzed=len(prior) + 1,
        events=tuple(events),
    )
