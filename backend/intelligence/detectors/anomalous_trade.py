"""Category G: Deterministic anomalous trade detection."""

from decimal import Decimal
import uuid

from backend.db.precision import round_derived_ratio
from backend.intelligence.detectors.orderflow import TradePoint
from backend.intelligence.thresholds import IntelligenceThresholds
from backend.intelligence.types import DetectedEvent, DetectorOutcome


def _decimal_median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / Decimal("2")


def detect_anomalous_trades(
    *,
    pool_id: uuid.UUID,
    pool_name: str,
    trades: list[TradePoint],
    thresholds: IntelligenceThresholds,
) -> DetectorOutcome:
    """Flag trades matching provider anomaly flag, absolute USD floor, or median-multiple outlier."""
    name = f"anomalous_trades[{pool_name}]"
    if not trades:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=0,
            skip_reason="no_trades: no pool trades available",
        )

    volumes = [t.pool_volume_usd for t in trades if t.pool_volume_usd is not None and t.pool_volume_usd > 0]
    median_vol: Decimal | None = None
    if len(volumes) >= thresholds.anomalous_trade_min_baseline_trades:
        median_vol = _decimal_median(volumes)

    events: list[DetectedEvent] = []
    for t in trades:
        reasons: list[str] = []
        severity = "warning"
        vol = t.pool_volume_usd
        ratio: Decimal | None = None

        if t.is_anomalous:
            reasons.append("provider_flagged_anomalous")

        if vol is not None:
            if vol >= thresholds.anomalous_trade_abs_critical_usd:
                reasons.append("exceeds_critical_usd_threshold")
                severity = "critical"
            elif vol >= thresholds.anomalous_trade_abs_warning_usd:
                reasons.append("exceeds_warning_usd_threshold")

            if median_vol is not None and median_vol > 0:
                ratio = round_derived_ratio(vol / median_vol)
                if (
                    vol >= thresholds.anomalous_trade_min_statistical_usd
                    and ratio >= thresholds.anomalous_trade_median_multiplier
                ):
                    reasons.append("exceeds_median_volume_multiplier")
                    if ratio >= thresholds.anomalous_trade_median_multiplier * Decimal("2"):
                        severity = "critical"

        if reasons:
            events.append(
                DetectedEvent(
                    pool_id=pool_id,
                    event_type="anomalous_trade",
                    severity=severity,
                    title=f"Anomalous {t.kind} trade on {pool_name} (${vol})",
                    summary=(
                        f"Detected {t.kind} trade {t.external_trade_id} on {pool_name} "
                        f"with volume ${vol} ({', '.join(reasons)})."
                    ),
                    metrics={
                        "trade_id": t.trade_id,
                        "external_trade_id": t.external_trade_id,
                        "raw_api_response_id": t.raw_api_response_id,
                        "source": t.source,
                        "kind": t.kind,
                        "pool_volume_usd": vol,
                        "provider_is_anomalous": t.is_anomalous,
                        "baseline_median_volume_usd": median_vol,
                        "volume_to_median_ratio": ratio,
                        "baseline_trade_count": len(volumes),
                        "reasons": reasons,
                        "traded_at": t.traded_at,
                    },
                    dedupe_key=f"anomalous_trade:{pool_id}:{t.external_trade_id}",
                    detected_at=t.traded_at,
                )
            )

    return DetectorOutcome(
        detector_name=name,
        status="ok",
        observations_analyzed=len(trades),
        events=tuple(events),
    )
