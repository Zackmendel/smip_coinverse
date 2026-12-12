"""V2.2 Categories K & L: Cross-pool divergence and token-level multi-pool aggregation.

Strict analytical invariants:
- Operates ONLY on `eligible` and `monitored` pools; deduplicates by `pool_id`
  so no pool observation is ever double-counted.
- `tracked_pool_price_divergence` compares ONLY pools sharing the exact same
  `(base_asset_id, quote_asset_id)` asset pair with fresh comparable observations.
- Liquidity sums represent total two-sided pool reserve USD across tracked
  eligible pools only—never per-side token reserves, never exhaustive Solana
  market coverage, and never attributed to liquidity migration.
- Pure Decimal arithmetic via `backend.db.precision` (zero binary floats).
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import uuid

from backend.db.precision import (
    round_derived_pct,
    round_derived_price,
    round_derived_ratio,
)
from backend.intelligence.thresholds import IntelligenceThresholds
from backend.intelligence.types import DetectedEvent, DetectorOutcome


@dataclass(frozen=True, slots=True)
class TrackedPoolObservation:
    """Latest snapshot observation for a single eligible/monitored pool."""

    pool_id: uuid.UUID
    pool_address: str
    pool_name: str
    dex_slug: str | None
    base_asset_id: uuid.UUID
    quote_asset_id: uuid.UUID | None
    quote_symbol: str | None
    base_price_usd: Decimal | None
    liquidity_usd: Decimal | None
    volume_24h_usd: Decimal | None
    observed_at: datetime
    snapshot_id: int
    raw_api_response_id: int | None
    source: str


@dataclass(frozen=True, slots=True)
class TokenPoolAggregate:
    """Deduplicated token-level aggregate across fresh tracked eligible/monitored pools.

    Notes:
    - `combined_liquidity_usd` sums total two-sided pool reserve USD (not per-side reserves).
    - `volume_24h_weighted_spot_price_usd` is a 24h-volume-weighted snapshot spot price
      across tracked pools, NOT trade-level VWAP.
    - `price_dispersion_pct` is computed ONLY across pools sharing a compatible
      `quote_asset_id` (requires >= 2 comparable pools with the same quote asset).
    """

    asset_id: uuid.UUID
    symbol: str
    tracked_pool_count: int
    pool_ids: tuple[uuid.UUID, ...]
    combined_liquidity_usd: Decimal | None
    combined_volume_24h_usd: Decimal | None
    volume_24h_weighted_spot_price_usd: Decimal | None
    min_price_usd: Decimal | None
    max_price_usd: Decimal | None
    price_dispersion_pct: Decimal | None
    dispersion_quote_asset_id: uuid.UUID | None
    dispersion_pool_count: int
    excluded_stale_pool_count: int
    observation_window_start: datetime
    observation_window_end: datetime
    snapshot_ids: tuple[int, ...]


def _dedupe_latest_per_pool(
    observations: list[TrackedPoolObservation],
) -> list[TrackedPoolObservation]:
    """Keep strictly one (the latest) observation per distinct pool_id to prevent double-counting."""
    by_pool: dict[uuid.UUID, TrackedPoolObservation] = {}
    for obs in observations:
        existing = by_pool.get(obs.pool_id)
        if existing is None or obs.observed_at > existing.observed_at:
            by_pool[obs.pool_id] = obs
    return sorted(by_pool.values(), key=lambda o: str(o.pool_id))


def _decimal_median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / Decimal("2")


def detect_tracked_pool_price_divergence(
    *,
    asset_id: uuid.UUID,
    symbol: str,
    observations: list[TrackedPoolObservation],
    thresholds: IntelligenceThresholds,
) -> DetectorOutcome:
    """Detect material base-price spread between tracked eligible pools sharing the exact same asset pair."""
    name = f"tracked_pool_price_divergence[{symbol}]"
    deduped = _dedupe_latest_per_pool(observations)

    # Group strictly by quote_asset_id so incompatible quote assets are NEVER compared.
    by_quote: dict[uuid.UUID, list[TrackedPoolObservation]] = defaultdict(list)
    for obs in deduped:
        if obs.quote_asset_id is None:
            continue
        if obs.base_price_usd is None or obs.base_price_usd <= 0:
            continue
        if obs.liquidity_usd is None or obs.liquidity_usd < thresholds.cross_pool_min_liquidity_usd:
            continue
        by_quote[obs.quote_asset_id].append(obs)

    comparable_pairs = {q: grp for q, grp in by_quote.items() if len(grp) >= 2}
    if not comparable_pairs:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(deduped),
            skip_reason="insufficient_comparable_pools: need >= 2 liquid pools with identical quote asset",
        )

    events: list[DetectedEvent] = []
    analyzed = 0
    for quote_id, group in sorted(comparable_pairs.items(), key=lambda kv: str(kv[0])):
        earliest = min(o.observed_at for o in group)
        latest = max(o.observed_at for o in group)
        skew_seconds = (latest - earliest).total_seconds()
        if skew_seconds > thresholds.cross_pool_max_skew_seconds:
            continue

        analyzed += len(group)
        prices = [o.base_price_usd for o in group if o.base_price_usd is not None]
        median_price = _decimal_median(prices)
        if median_price <= 0:
            continue

        low_obs = min(group, key=lambda o: (o.base_price_usd or Decimal("0"), str(o.pool_id)))
        high_obs = max(group, key=lambda o: (o.base_price_usd or Decimal("0"), str(o.pool_id)))
        assert low_obs.base_price_usd is not None and high_obs.base_price_usd is not None

        spread_pct = round_derived_pct(
            ((high_obs.base_price_usd - low_obs.base_price_usd) / median_price) * Decimal("100")
        )
        if spread_pct >= thresholds.cross_pool_price_warning_pct:
            severity = (
                "critical" if spread_pct >= thresholds.cross_pool_price_critical_pct else "warning"
            )
            quote_label = high_obs.quote_symbol or str(quote_id)[:8]
            hour_bucket = latest.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:00Z")
            events.append(
                DetectedEvent(
                    asset_id=asset_id,
                    pool_id=None,
                    event_type="tracked_pool_price_divergence",
                    severity=severity,
                    title=f"{symbol}/{quote_label} cross-pool price divergence ({spread_pct}% across {len(group)} tracked pools)",
                    summary=(
                        f"Across {len(group)} tracked eligible {symbol}/{quote_label} pools within "
                        f"{int(skew_seconds)}s, base price ranged from ${low_obs.base_price_usd} "
                        f"({low_obs.pool_name}) to ${high_obs.base_price_usd} ({high_obs.pool_name}), "
                        f"a {spread_pct}% spread relative to median ${median_price}."
                    ),
                    metrics={
                        "metric_scope": "tracked_eligible_same_pair_price_spread",
                        "quote_asset_id": str(quote_id),
                        "quote_symbol": quote_label,
                        "comparable_pool_count": len(group),
                        "spread_pct": spread_pct,
                        "median_price_usd": round_derived_price(median_price),
                        "low_price_usd": low_obs.base_price_usd,
                        "high_price_usd": high_obs.base_price_usd,
                        "low_pool_id": str(low_obs.pool_id),
                        "high_pool_id": str(high_obs.pool_id),
                        "low_pool_name": low_obs.pool_name,
                        "high_pool_name": high_obs.pool_name,
                        "combined_liquidity_usd": sum(
                            (o.liquidity_usd for o in group if o.liquidity_usd is not None),
                            Decimal("0"),
                        ),
                        "skew_seconds": int(skew_seconds),
                        "snapshot_ids": [o.snapshot_id for o in group],
                        "raw_api_response_ids": [
                            o.raw_api_response_id for o in group if o.raw_api_response_id is not None
                        ],
                        "warning_threshold_pct": thresholds.cross_pool_price_warning_pct,
                        "critical_threshold_pct": thresholds.cross_pool_price_critical_pct,
                    },
                    dedupe_key=f"tracked_pool_price_divergence:{asset_id}:{quote_id}:{hour_bucket}",
                    detected_at=latest,
                    rule_version="v2.2",
                    observation_window_start=earliest,
                    observation_window_end=latest,
                    confidence_meta={
                        "coverage_scope": "tracked_eligible_pools_only",
                        "exhaustive_market_coverage": False,
                        "comparable_pool_count": len(group),
                    },
                )
            )

    if analyzed == 0:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(deduped),
            skip_reason="stale_skew: same-pair pool observations exceed cross_pool_max_skew_seconds",
        )

    return DetectorOutcome(
        detector_name=name,
        status="ok",
        observations_analyzed=analyzed,
        events=tuple(events),
    )


def detect_tracked_pool_liquidity_comparison(
    *,
    asset_id: uuid.UUID,
    symbol: str,
    observations: list[TrackedPoolObservation],
    thresholds: IntelligenceThresholds,
) -> DetectorOutcome:
    """Compare total two-sided reserve liquidity & 24h volume across tracked eligible pools for a token."""
    name = f"tracked_pool_liquidity_comparison[{symbol}]"
    deduped = _dedupe_latest_per_pool(observations)
    valid = [o for o in deduped if o.liquidity_usd is not None and o.liquidity_usd > 0]

    if len(valid) < 2:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(valid),
            skip_reason="insufficient_pools: need >= 2 tracked eligible pools with positive liquidity",
        )

    earliest = min(o.observed_at for o in valid)
    latest = max(o.observed_at for o in valid)
    skew_seconds = (latest - earliest).total_seconds()
    if skew_seconds > thresholds.cross_pool_max_skew_seconds:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(valid),
            skip_reason=(
                f"stale_skew: tracked pool observations span {int(skew_seconds)}s "
                f"(max {thresholds.cross_pool_max_skew_seconds}s)"
            ),
        )

    combined_liq = sum((o.liquidity_usd for o in valid if o.liquidity_usd is not None), Decimal("0"))
    vol_values = [o.volume_24h_usd for o in valid if o.volume_24h_usd is not None]
    combined_vol = sum(vol_values, Decimal("0")) if vol_values else None

    if combined_liq < thresholds.cross_pool_liquidity_min_total_usd:
        return DetectorOutcome(
            detector_name=name,
            status="ok",
            observations_analyzed=len(valid),
            events=(),
        )

    largest = max(valid, key=lambda o: (o.liquidity_usd or Decimal("0"), str(o.pool_id)))
    smallest = min(valid, key=lambda o: (o.liquidity_usd or Decimal("0"), str(o.pool_id)))
    assert largest.liquidity_usd is not None and smallest.liquidity_usd is not None

    liq_ratio = round_derived_ratio(largest.liquidity_usd / smallest.liquidity_usd)
    largest_share_pct = round_derived_pct((largest.liquidity_usd / combined_liq) * Decimal("100"))
    events: list[DetectedEvent] = []

    if liq_ratio >= thresholds.cross_pool_liquidity_dominance_warning_ratio:
        severity = (
            "critical"
            if liq_ratio >= thresholds.cross_pool_liquidity_dominance_critical_ratio
            else "warning"
        )
        day_bucket = latest.astimezone(timezone.utc).strftime("%Y-%m-%d")
        events.append(
            DetectedEvent(
                asset_id=asset_id,
                pool_id=None,
                event_type="tracked_pool_liquidity_comparison",
                severity=severity,
                title=(
                    f"{symbol} tracked-pool liquidity concentration "
                    f"({largest_share_pct}% in {largest.pool_name}, {liq_ratio}x smallest tracked pool)"
                ),
                summary=(
                    f"Across {len(valid)} tracked eligible pools for {symbol} "
                    f"(combined two-sided pool reserves ${combined_liq}), {largest.pool_name} holds "
                    f"${largest.liquidity_usd} ({largest_share_pct}%) vs. ${smallest.liquidity_usd} "
                    f"in {smallest.pool_name} ({liq_ratio}x). Reflects tracked eligible pools only."
                ),
                metrics={
                    "metric_scope": "tracked_eligible_pool_liquidity_comparison",
                    "reserve_metric_scope": "total_two_sided_pool_reserve_usd_across_tracked_eligible_pools_only",
                    "tracked_pool_count": len(valid),
                    "combined_liquidity_usd": combined_liq,
                    "combined_volume_24h_usd": combined_vol,
                    "largest_pool_id": str(largest.pool_id),
                    "largest_pool_name": largest.pool_name,
                    "largest_pool_liquidity_usd": largest.liquidity_usd,
                    "largest_pool_share_pct": largest_share_pct,
                    "smallest_pool_id": str(smallest.pool_id),
                    "smallest_pool_name": smallest.pool_name,
                    "smallest_pool_liquidity_usd": smallest.liquidity_usd,
                    "largest_to_smallest_ratio": liq_ratio,
                    "skew_seconds": int(skew_seconds),
                    "snapshot_ids": [o.snapshot_id for o in valid],
                    "raw_api_response_ids": [
                        o.raw_api_response_id for o in valid if o.raw_api_response_id is not None
                    ],
                },
                dedupe_key=f"tracked_pool_liquidity_comparison:{asset_id}:{day_bucket}",
                detected_at=latest,
                rule_version="v2.2",
                observation_window_start=earliest,
                observation_window_end=latest,
                confidence_meta={
                    "coverage_scope": "tracked_eligible_pools_only",
                    "exhaustive_market_coverage": False,
                    "reserve_metric_scope": "total_two_sided_pool_reserve_usd",
                    "tracked_pool_count": len(valid),
                },
            )
        )

    return DetectorOutcome(
        detector_name=name,
        status="ok",
        observations_analyzed=len(valid),
        events=tuple(events),
    )


def aggregate_token_tracked_pools(
    *,
    asset_id: uuid.UUID,
    symbol: str,
    observations: list[TrackedPoolObservation],
    max_skew_seconds: int = 1800,
) -> TokenPoolAggregate | None:
    """Compute a deduplicated token-level aggregate across fresh tracked eligible/monitored pools.

    - Excludes stale pool observations older than `max_skew_seconds` relative to the
      freshest observation rather than mixing stale and current snapshots.
    - Never double-counts pools (strictly one latest observation per `pool_id`).
    - Never treats missing (`None`) liquidity, volume, or price as zero.
    - Computes `volume_24h_weighted_spot_price_usd` (24h-volume-weighted snapshot spot
      price, explicitly NOT trade-level VWAP).
    - Computes `price_dispersion_pct` ONLY across comparable pools sharing the same
      `quote_asset_id` (`>= 2` pools; selects the largest compatible quote group by
      pool count then combined liquidity; returns `None` if no quote group has >= 2 pools).
    """
    deduped = _dedupe_latest_per_pool(observations)
    if not deduped:
        return None

    latest = max(o.observed_at for o in deduped)
    fresh = [
        o for o in deduped if (latest - o.observed_at).total_seconds() <= max_skew_seconds
    ]
    excluded_stale_count = len(deduped) - len(fresh)
    if not fresh:
        return None

    earliest = min(o.observed_at for o in fresh)

    liq_vals = [o.liquidity_usd for o in fresh if o.liquidity_usd is not None and o.liquidity_usd > 0]
    vol_vals = [o.volume_24h_usd for o in fresh if o.volume_24h_usd is not None and o.volume_24h_usd >= 0]

    combined_liq = sum(liq_vals, Decimal("0")) if liq_vals else None
    combined_vol = sum(vol_vals, Decimal("0")) if vol_vals else None

    weighted_num = Decimal("0")
    weighted_den = Decimal("0")
    for o in fresh:
        if (
            o.base_price_usd is not None
            and o.base_price_usd > 0
            and o.volume_24h_usd is not None
            and o.volume_24h_usd > 0
        ):
            weighted_num += o.base_price_usd * o.volume_24h_usd
            weighted_den += o.volume_24h_usd
    weighted_spot_price = round_derived_price(weighted_num / weighted_den) if weighted_den > 0 else None

    # Price dispersion: compare ONLY pools sharing a compatible quote_asset_id.
    by_quote: dict[uuid.UUID, list[TrackedPoolObservation]] = defaultdict(list)
    for o in fresh:
        if o.quote_asset_id is not None and o.base_price_usd is not None and o.base_price_usd > 0:
            by_quote[o.quote_asset_id].append(o)

    comparable_groups = [
        (qid, grp) for qid, grp in by_quote.items() if len(grp) >= 2
    ]
    min_p: Decimal | None = None
    max_p: Decimal | None = None
    dispersion_pct: Decimal | None = None
    dispersion_quote_id: uuid.UUID | None = None
    dispersion_pool_count = 0

    if comparable_groups:
        # Deterministically pick the quote group with most pools, then highest combined liquidity.
        best_qid, best_grp = max(
            comparable_groups,
            key=lambda kv: (
                len(kv[1]),
                sum((p.liquidity_usd or Decimal("0")) for p in kv[1]),
                str(kv[0]),
            ),
        )
        prices = [p.base_price_usd for p in best_grp if p.base_price_usd is not None]
        min_p = min(prices)
        max_p = max(prices)
        med_p = _decimal_median(prices)
        if med_p > 0:
            dispersion_pct = round_derived_pct(((max_p - min_p) / med_p) * Decimal("100"))
            dispersion_quote_id = best_qid
            dispersion_pool_count = len(best_grp)

    return TokenPoolAggregate(
        asset_id=asset_id,
        symbol=symbol,
        tracked_pool_count=len(fresh),
        pool_ids=tuple(o.pool_id for o in fresh),
        combined_liquidity_usd=combined_liq,
        combined_volume_24h_usd=combined_vol,
        volume_24h_weighted_spot_price_usd=weighted_spot_price,
        min_price_usd=min_p,
        max_price_usd=max_p,
        price_dispersion_pct=dispersion_pct,
        dispersion_quote_asset_id=dispersion_quote_id,
        dispersion_pool_count=dispersion_pool_count,
        excluded_stale_pool_count=excluded_stale_count,
        observation_window_start=earliest,
        observation_window_end=latest,
        snapshot_ids=tuple(o.snapshot_id for o in fresh),
    )


def detect_token_multi_pool_activity(
    *,
    asset_id: uuid.UUID,
    symbol: str,
    observations: list[TrackedPoolObservation],
    thresholds: IntelligenceThresholds,
) -> DetectorOutcome:
    """Emit asset-scoped intelligence when a multi-pool token shows significant tracked-pool dispersion."""
    name = f"token_multi_pool_activity[{symbol}]"
    agg = aggregate_token_tracked_pools(
        asset_id=asset_id,
        symbol=symbol,
        observations=observations,
        max_skew_seconds=thresholds.token_aggregate_max_skew_seconds,
    )
    if agg is None or agg.tracked_pool_count < thresholds.token_aggregate_min_pools:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(observations),
            skip_reason=(
                f"insufficient_fresh_pools: need >= {thresholds.token_aggregate_min_pools} "
                f"fresh tracked eligible pools within {thresholds.token_aggregate_max_skew_seconds}s"
            ),
        )

    events: list[DetectedEvent] = []
    if (
        agg.combined_liquidity_usd is not None
        and agg.combined_liquidity_usd >= thresholds.token_aggregate_min_combined_liquidity_usd
        and agg.combined_volume_24h_usd is not None
        and agg.combined_volume_24h_usd >= thresholds.token_aggregate_min_combined_volume_24h_usd
        and agg.price_dispersion_pct is not None
        and agg.price_dispersion_pct >= thresholds.token_aggregate_warning_dispersion_pct
    ):
        severity = (
            "critical"
            if agg.price_dispersion_pct >= thresholds.token_aggregate_critical_dispersion_pct
            else "warning"
        )
        hour_bucket = agg.observation_window_end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:00Z")
        events.append(
            DetectedEvent(
                asset_id=asset_id,
                pool_id=None,
                event_type="token_multi_pool_activity",
                severity=severity,
                title=(
                    f"{symbol} multi-pool price dispersion ({agg.price_dispersion_pct}% across "
                    f"{agg.tracked_pool_count} tracked pools)"
                ),
                summary=(
                    f"Across {agg.tracked_pool_count} fresh tracked eligible pools for {symbol}, "
                    f"combined two-sided pool reserve liquidity is ${agg.combined_liquidity_usd}, "
                    f"combined 24h volume is ${agg.combined_volume_24h_usd}, and same-quote base "
                    f"price dispersion is {agg.price_dispersion_pct}% across "
                    f"{agg.dispersion_pool_count} comparable pools "
                    f"(24h-volume-weighted spot price ${agg.volume_24h_weighted_spot_price_usd}). "
                    f"Represents tracked eligible pools only."
                ),
                metrics={
                    "metric_scope": "token_tracked_multi_pool_aggregate",
                    "reserve_metric_scope": "total_two_sided_pool_reserve_usd_across_tracked_eligible_pools_only",
                    "price_weighting_method": "24h_volume_weighted_snapshot_spot_price_not_trade_vwap",
                    "tracked_pool_count": agg.tracked_pool_count,
                    "excluded_stale_pool_count": agg.excluded_stale_pool_count,
                    "pool_ids": [str(pid) for pid in agg.pool_ids],
                    "combined_liquidity_usd": agg.combined_liquidity_usd,
                    "combined_volume_24h_usd": agg.combined_volume_24h_usd,
                    "volume_24h_weighted_spot_price_usd": agg.volume_24h_weighted_spot_price_usd,
                    "min_price_usd": agg.min_price_usd,
                    "max_price_usd": agg.max_price_usd,
                    "price_dispersion_pct": agg.price_dispersion_pct,
                    "dispersion_quote_asset_id": (
                        str(agg.dispersion_quote_asset_id)
                        if agg.dispersion_quote_asset_id is not None
                        else None
                    ),
                    "dispersion_pool_count": agg.dispersion_pool_count,
                    "snapshot_ids": list(agg.snapshot_ids),
                    "warning_dispersion_pct": thresholds.token_aggregate_warning_dispersion_pct,
                    "critical_dispersion_pct": thresholds.token_aggregate_critical_dispersion_pct,
                },
                dedupe_key=f"token_multi_pool_activity:{asset_id}:{hour_bucket}",
                detected_at=agg.observation_window_end,
                rule_version="v2.2",
                observation_window_start=agg.observation_window_start,
                observation_window_end=agg.observation_window_end,
                confidence_meta={
                    "coverage_scope": "tracked_eligible_pools_only",
                    "exhaustive_market_coverage": False,
                    "reserve_metric_scope": "total_two_sided_pool_reserve_usd",
                    "tracked_pool_count": agg.tracked_pool_count,
                },
            )
        )

    return DetectorOutcome(
        detector_name=name,
        status="ok",
        observations_analyzed=agg.tracked_pool_count,
        events=tuple(events),
    )
