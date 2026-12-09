"""Category A: Aggregated token price movement and rolling log-return volatility.

Uses ONLY `token_market_snapshots` (aggregated CoinGecko prices). Never mixes
pool-specific prices into aggregated token returns or volatility.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import math
import uuid

from backend.db.precision import round_derived_pct, round_derived_ratio
from backend.intelligence.thresholds import IntelligenceThresholds
from backend.intelligence.types import DetectedEvent, DetectorOutcome


@dataclass(frozen=True, slots=True)
class MarketSnapshotPoint:
    snapshot_id: int
    raw_api_response_id: int | None
    price_usd: Decimal | None
    observed_at: datetime
    source: str


def _find_anchor_point(
    ordered: list[MarketSnapshotPoint],
    latest_ts: datetime,
    target_delta: timedelta,
    tolerance_seconds: int,
) -> MarketSnapshotPoint | None:
    target_ts = latest_ts - target_delta
    best: MarketSnapshotPoint | None = None
    best_err: float | None = None
    for pt in ordered[:-1]:
        if pt.price_usd is None or pt.price_usd <= 0:
            continue
        err = abs((pt.observed_at - target_ts).total_seconds())
        if err <= tolerance_seconds and (best_err is None or err < best_err):
            best = pt
            best_err = err
    return best


def detect_aggregated_price_movement(
    *,
    asset_id: uuid.UUID,
    symbol: str,
    snapshots: list[MarketSnapshotPoint],
    thresholds: IntelligenceThresholds,
) -> DetectorOutcome:
    """Compute 1h/24h/7d aggregated returns and rolling log-return volatility.

    Returns `status='skipped'` with `insufficient_history` when fewer than 2
    valid price snapshots exist. Never fabricates missing horizons.
    """
    valid = sorted(
        [s for s in snapshots if s.price_usd is not None and s.price_usd > 0],
        key=lambda s: s.observed_at,
    )
    if len(valid) < 2:
        return DetectorOutcome(
            detector_name=f"aggregated_price_movement[{symbol}]",
            status="skipped",
            observations_analyzed=len(valid),
            skip_reason="insufficient_history: fewer than 2 valid aggregated market snapshots",
        )

    latest = valid[-1]
    assert latest.price_usd is not None
    events: list[DetectedEvent] = []

    horizons = (
        ("1h", timedelta(hours=1), thresholds.price_move_1h_warning_pct, thresholds.price_move_1h_critical_pct),
        ("24h", timedelta(hours=24), thresholds.price_move_24h_warning_pct, thresholds.price_move_24h_critical_pct),
        ("7d", timedelta(days=7), thresholds.price_move_7d_warning_pct, thresholds.price_move_7d_critical_pct),
    )

    computed_any_horizon = False
    for label, delta, warn_pct, crit_pct in horizons:
        anchor = _find_anchor_point(valid, latest.observed_at, delta, thresholds.price_horizon_tolerance_seconds)
        if anchor is None or anchor.price_usd is None:
            continue
        computed_any_horizon = True
        pct_return = round_derived_pct(((latest.price_usd - anchor.price_usd) / anchor.price_usd) * Decimal("100"))
        abs_return = abs(pct_return)
        if abs_return >= warn_pct:
            severity = "critical" if abs_return >= crit_pct else "warning"
            direction = "up" if pct_return > 0 else "down"
            events.append(
                DetectedEvent(
                    asset_id=asset_id,
                    event_type=f"aggregated_price_move_{label}",
                    severity=severity,
                    title=f"{symbol} aggregated price moved {pct_return:+}% over {label}",
                    summary=(
                        f"Aggregated {latest.source} USD price for {symbol} moved {direction} "
                        f"from ${anchor.price_usd} to ${latest.price_usd} ({pct_return:+}%) over {label}."
                    ),
                    metrics={
                        "horizon": label,
                        "source": latest.source,
                        "return_pct": pct_return,
                        "prior_price_usd": anchor.price_usd,
                        "current_price_usd": latest.price_usd,
                        "prior_snapshot_id": anchor.snapshot_id,
                        "current_snapshot_id": latest.snapshot_id,
                        "prior_raw_api_response_id": anchor.raw_api_response_id,
                        "current_raw_api_response_id": latest.raw_api_response_id,
                        "prior_observed_at": anchor.observed_at,
                        "current_observed_at": latest.observed_at,
                        "warning_threshold_pct": warn_pct,
                        "critical_threshold_pct": crit_pct,
                    },
                    dedupe_key=f"aggregated_price_move_{label}:{asset_id}:{latest.observed_at.isoformat()}",
                    detected_at=latest.observed_at,
                )
            )

    # Rolling log-return volatility
    computed_volatility = False
    if len(valid) >= thresholds.volatility_min_observations:
        log_returns: list[float] = []
        for prev, curr in zip(valid[:-1], valid[1:]):
            assert prev.price_usd is not None and curr.price_usd is not None
            ratio = float(curr.price_usd / prev.price_usd)
            if ratio > 0:
                log_returns.append(math.log(ratio))
        if len(log_returns) >= thresholds.volatility_min_observations - 1:
            computed_volatility = True
            mean_lr = sum(log_returns) / len(log_returns)
            variance = sum((x - mean_lr) ** 2 for x in log_returns) / (len(log_returns) - 1)
            log_std = round_derived_ratio(Decimal(str(math.sqrt(variance))))
            if log_std >= thresholds.volatility_warning_log_std:
                severity = "critical" if log_std >= thresholds.volatility_critical_log_std else "warning"
                events.append(
                    DetectedEvent(
                        asset_id=asset_id,
                        event_type="aggregated_volatility_spike",
                        severity=severity,
                        title=f"{symbol} elevated aggregated log-return volatility ({log_std})",
                        summary=(
                            f"Rolling log-return standard deviation for {symbol} reached {log_std} "
                            f"across {len(log_returns)} intervals."
                        ),
                        metrics={
                            "source": latest.source,
                            "log_return_std": log_std,
                            "interval_count": len(log_returns),
                            "window_start": valid[0].observed_at,
                            "window_end": latest.observed_at,
                            "latest_snapshot_id": latest.snapshot_id,
                            "latest_raw_api_response_id": latest.raw_api_response_id,
                            "warning_threshold": thresholds.volatility_warning_log_std,
                            "critical_threshold": thresholds.volatility_critical_log_std,
                        },
                        dedupe_key=f"aggregated_volatility_spike:{asset_id}:{latest.observed_at.isoformat()}",
                        detected_at=latest.observed_at,
                    )
                )

    if not computed_any_horizon and not computed_volatility:
        return DetectorOutcome(
            detector_name=f"aggregated_price_movement[{symbol}]",
            status="skipped",
            observations_analyzed=len(valid),
            skip_reason="insufficient_history: no snapshots matched 1h/24h/7d horizons or volatility minimum",
        )

    return DetectorOutcome(
        detector_name=f"aggregated_price_movement[{symbol}]",
        status="ok",
        observations_analyzed=len(valid),
        events=tuple(events),
    )
