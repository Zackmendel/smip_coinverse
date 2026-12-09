"""Category C: Pool volume spike detection over hourly OHLCV candles.

Strictly evaluates pool-specific volume (`ohlcv_candles.pool_volume_usd`)
against its own rolling median baseline, never mixing aggregated token volume.
"""

from dataclasses import dataclass
from datetime import datetime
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
