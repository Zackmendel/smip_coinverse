"""Category B: Pool-versus-market price dislocation detector.

Maps asset token_position (`0` = base -> `pool_base_price_usd`, `1` = quote ->
`pool_quote_price_usd`) and compares against aggregated CoinGecko USD price
strictly when both observations are fresh and within `dislocation_max_skew_seconds`.
"""

from datetime import datetime
from decimal import Decimal
import uuid

from backend.db.precision import round_derived_pct
from backend.intelligence.thresholds import IntelligenceThresholds
from backend.intelligence.types import DetectedEvent, DetectorOutcome


def detect_price_dislocation(
    *,
    asset_id: uuid.UUID,
    symbol: str,
    pool_id: uuid.UUID,
    pool_name: str,
    token_position: int | None,
    pool_snapshot_id: int,
    pool_raw_api_response_id: int | None,
    pool_base_price_usd: Decimal | None,
    pool_quote_price_usd: Decimal | None,
    pool_liquidity_usd: Decimal | None,
    pool_observed_at: datetime,
    pool_source: str,
    market_snapshot_id: int,
    market_raw_api_response_id: int | None,
    market_price_usd: Decimal | None,
    market_observed_at: datetime,
    market_source: str,
    thresholds: IntelligenceThresholds,
) -> DetectorOutcome:
    """Compare equivalent pool USD price vs. aggregated market USD price."""
    name = f"price_dislocation[{symbol}@{pool_name}]"

    if token_position == 0:
        pool_price = pool_base_price_usd
        position_label = "base"
    elif token_position == 1:
        pool_price = pool_quote_price_usd
        position_label = "quote"
    else:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=0,
            skip_reason="missing_position: token_position must be 0 (base) or 1 (quote)",
        )

    if pool_price is None or pool_price <= 0 or market_price_usd is None or market_price_usd <= 0:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=0,
            skip_reason="missing_price: pool or aggregated market price is missing or non-positive",
        )

    if pool_liquidity_usd is None or pool_liquidity_usd < thresholds.dislocation_min_pool_liquidity_usd:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=2,
            skip_reason=(
                f"low_liquidity: pool liquidity {pool_liquidity_usd} below "
                f"minimum ${thresholds.dislocation_min_pool_liquidity_usd}"
            ),
        )

    skew_seconds = abs((pool_observed_at - market_observed_at).total_seconds())
    if skew_seconds > thresholds.dislocation_max_skew_seconds:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=2,
            skip_reason=(
                f"stale_or_mismatched_timestamps: observation skew {int(skew_seconds)}s "
                f"exceeds max {thresholds.dislocation_max_skew_seconds}s"
            ),
        )

    pct_diff = round_derived_pct(((pool_price - market_price_usd) / market_price_usd) * Decimal("100"))
    abs_diff = abs(pct_diff)
    events: list[DetectedEvent] = []

    if abs_diff >= thresholds.dislocation_warning_pct:
        severity = "critical" if abs_diff >= thresholds.dislocation_critical_pct else "warning"
        relation = "premium" if pct_diff > 0 else "discount"
        detected_at = max(pool_observed_at, market_observed_at)
        events.append(
            DetectedEvent(
                asset_id=asset_id,
                pool_id=pool_id,
                event_type="price_dislocation",
                severity=severity,
                title=f"{symbol} {pool_name} pool trading at {pct_diff:+}% {relation} vs. aggregated market",
                summary=(
                    f"Pool {pool_name} ({position_label} side, {pool_source}) priced {symbol} at "
                    f"${pool_price} vs. aggregated {market_source} price ${market_price_usd} "
                    f"({pct_diff:+}% {relation}, timestamp skew {int(skew_seconds)}s)."
                ),
                metrics={
                    "token_position": position_label,
                    "pool_price_usd": pool_price,
                    "aggregated_market_price_usd": market_price_usd,
                    "pct_diff": pct_diff,
                    "pool_liquidity_usd": pool_liquidity_usd,
                    "timestamp_skew_seconds": int(skew_seconds),
                    "pool_source": pool_source,
                    "market_source": market_source,
                    "pool_snapshot_id": pool_snapshot_id,
                    "market_snapshot_id": market_snapshot_id,
                    "pool_raw_api_response_id": pool_raw_api_response_id,
                    "market_raw_api_response_id": market_raw_api_response_id,
                    "pool_observed_at": pool_observed_at,
                    "market_observed_at": market_observed_at,
                    "warning_threshold_pct": thresholds.dislocation_warning_pct,
                    "critical_threshold_pct": thresholds.dislocation_critical_pct,
                },
                dedupe_key=f"price_dislocation:{asset_id}:{pool_id}:{pool_snapshot_id}:{market_snapshot_id}",
                detected_at=detected_at,
            )
        )

    return DetectorOutcome(
        detector_name=name,
        status="ok",
        observations_analyzed=2,
        events=tuple(events),
    )
