"""Category E: Pool orderflow imbalance detector.

Formula:
    imbalance = (buy_volume_usd - sell_volume_usd) / (buy_volume_usd + sell_volume_usd)
    Range: [-1.0, +1.0], where +1.0 is 100% buy-side volume and -1.0 is 100% sell-side volume.

Note: Orderflow imbalance measures historical executed trade skew within the
observation window and is NOT a directional price prediction.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import uuid

from backend.db.precision import round_derived_ratio
from backend.intelligence.thresholds import IntelligenceThresholds
from backend.intelligence.types import DetectedEvent, DetectorOutcome


@dataclass(frozen=True, slots=True)
class TradePoint:
    trade_id: int
    external_trade_id: str
    raw_api_response_id: int | None
    kind: str  # 'buy' | 'sell'
    pool_volume_usd: Decimal | None
    is_anomalous: bool
    traded_at: datetime
    source: str


def detect_orderflow_imbalance(
    *,
    pool_id: uuid.UUID,
    pool_name: str,
    trades: list[TradePoint],
    thresholds: IntelligenceThresholds,
) -> DetectorOutcome:
    """Compute buy/sell USD volume imbalance over the recent trade observation window."""
    name = f"orderflow_imbalance[{pool_name}]"
    valid = [t for t in trades if t.pool_volume_usd is not None and t.pool_volume_usd > 0]
    if not valid:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=0,
            skip_reason="no_trades: no trades with positive USD volume available",
        )

    window_end = max(t.traded_at for t in valid)
    window_start = window_end - timedelta(seconds=thresholds.orderflow_window_seconds)
    in_window = [t for t in valid if t.traded_at >= window_start]

    if len(in_window) < thresholds.orderflow_min_trades:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(in_window),
            skip_reason=(
                f"insufficient_trades: need {thresholds.orderflow_min_trades} trades in window, "
                f"found {len(in_window)}"
            ),
        )

    buy_vol = sum((t.pool_volume_usd for t in in_window if t.kind == "buy" and t.pool_volume_usd is not None), Decimal("0"))
    sell_vol = sum((t.pool_volume_usd for t in in_window if t.kind == "sell" and t.pool_volume_usd is not None), Decimal("0"))
    total_vol = buy_vol + sell_vol

    if total_vol < thresholds.orderflow_min_volume_usd:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(in_window),
            skip_reason=(
                f"low_volume: window volume ${total_vol} below minimum "
                f"${thresholds.orderflow_min_volume_usd}"
            ),
        )

    imbalance = round_derived_ratio((buy_vol - sell_vol) / total_vol)
    abs_imbalance = abs(imbalance)
    buy_count = sum(1 for t in in_window if t.kind == "buy")
    sell_count = sum(1 for t in in_window if t.kind == "sell")

    events: list[DetectedEvent] = []
    if abs_imbalance >= thresholds.orderflow_warning_imbalance:
        severity = "critical" if abs_imbalance >= thresholds.orderflow_critical_imbalance else "warning"
        dominant_side = "buy-side" if imbalance > 0 else "sell-side"
        bucket_end = window_end.replace(second=0, microsecond=0)
        events.append(
            DetectedEvent(
                pool_id=pool_id,
                event_type="orderflow_imbalance",
                severity=severity,
                title=f"{pool_name} {dominant_side} orderflow imbalance ({imbalance:+})",
                summary=(
                    f"Executed trades on {pool_name} showed {dominant_side} volume skew "
                    f"(imbalance={imbalance:+}, buy=${buy_vol}, sell=${sell_vol}, "
                    f"trades={len(in_window)}). Historical activity signal only; not a price prediction."
                ),
                metrics={
                    "formula": "(buy_volume_usd - sell_volume_usd) / (buy_volume_usd + sell_volume_usd)",
                    "imbalance": imbalance,
                    "buy_volume_usd": buy_vol,
                    "sell_volume_usd": sell_vol,
                    "total_volume_usd": total_vol,
                    "buy_count": buy_count,
                    "sell_count": sell_count,
                    "trade_count": len(in_window),
                    "window_seconds": thresholds.orderflow_window_seconds,
                    "window_start": min(t.traded_at for t in in_window),
                    "window_end": window_end,
                    "sample_trade_ids": [t.trade_id for t in sorted(in_window, key=lambda x: x.traded_at)[-5:]],
                    "warning_threshold": thresholds.orderflow_warning_imbalance,
                    "critical_threshold": thresholds.orderflow_critical_imbalance,
                },
                dedupe_key=f"orderflow_imbalance:{pool_id}:{bucket_end.isoformat()}",
                detected_at=window_end,
            )
        )

    return DetectorOutcome(
        detector_name=name,
        status="ok",
        observations_analyzed=len(in_window),
        events=tuple(events),
    )
