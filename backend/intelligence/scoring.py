"""Deterministic significance scoring, canonical tier classification, and event grouping (V2.2).

Scoring Formula Specification (0.00 to 100.00, Decimal ROUND_HALF_EVEN):
-----------------------------------------------------------------------
1. Severity Base (0–40 pts):
   - 'info'     -> 15.00
   - 'warning'  -> 28.00
   - 'critical' -> 40.00

2. Normalized Threshold Excess (0–30 pts):
   - Input `threshold_ratio` = observed_magnitude / trigger_threshold.
   - If `threshold_ratio` is None or <= 1.0: 0.00 pts (missing ratio is never inflated).
   - Otherwise linearly normalized over excess in (0.0, 3.0] (1x -> 0 pts, 4x+ -> 30 pts):
     `excess_pts = min(threshold_ratio - 1, 3) / 3 * 30`.

3. Log-Bounded Market Depth (0–15 pts: 0–10 liquidity + 0–5 volume):
   - Uses log10 scaling so raw USD magnitudes cannot dominate or artificially inflate scores.
   - Missing (`None`) liquidity or volume contributes 0.00 depth bonus and is NEVER treated
     as a zero-liquidity penalty (missingness is reflected separately in `evidence_completeness`).
   - Positive USD depth scales smoothly from $1,000 (log10=3 -> 0%) to $1,000,000+ (log10=6 -> 100%):
     `depth_fraction = clamp((log10(usd) - 3) / 3, 0, 1)`.
   - `liquidity_pts = depth_fraction(liquidity_usd) * 10`
   - `volume_pts    = depth_fraction(volume_usd) * 5`

4. Evidence Completeness & Data Quality (0–15 pts + quality penalties/caps):
   - `completeness_pts = clamp(evidence_completeness, 0, 1) * 15`.
   - Quality guards:
     * `is_stale = True`: subtract 20.00 pts AND cap final score at 49.99
       (stale observations can never be 'meaningful_event' or 'report_worthy').
     * `has_sufficient_history = False`: subtract 25.00 pts AND cap final score at 49.99
       (insufficient baseline history can never be 'meaningful_event' or 'report_worthy').
     * `evidence_completeness < 0.50`: cap final score at 69.99
       (severely incomplete evidence can never be 'report_worthy').

5. Canonical Significance Tier Boundaries (PRD §8.3, inclusive lower bounds):
   - 0.00 <= score < 50.00  -> 'detected_condition'
   - 50.00 <= score < 75.00 -> 'meaningful_event'
   - 75.00 <= score <= 100.00 -> 'report_worthy'

Event Grouping Specification (`build_event_group_key`):
-------------------------------------------------------
- Format: `grp:{category}:{entity_scope}:{entity_id}:{YYYY-MM-DDTHH:MMZ}`
- Strictly separate from `dedupe_key`; grouping never suppresses or deletes underlying events.
- Unrelated assets/pools always receive distinct group keys; correlated events in the same
  category, entity, and UTC window bucket share the same group key.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from typing import Literal
import uuid

from backend.ingestion.timestamps import require_utc_datetime

SignificanceTier = Literal["detected_condition", "meaningful_event", "report_worthy"]

SEVERITY_BASE_POINTS: dict[str, Decimal] = {
    "info": Decimal("15.00"),
    "warning": Decimal("28.00"),
    "critical": Decimal("40.00"),
}

MEANINGFUL_EVENT_MIN_SCORE: Decimal = Decimal("50.00")
REPORT_WORTHY_MIN_SCORE: Decimal = Decimal("75.00")
STALE_OR_INSUFFICIENT_MAX_SCORE: Decimal = Decimal("49.99")
INCOMPLETE_EVIDENCE_MAX_SCORE: Decimal = Decimal("69.99")

_ZERO = Decimal("0.00")
_ONE = Decimal("1.00")
_HUNDRED = Decimal("100.00")
_TWO_DP = Decimal("0.01")
_SIX_DP = Decimal("0.000001")
_DEPTH_LOG_MIN = Decimal("3")   # log10($1,000)
_DEPTH_LOG_SPAN = Decimal("3")  # log10($1,000,000) - log10($1,000)


@dataclass(frozen=True, slots=True)
class ScoringInputs:
    """Structured inputs for deterministic significance scoring."""

    severity: str
    threshold_ratio: Decimal | None = None
    liquidity_usd: Decimal | None = None
    volume_usd: Decimal | None = None
    evidence_completeness: Decimal = Decimal("1.0")
    is_stale: bool = False
    has_sufficient_history: bool = True


@dataclass(frozen=True, slots=True)
class SignificanceAssessment:
    """Deterministic scoring output with component breakdown for auditability."""

    score: Decimal
    tier: SignificanceTier
    severity_points: Decimal
    excess_points: Decimal
    depth_points: Decimal
    completeness_points: Decimal
    quality_penalty: Decimal
    cap_applied: str | None = None


def _quantize_score(value: Decimal) -> Decimal:
    clamped = max(_ZERO, min(_HUNDRED, value))
    return clamped.quantize(_TWO_DP, rounding=ROUND_HALF_EVEN)


def _log_depth_fraction(usd_amount: Decimal | None) -> Decimal:
    """Map USD depth to [0, 1] via pure Decimal log10 scaling ($1k -> 0, $1M+ -> 1). None -> 0."""
    if usd_amount is None or usd_amount <= Decimal("0"):
        return _ZERO
    log_val = usd_amount.log10()
    frac = (log_val - _DEPTH_LOG_MIN) / _DEPTH_LOG_SPAN
    if frac <= _ZERO:
        return _ZERO
    if frac >= _ONE:
        return _ONE
    return frac.quantize(_SIX_DP, rounding=ROUND_HALF_EVEN)


def classify_significance_tier(score: Decimal) -> SignificanceTier:
    """Map a bounded [0, 100] score to its canonical PRD §8.3 significance tier."""
    if score >= REPORT_WORTHY_MIN_SCORE:
        return "report_worthy"
    if score >= MEANINGFUL_EVENT_MIN_SCORE:
        return "meaningful_event"
    return "detected_condition"


def score_detected_event(inputs: ScoringInputs) -> SignificanceAssessment:
    """Compute a deterministic, bounded (0–100) significance score and canonical tier."""
    if inputs.severity not in SEVERITY_BASE_POINTS:
        raise ValueError(f"Unsupported severity: {inputs.severity!r}")

    severity_pts = _quantize_score(SEVERITY_BASE_POINTS[inputs.severity])

    # 2. Normalized threshold excess (0–30 pts).
    if inputs.threshold_ratio is None or inputs.threshold_ratio <= _ONE:
        excess_pts = _ZERO
    else:
        capped_excess = min(inputs.threshold_ratio - _ONE, Decimal("3.0"))
        excess_pts = _quantize_score((capped_excess / Decimal("3.0")) * Decimal("30.00"))

    # 3. Log-bounded liquidity (0–10) and volume (0–5) depth (pure Decimal arithmetic).
    liq_pts = _log_depth_fraction(inputs.liquidity_usd) * Decimal("10.00")
    vol_pts = _log_depth_fraction(inputs.volume_usd) * Decimal("5.00")
    depth_pts = _quantize_score(liq_pts + vol_pts)

    # 4. Evidence completeness (0–15) + data quality penalties and caps.
    completeness = max(_ZERO, min(_ONE, inputs.evidence_completeness))
    completeness_pts = _quantize_score(completeness * Decimal("15.00"))

    penalty = _ZERO
    if inputs.is_stale:
        penalty += Decimal("20.00")
    if not inputs.has_sufficient_history:
        penalty += Decimal("25.00")
    penalty = _quantize_score(penalty)

    raw_total = severity_pts + excess_pts + depth_pts + completeness_pts - penalty
    cap_applied: str | None = None

    if inputs.is_stale:
        raw_total = min(raw_total, STALE_OR_INSUFFICIENT_MAX_SCORE)
        cap_applied = "stale_observation_cap"
    elif not inputs.has_sufficient_history:
        raw_total = min(raw_total, STALE_OR_INSUFFICIENT_MAX_SCORE)
        cap_applied = "insufficient_history_cap"
    elif completeness < Decimal("0.50"):
        raw_total = min(raw_total, INCOMPLETE_EVIDENCE_MAX_SCORE)
        cap_applied = "incomplete_evidence_cap"

    final_score = _quantize_score(raw_total)
    tier = classify_significance_tier(final_score)

    return SignificanceAssessment(
        score=final_score,
        tier=tier,
        severity_points=severity_pts,
        excess_points=excess_pts,
        depth_points=depth_pts,
        completeness_points=completeness_pts,
        quality_penalty=penalty,
        cap_applied=cap_applied,
    )


# Canonical event-type prefix -> grouping category mapping.
_EVENT_CATEGORY_PREFIXES: tuple[tuple[str, str], ...] = (
    ("aggregated_price_move", "price"),
    ("aggregated_volatility", "price"),
    ("pool_price_move", "price"),
    ("price_dislocation", "dislocation"),
    ("pool_volume_spike", "volume"),
    ("pool_snapshot_volume", "volume"),
    ("liquidity_shift", "liquidity"),
    ("orderflow_imbalance", "trading_activity"),
    ("anomalous_trade", "trading_activity"),
    ("unclassified_holder", "holder_activity"),
    ("holder_", "holder_activity"),
    ("emerging_pool", "discovery"),
    ("tracked_pool_", "cross_pool"),
    ("cross_pool_", "cross_pool"),
    ("token_multi_pool_", "token_aggregate"),
)


def resolve_event_category(event_type: str) -> str:
    """Deterministically map an event_type to its grouping category."""
    cleaned = event_type.strip().lower()
    for prefix, category in _EVENT_CATEGORY_PREFIXES:
        if cleaned.startswith(prefix):
            return category
    return cleaned or "general"


def build_event_group_key(
    *,
    event_type: str,
    detected_at: datetime,
    asset_id: uuid.UUID | None = None,
    pool_id: uuid.UUID | None = None,
    window_minutes: int = 60,
) -> str:
    """Build a deterministic, non-suppressing group key for correlated intelligence events.

    Format: `grp:{category}:{entity_scope}:{entity_id}:{YYYY-MM-DDTHH:MMZ}`.
    - Pool-scoped events group by `pool:{pool_id}`.
    - Asset-scoped events (without `pool_id`) group by `asset:{asset_id}`.
    - Ecosystem-wide events (neither `pool_id` nor `asset_id`) group by `market:solana`.
    - Timestamps are floored in UTC to `window_minutes` (default 60m).
    """
    if window_minutes < 1 or window_minutes > 1440:
        raise ValueError(f"window_minutes must be between 1 and 1440 (got {window_minutes}).")

    utc_dt = require_utc_datetime(detected_at, field_name="detected_at").astimezone(timezone.utc)
    epoch_minutes = int(utc_dt.timestamp() // 60)
    floored_minutes = (epoch_minutes // window_minutes) * window_minutes
    bucket_dt = datetime.fromtimestamp(floored_minutes * 60, tz=timezone.utc)
    bucket_str = bucket_dt.strftime("%Y-%m-%dT%H:%MZ")

    category = resolve_event_category(event_type)
    if pool_id is not None:
        entity_scope = "pool"
        entity_id = str(pool_id)
    elif asset_id is not None:
        entity_scope = "asset"
        entity_id = str(asset_id)
    else:
        entity_scope = "market"
        entity_id = "solana"

    return f"grp:{category}:{entity_scope}:{entity_id}:{bucket_str}"
