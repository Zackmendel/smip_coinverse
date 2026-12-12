"""Category D: Pool liquidity shift detection across consecutive same-pool snapshots."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import uuid

from backend.db.precision import round_derived_pct
from backend.intelligence.thresholds import IntelligenceThresholds
from backend.intelligence.types import DetectedEvent, DetectorOutcome


@dataclass(frozen=True, slots=True)
class PoolLiquidityPoint:
    snapshot_id: int
    raw_api_response_id: int | None
    liquidity_usd: Decimal | None
    observed_at: datetime
    source: str


def detect_liquidity_shift(
    *,
    pool_id: uuid.UUID,
    pool_name: str,
    snapshots: list[PoolLiquidityPoint],
    thresholds: IntelligenceThresholds,
) -> DetectorOutcome:
    """Detect significant percentage + absolute USD shifts in pool liquidity."""
    name = f"liquidity_shift[{pool_name}]"
    valid = sorted(
        [s for s in snapshots if s.liquidity_usd is not None and s.liquidity_usd > 0],
        key=lambda s: s.observed_at,
    )
    if len(valid) < 2:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(valid),
            skip_reason="insufficient_history: fewer than 2 valid pool liquidity snapshots",
        )

    prior = valid[-2]
    current = valid[-1]
    assert prior.liquidity_usd is not None and current.liquidity_usd is not None

    gap_seconds = (current.observed_at - prior.observed_at).total_seconds()
    if gap_seconds <= 0 or gap_seconds > thresholds.liquidity_shift_max_gap_seconds:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=2,
            skip_reason=(
                f"stale_gap: snapshot interval {int(gap_seconds)}s outside "
                f"(0, {thresholds.liquidity_shift_max_gap_seconds}]s"
            ),
        )

    abs_change = current.liquidity_usd - prior.liquidity_usd
    pct_change = round_derived_pct((abs_change / prior.liquidity_usd) * Decimal("100"))
    events: list[DetectedEvent] = []

    if (
        abs(abs_change) >= thresholds.liquidity_shift_min_abs_usd
        and abs(pct_change) >= thresholds.liquidity_shift_warning_pct
    ):
        severity = "critical" if abs(pct_change) >= thresholds.liquidity_shift_critical_pct else "warning"
        direction = "surge" if abs_change > 0 else "drop"
        events.append(
            DetectedEvent(
                pool_id=pool_id,
                event_type="liquidity_shift",
                severity=severity,
                title=f"{pool_name} pool liquidity {direction} ({pct_change:+}%)",
                summary=(
                    f"Pool {pool_name} liquidity changed from ${prior.liquidity_usd} to "
                    f"${current.liquidity_usd} ({pct_change:+}%, {abs_change:+} USD) "
                    f"over {int(gap_seconds)}s."
                ),
                metrics={
                    "metric_scope": "total_two_sided_pool_reserve_usd",
                    "direction": "increase" if abs_change > 0 else "withdrawal",
                    "source": current.source,
                    "prior_liquidity_usd": prior.liquidity_usd,
                    "current_liquidity_usd": current.liquidity_usd,
                    "abs_change_usd": abs_change,
                    "pct_change": pct_change,
                    "interval_seconds": int(gap_seconds),
                    "prior_snapshot_id": prior.snapshot_id,
                    "current_snapshot_id": current.snapshot_id,
                    "prior_raw_api_response_id": prior.raw_api_response_id,
                    "current_raw_api_response_id": current.raw_api_response_id,
                    "prior_observed_at": prior.observed_at,
                    "current_observed_at": current.observed_at,
                    "min_abs_threshold_usd": thresholds.liquidity_shift_min_abs_usd,
                    "warning_threshold_pct": thresholds.liquidity_shift_warning_pct,
                    "critical_threshold_pct": thresholds.liquidity_shift_critical_pct,
                },
                dedupe_key=f"liquidity_shift:{pool_id}:{prior.snapshot_id}:{current.snapshot_id}",
                detected_at=current.observed_at,
            )
        )

    return DetectorOutcome(
        detector_name=name,
        status="ok",
        observations_analyzed=2,
        events=tuple(events),
    )
